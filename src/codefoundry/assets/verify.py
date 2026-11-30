import hashlib
import json
import subprocess
import sys
from pathlib import Path

from score import score

OUT = Path("/logs/verifier")
TEST = Path("/tests")


def load(path):
    return json.loads(path.read_text())


def git(*args):
    return subprocess.check_output(["git", "-c", "safe.directory=/repo", *args], cwd="/repo")


def workspace():
    changed = git("diff", "HEAD", "--name-only", "-z").decode().strip("\0").split("\0")
    untracked = git("ls-files", "--others", "--exclude-standard", "-z").decode().split("\0")
    return {"head": git("rev-parse", "HEAD").decode().strip(),
            "untracked": sorted(p for p in untracked if p),
            "changes": {p: hashlib.sha256((Path("/repo") / p).read_bytes()).hexdigest() for p in changed if p}}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    before = workspace()
    for suite in ("regression", "feature"):
        report = OUT / (suite + ".json")
        trace = TEST / "trace.json"
        args = [sys.executable, str(TEST / "pytest_driver.py"), str(report), suite,
                str(trace) if suite == "feature" and trace.exists() else "-"]
        with (OUT / (suite + ".log")).open("wb") as log:
            subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True)
    (OUT / "workspace.json").write_text(json.dumps({"before": before, "after": workspace()}))
    reward = score(load(OUT / "feature.json"), load(OUT / "regression.json"),
                   load(TEST / "pass_to_pass.json"), load(TEST / "baseline_skips.json"), load(TEST / "fail_to_pass.json"),
                   load(TEST / "baseline_xfails.json"))
    (OUT / "reward.txt").write_text(str(reward) + "\n")


if __name__ == "__main__":
    main()
