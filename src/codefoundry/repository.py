from __future__ import annotations

import ast
import re
import tempfile
import time
import tomllib
from pathlib import Path

from .io import Invalid, cmd, digest
from .models import Candidate

URL = "https://github.com/pallets/click"
SHA = re.compile(r"[0-9a-f]{40}")
REV = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./~^{}-]{0,180}")


class Repository:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.commands = []
        if not self.path.is_dir():
            raise Invalid("Supply a local Git clone")
        self.prefix = ["git", "-c", f"safe.directory={self.path.as_posix()}", "-c",
                       "core.fsmonitor=false", "--no-replace-objects", "-C", str(self.path)]
        self.git("rev-parse", "--git-dir")

    def git(self, *args, data=None):
        argv = [*self.prefix, *args]
        started = time.monotonic()
        result = cmd(argv, data=data)
        self.commands.append(dict(argv=argv, exit_code=result.returncode, stdout_sha256=digest(result.stdout),
                                  elapsed_seconds=round(time.monotonic() - started, 3)))
        return result.stdout

    def resolve(self, revision: str) -> str:
        if not REV.fullmatch(revision):
            raise Invalid("Invalid Git revision")
        result = self.git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
        if not SHA.fullmatch(result):
            raise Invalid("Git did not return a full SHA-1 commit")
        return result

    def files(self, sha: str) -> dict[str, str]:
        rows = self.git("ls-tree", "-r", "-z", sha).decode().split("\0")
        return {name: meta.split()[2] for row in rows if row
                for meta, name in [row.split("\t", 1)] if meta.startswith(("100644 blob ", "100755 blob "))}

    def blobs(self, ids: list[str]) -> list[str]:
        if not ids:
            return []
        data = self.git("cat-file", "--batch", data=("\n".join(ids) + "\n").encode())
        out, offset = [], 0
        for oid in ids:
            end = data.index(b"\n", offset)
            head = data[offset:end].split()
            if head[:2] != [oid.encode(), b"blob"]:
                raise Invalid("Missing source blob")
            size = int(head[2])
            out.append(data[end + 1:end + 1 + size].decode("utf-8"))
            offset = end + 2 + size
        return out

    def inspect(self, revision: str, upstream="refs/remotes/origin/main", fixture=False) -> dict:
        sha, head = self.resolve(revision), self.resolve(upstream)
        files = self.files(sha)
        project, license_text = self.blobs([files["pyproject.toml"], files["LICENSE.txt"]])
        metadata = tomllib.loads(project)["project"]
        if not fixture:
            origin = self.git("remote", "get-url", "origin").decode().strip().removesuffix("/").removesuffix(".git")
            if origin not in {URL, "git@github.com:pallets/click", "ssh://git@github.com/pallets/click"} or metadata["name"] != "click":
                raise Invalid("Expected a pallets/click clone with a canonical origin")
        src = [p for p in files if p.startswith("src/click/") and p.endswith(".py")]
        docs = [p for p in files if p.startswith("docs/") and p.endswith((".rst", ".md"))]
        tests = [p for p in files if p.startswith("tests/") and p.endswith(".py")]
        outline = {}
        for path, content in zip(src, self.blobs([files[p] for p in src]), strict=True):
            tree = ast.parse(content)
            outline[path] = [n.name for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and not n.name.startswith("_")][:75]
        samples = {}
        for paths in [docs[:5], tests[:5]]:
            samples.update({p: v[:1200] for p, v in zip(paths, self.blobs([files[p] for p in paths]), strict=True)})
        tags = self.git("tag", "--points-at", sha).decode().splitlines()
        releases = [t for t in self.git("tag", "--sort=-version:refname").decode().splitlines() if re.fullmatch(r"\d+\.\d+\.\d+", t)]
        rationale = (f"Highest stable release tag in the inspected clone ({releases[0]}), with declared version {metadata.get('version')}."
                     if releases and releases[0] in tags else f"Requested revision {revision}. Tags at this commit: {', '.join(tags) or 'none'}.")
        return dict(base_commit=sha, upstream_commit=head, upstream_ref=upstream, tags=tags,
                    repository="local-fixture" if fixture else URL, version=metadata.get("version"),
                    license=metadata.get("license"), license_sha256=digest(license_text),
                    selection=rationale, recent_release_tags=releases[:6],
                    public_api=outline, docs=docs, tests=tests, samples=samples, commands=list(self.commands))

    def evidence(self, sha: str, candidate: Candidate) -> dict:
        files = self.files(sha)
        paths = [p for p in files if (p.startswith(("src/click/", "docs/", "tests/")) or p.startswith("CHANGES")) and p.endswith((".py", ".md", ".rst"))]
        hits, excerpts = {}, {}
        terms = [s.casefold() for s in candidate.search_terms]
        for path, source in zip(paths, self.blobs([files[p] for p in paths]), strict=True):
            for line_no, line in enumerate(source.splitlines(), 1):
                for term in terms:
                    if term in line.casefold():
                        entry = hits.setdefault(term, {"count": 0, "examples": []})
                        entry["count"] += 1
                        if len(entry["examples"]) < 14:
                            entry["examples"].append([path, line_no, line.strip()[:240]])
            if path in candidate.area:
                excerpts[path] = relevant(source, terms)
        return dict(revision=sha, searched_paths=paths, terms=terms, hits=hits, excerpts=excerpts)

    def snapshot_ids(self, sha: str) -> set[bytes]:
        rows = self.git("ls-tree", "-r", "-t", "-z", sha).split(b"\0")
        ids = {row.split(b"\t")[0].split()[2] for row in rows if row}
        ids.update([sha.encode(), self.git("rev-parse", sha + "^{tree}").strip()])
        return ids

    def pack(self, sha: str, dest: Path):
        if not SHA.fullmatch(sha):
            raise Invalid("Invalid pack commit")
        first = len(self.commands)
        ids = self.snapshot_ids(sha)
        data = self.git("pack-objects", "--stdout", data=b"\n".join(sorted(ids)) + b"\n")
        evidence = self.commands[first:] + verify_snapshot(data, sha)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return evidence


def verify_snapshot(data: bytes, sha: str):
    if not SHA.fullmatch(sha):
        raise Invalid("Invalid pack commit")
    with tempfile.TemporaryDirectory() as tmp:
        bare = Path(tmp) / "tree.git"
        init = ["git", "init", "-q", "--bare", str(bare)]
        result = cmd(init)
        (bare / "shallow").write_text(sha + "\n", encoding="ascii", newline="\n")
        packed = Repository(bare)
        packed.git("index-pack", "--stdin", data=data)
        if packed.resolve(sha) != sha:
            raise Invalid("Snapshot does not contain the pinned commit")
        packed.git("fsck", "--strict", "--no-dangling", sha)
        objects = packed.git("cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
        if set(objects.splitlines()) != packed.snapshot_ids(sha):
            raise Invalid("Source pack contains objects outside the pinned snapshot")
        return [dict(argv=init, exit_code=result.returncode, stdout_sha256=digest(result.stdout)), *packed.commands]


def relevant(source: str, terms: list[str], limit=10000) -> str:
    if len(source) <= limit:
        return source
    lines = source.splitlines(keepends=True)
    indices = set(range(min(15, len(lines))))
    for i, line in enumerate(lines):
        if any(t in line.casefold() for t in terms):
            indices.update(range(max(0, i - 12), min(len(lines), i + 35)))
    chunks, prev = [], -1
    for i in sorted(indices):
        if i > prev + 1:
            chunks.append("\n# ... excerpt boundary ...\n")
        chunks.append(lines[i])
        prev = i
    return "".join(chunks)[:limit]
