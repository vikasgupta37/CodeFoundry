"""Factory-owned collector copied into the verifier. Executed inside the task container."""
import json
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


def inspect_image():
    repo = Path("/repo")
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo).decode().strip()
    hidden = [str(p) for p in (Path("/solution"), Path("/tests"))
              if p.exists() and (not p.is_dir() or any(p.iterdir()))]
    spec = importlib.util.find_spec("click")
    return {"head": git("rev-parse", "HEAD"),
            "clean": not git("status", "--porcelain=v1", "--untracked-files=all"),
            "hidden_asset_dirs": hidden, "click_module": spec.origin if spec else None}


class Recorder:
    def __init__(self, trace):
        self.collected = []
        self.errors = []
        self.records = {}
        self.target = trace.get("path")
        self.lines = set(trace.get("lines", []))
        self.hits = set()

    def pytest_collection_finish(self, session):
        self.collected = [item.nodeid for item in session.items]

    def pytest_collectreport(self, report):
        if report.failed or report.skipped:
            self.errors.append(str(report.longrepr)[-2000:])

    def tracer(self, frame, event, arg):
        if frame.f_code.co_filename == self.target:
            if event == "line" and frame.f_lineno in self.lines:
                self.hits.add(frame.f_lineno)
            return self.tracer
        return None

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item):
        self.hits.clear()
        old = sys.gettrace()
        if self.target:
            sys.settrace(self.tracer)
        try:
            return (yield)
        finally:
            if self.target:
                sys.settrace(old)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        rec = self.records.setdefault(item.nodeid, {})
        exc = call.excinfo
        rec[report.when] = dict(outcome=report.outcome, exc=exc.typename if exc else None,
                                message=str(exc.value)[:1200] if exc else "",
                                hits=sorted(self.hits) if report.when == "call" else [],
                                xfail=hasattr(report, "wasxfail"))
        return report


if __name__ == "__main__":
    out, suite, trace_file = sys.argv[1:]
    rec = Recorder(json.loads(Path(trace_file).read_text()) if trace_file != "-" else {})
    feature = suite == "feature"
    before = inspect_image() if suite == "baseline" else None
    args = ["-q", "--tb=short", "-p", "no:cacheprovider", "-o", "addopts=",
            "--rootdir=" + ("/tests" if feature else "/repo"), "/tests/test_feature.py" if feature else "/repo/tests"]
    code = pytest.main(args, plugins=[rec])
    result = dict(collected=rec.collected, errors=rec.errors, records=rec.records, code=int(code))
    if before is not None:
        result["image_inspection"] = {"before": before, "after": inspect_image()}
    Path(out).write_text(json.dumps(result))
