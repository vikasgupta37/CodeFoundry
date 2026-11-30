from __future__ import annotations

import ast
import builtins
import difflib
import json
import re
import shutil
import tempfile
from pathlib import Path

from .io import Invalid, cmd, digest, dump, fingerprint, read, write
from .models import Candidate, Implementation, Tests, safe_source
from .planner import instruction
from .repository import SHA, URL, Repository, verify_snapshot

ASSETS = Path(__file__).with_name("assets")
DRIVERS = {"solution/solve.sh": ASSETS / "solve.sh", "tests/test.sh": ASSETS / "test.sh",
           "tests/pytest_driver.py": ASSETS / "pytest_driver.py", "tests/verify.py": ASSETS / "verify.py",
           "tests/score.py": Path(__file__).with_name("scoring.py"),
           "environment/Dockerfile": ASSETS / "Dockerfile", "environment/requirements.lock": ASSETS / "requirements.lock"}


def environment(out: Path, pack: Path, commit: str):
    if not SHA.fullmatch(commit):
        raise Invalid("Invalid environment revision")
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(pack, out / "source.pack")
    for name in ("Dockerfile", "requirements.lock"):
        write(out / name, (ASSETS / name).read_text("utf-8"))
    write(out / "base_commit", commit + "\n")


def task_toml(meta: dict) -> str:
    for field in ("base_commit", "upstream_commit"):
        if not SHA.fullmatch(meta[field]):
            raise Invalid("Invalid metadata revision")
    if meta["repository"] not in (URL, "local-fixture") or meta["license"] != "BSD-3-Clause":
        raise Invalid("Unexpected repository or license")
    return ('schema_version = "1.4"\n\n[metadata]\n' +
            "".join(f"{k} = {json.dumps(meta[k])}\n" for k in ("repository", "base_commit", "upstream_commit", "license")) +
            'category = "feature-development"\n\n[environment]\nnetwork_mode = "no-network"\n'
            'cpus = 2\nmemory_mb = 2048\nstorage_mb = 10240\nbuild_timeout_sec = 900\n'
            '\n[verifier]\nenvironment_mode = "shared"\nuser = "worker"\ntimeout_sec = 600\n'
            '\n[agent]\nuser = "worker"\ntimeout_sec = 120\n')


def apply_edits(original, edits):
    files = dict(original)
    for edit in edits:
        path = safe_source(edit.path)
        if path not in files or files[path].count(edit.before) != 1 or edit.before == edit.after:
            raise Invalid(f"Edit does not uniquely match committed source in {path}")
        files[path] = files[path].replace(edit.before, edit.after, 1)
        if not files[path].endswith("\n"):
            raise Invalid("Source must end in a newline")
    for p, source in files.items():
        ast.parse(source, filename=p)
    return files


def make_patch(original, modified):
    return "".join("".join(difflib.unified_diff(original[p].splitlines(True), modified[p].splitlines(True),
                                               fromfile="a/" + p, tofile="b/" + p)) for p in sorted(original))


def structure_without_literals(source):
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            node.value = None
    return ast.dump(tree)


def implementation_signature(original, modified):
    """Keep the edited locations and existing APIs; abstract new names and literals."""
    shapes = {}
    identifiers = ("id", "arg", "name", "attr", "asname")
    for path in sorted(original):
        if original[path] == modified[path]:
            continue
        existing = set(dir(builtins))
        for node in ast.walk(ast.parse(original[path])):
            existing.update(getattr(node, field, None) for field in identifiers)
        tree = ast.parse(modified[path])
        introduced = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                node.value = None
            for field in identifiers:
                name = getattr(node, field, None)
                if isinstance(name, str) and name not in existing:
                    setattr(node, field, introduced.setdefault(name, f"$new{len(introduced)}"))
        shapes[path] = ast.dump(tree)
    return digest(json.dumps(shapes, sort_keys=True))


def check_patch(patch: str):
    lines = patch.splitlines()
    if not lines or not lines[0].startswith("--- a/"):
        raise Invalid("Expected a unified source patch")
    # Parse headers and hunk lengths, so a second header cannot smuggle a protected path.
    i, paths = 0, set()
    while i < len(lines):
        if not lines[i].startswith("--- a/") or i + 2 >= len(lines):
            raise Invalid("Unexpected patch header")
        path = safe_source(lines[i][6:])
        if lines[i + 1] != "+++ b/" + path or path in paths:
            raise Invalid("Renames, duplicates and path mismatches are forbidden")
        paths.add(path)
        i += 2
        if i >= len(lines) or not lines[i].startswith("@@ "):
            raise Invalid("Missing patch hunk")
        while i < len(lines) and lines[i].startswith("@@ "):
            m = re.fullmatch(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@.*", lines[i])
            if not m:
                raise Invalid("Malformed hunk")
            a, b = (int(v) if v is not None else 1 for v in m.groups())
            i += 1
            while a or b:
                if i >= len(lines) or lines[i][:1] not in (" ", "+", "-"):
                    raise Invalid("Truncated patch")
                a -= lines[i][0] != "+"
                b -= lines[i][0] != "-"
                if min(a, b) < 0:
                    raise Invalid("Hunk count mismatch")
                i += 1
    return paths


def check_tests(tests: Tests):
    tree = ast.parse(tests.source)
    for item in ast.walk(tree):
        if isinstance(item, ast.ExceptHandler) and (item.type is None or
                isinstance(item.type, ast.Name) and item.type.id in {"Exception", "BaseException"}):
            raise Invalid("Feature tests must distinguish missing behavior from setup or dependency errors")
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    nodes = ["test_feature.py::" + n.name for n in funcs]
    cases = {c.node: c.missing_message for c in tests.cases}
    if len(nodes) != len(cases) or set(nodes) != set(cases) or len(cases) != len(tests.cases):
        raise Invalid("Test inventory must match unique top-level test functions")
    for f, n in zip(funcs, nodes, strict=True):
        if not any(isinstance(a, ast.Assert) and isinstance(a.msg, ast.Constant)
                   and a.msg.value == cases[n] for a in ast.walk(f)):
            raise Invalid(f"Missing explicit behavior assertion in {n}")
    return cases


def build(out: Path, repo: Repository, info: dict, pack: Path, inv: dict, c: Candidate,
          tests: Tests, impl: Implementation, fixture=False):
    cases = check_tests(tests)
    files = repo.files(info["base_commit"])
    paths = sorted({safe_source(e.path) for e in impl.edits})
    if not paths or not set(paths) <= set(c.area) or not set(paths) <= files.keys():
        raise Invalid("Reference edits must target known regular files in the assessed area")
    original = dict(zip(paths, repo.blobs([files[p] for p in paths]), strict=True))
    fixed = apply_edits(original, impl.edits)
    if all(structure_without_literals(original[p]) == structure_without_literals(fixed[p]) for p in original):
        raise Invalid("Only literals, comments or formatting changed; propose substantive feature behavior")
    mutant = apply_edits(fixed, [impl.mutation.edit])
    target = impl.mutation.edit.path
    killed_by = impl.mutation.killed_by
    if killed_by not in cases:
        raise Invalid("Mutation must be linked to a feature case")
    changed_lines = [line for op, _, _, j, k in difflib.SequenceMatcher(
        None, fixed[target].splitlines(), mutant[target].splitlines(), autojunk=False).get_opcodes()
                     if op != "equal" for line in range(j + 1, k + 1)]
    if not changed_lines:
        raise Invalid("Mutation needs a traceable changed executable line")
    environment(out / "environment", pack, info["base_commit"])
    for rel, src in DRIVERS.items():
        write(out / rel, src.read_text("utf-8"))
    for name, content in [("instruction.md", instruction(c)), ("task.toml", task_toml(info)),
                          ("tests/test_feature.py", tests.source)]:
        if fixture and name == "instruction.md":
            content = "Fixture for factory tests. Ineligible for submission.\n\n" + content
        write(out / name, content)
    for rel, variant in [("solution/solution.patch", fixed), ("mutations/incorrect.patch", mutant)]:
        patch = make_patch(original, variant)
        check_patch(patch)
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            cmd(["git", "init", "-q", str(tree)])
            for p, source in original.items():
                write(tree / p, source)
            cmd(["git", "-c", "core.autocrlf=false", "apply", "--check", "--", "-"], data=patch.encode(), cwd=tree)
        write(out / rel, patch)
    for rel, value in [("fail_to_pass", sorted(cases)), ("pass_to_pass", inv["passed"]),
                       ("baseline_skips", inv["skipped"]), ("baseline_xfails", inv.get("xfailed", []))]:
        dump(out / "tests" / (rel + ".json"), value)
    def changes(variant):
        return {p: digest(value) for p, value in variant.items() if value != original[p]}
    meta = {k: info[k] for k in ("repository", "base_commit", "upstream_commit", "license")}
    meta.update(fixture=fixture, cases=cases, oracle_changes=changes(fixed), mutant_changes=changes(mutant),
                implementation_signature=implementation_signature(original, fixed),
                pack_sha256=digest(pack.read_bytes()), mutation={"path": "/repo/" + target, "lines": changed_lines,
                "description": impl.mutation.description, "killed_by": killed_by})
    dump(out / "provenance.json", meta)
    # Harbor transfers assets as root. Its unprivileged verifier needs read access.
    for asset in out.rglob("*"):
        asset.chmod(0o755 if asset.is_dir() or asset.suffix == ".sh" else 0o644)
    preflight(out)


def preflight(root: Path):
    fingerprint(root)
    meta = read(root / "provenance.json")
    allowed = set(DRIVERS) | {"environment/base_commit", "environment/source.pack", "task.toml", "instruction.md",
        "solution/solution.patch", "mutations/incorrect.patch", "provenance.json", "tests/test_feature.py",
        "tests/pass_to_pass.json", "tests/fail_to_pass.json", "tests/baseline_skips.json", "tests/baseline_xfails.json"}
    if {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} != allowed:
        raise Invalid("Unexpected or missing package files")
    if {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir()} != {"environment", "solution", "tests", "mutations"}:
        raise Invalid("Unexpected package directory")
    if (root / "task.toml").read_text("utf-8") != task_toml(meta):
        raise Invalid("Task configuration differs from the factory schema")
    for rel, path in DRIVERS.items():
        if (root / rel).read_text("utf-8") != path.read_text("utf-8"):
            raise Invalid(f"Factory-owned file changed: {rel}")
    pack = (root / "environment/source.pack").read_bytes()
    if (root / "environment/base_commit").read_text("utf-8") != meta["base_commit"] + "\n" or digest(pack) != meta["pack_sha256"]:
        raise Invalid("Source pack or baseline mismatch")
    verify_snapshot(pack, meta["base_commit"])
    for p in ("solution/solution.patch", "mutations/incorrect.patch"):
        check_patch((root / p).read_text("utf-8"))
    cases = Tests(source=(root / "tests/test_feature.py").read_text("utf-8"), cases=[
        {"node": n, "missing_message": m} for n, m in meta["cases"].items()])
    if sorted(check_tests(cases)) != read(root / "tests/fail_to_pass.json"):
        raise Invalid("Feature manifest changed")
    try:
        from harbor.models.task.task import Task
    except ImportError:
        return meta
    Task(root)
    return meta
