import subprocess
import time
import tomllib

import pytest
from pydantic import ValidationError

from codefoundry import pipeline
from codefoundry.io import Blocked, Invalid, cmd, digest, dump, fingerprint, read, safe_env
from codefoundry.models import Candidate, Config, Plan, Tests as FeatureTests
from codefoundry.package import check_patch, check_tests, implementation_signature, preflight
from codefoundry.planner import duplicate, duplicate_implementation
from codefoundry.provider import Compatible, FixtureAdapter, Session
from codefoundry.reporting import report
from codefoundry.validation import doctor


@pytest.mark.parametrize("data", [
    {"provider": {"endpoint": "https://me:secret@example.org/"}},
    {"provider": {"endpoint": "http://remote.net/v1"}}, {"provider": {"token": "no"}},
    {"limits": {"dollars": .5}}, {"limits": {"calls": -1}}, {"limits": {"tokens": "6"}},
    {"provider": {"output_tokens": 1}}, {"limits": {"dollars": float("nan")}}
])
def test_config_rejects(data):
    with pytest.raises(ValidationError):
        Config.model_validate(data)


def test_repo_immutable(tiny):
    repo, info = tiny
    (repo.path / "src/click/__init__.py").write_text("dirty and invalid Python")
    current = repo.inspect("HEAD", "HEAD", True)
    assert {k: v for k, v in current.items() if k != "commands"} == {k: v for k, v in info.items() if k != "commands"}
    assert info["public_api"]["src/click/__init__.py"] == ["render"]
    assert len(info["base_commit"]) == 40
    with pytest.raises(Invalid):
        repo.resolve("--help")
    with pytest.raises(Invalid):
        repo.resolve("missing-ref")
    assert (repo.path / "src/click/__init__.py").read_text() == "dirty and invalid Python"


def test_duplicate(scripted):
    a = Candidate(**scripted["plan"]["candidates"][0])
    assert duplicate(a.model_copy(update={"slug": "renamed-feature", "title": "New title"}), [a])
    b = a.model_copy(update=dict(slug="stream-cache", behavior="Cache byte streams across nested contexts",
                                mechanism="Context lifetime tracking", criteria=["Share buffers across sibling readers.", "Expire state when context closes."]))
    assert duplicate(b, [a]) is None


def test_distinctness_uses_actual_edits_and_location():
    path = "src/click/core.py"
    original = {path: "def render(x):\n    return x\n"}
    def meta(source):
        return {"oracle_changes": {path: digest(source)}, "implementation_signature": implementation_signature(original, {path: source})}
    first = meta("def render(x):\n    suffix = '!'\n    return x + suffix\n")
    renamed = meta("def render(x):\n    marker = '?'\n    return x + marker\n")
    different = meta("def render(x):\n    return x.splitlines()\n")
    assert duplicate_implementation(renamed, [("first", first)])
    assert duplicate_implementation(different, [("first", first)]) is None


def test_candidate_acceptance_requires_independent_review_and_unique_patch(package, tiny, scripted, monkeypatch):
    other = scripted["plan"]["candidates"][1]
    root = package.parent
    dump(root / "assessment.json", scripted["assess"])
    dump(root / "review.json", scripted["review"])
    dump(root / "novelty.json", {"fixture": True})
    row = {"candidate": other, "package": package.name, "fingerprint": fingerprint(package),
           "review_sha256": pipeline.review_digest(package)}
    state = {**tiny[1], "fixture": True}
    inv = {"passed": ["tests/test_old.py::test_old"], "skipped": []}
    selected = [{"candidate": scripted["plan"]["candidates"][0], "package": package.name}]
    monkeypatch.setattr(pipeline, "validate", lambda *args: pytest.fail("Should reject before Harbor"))
    with pytest.raises(Invalid, match="duplicate"):
        pipeline.validate_row(root, state, row, time.time()+5, inv, selected)
    with pytest.raises(Invalid, match="pinned run baseline"):
        pipeline.validate_row(root, {**state, "base_commit": "0"*40}, row, time.time()+5, inv, [])
    with pytest.raises(Invalid, match="regression inventory"):
        pipeline.validate_row(root, state, row, time.time()+5, {**inv, "passed": []}, [])
    dump(root / "review.json", {**scripted["review"], "rationale": "Edited fixture assessment"})
    with pytest.raises(Invalid, match="changed since review"):
        pipeline.validate_row(root, state, row, time.time()+5, inv, [])


def test_installed_harbor_separates_package_assets(package, tiny):
    task_model = pytest.importorskip("harbor.models.task.task")
    task = task_model.Task(package)
    assert task.instruction.strip() == (package / "instruction.md").read_text().strip()
    assert task.config.metadata["base_commit"] == tiny[1]["base_commit"]
    assert task.paths.solution_dir == package / "solution"
    assert task.paths.tests_dir == package / "tests"
    assert {p.name for p in task.paths.environment_dir.iterdir()} == {"Dockerfile", "requirements.lock", "base_commit", "source.pack"}
    assert task.config.environment.network_mode.value == "no-network"
    assert task.config.environment.env == {}
    assert "solution.patch" not in task.instruction and "test_feature.py" not in task.instruction


def test_package_and_reference_uses_original_commit(package, tiny, tmp_path):
    meta = preflight(package)
    cfg = tomllib.loads((package / "task.toml").read_text())
    assert cfg["environment"]["network_mode"] == "no-network"
    assert cfg["metadata"]["base_commit"] == tiny[1]["base_commit"]
    assert meta["fixture"] and "tests" not in {p.name for p in (package / "environment").iterdir()}
    tree = tmp_path / "apply"
    cmd(["git", "init", "-q", str(tree)])
    cmd(["git", "index-pack", "--stdin"], cwd=tree, data=(package / "environment/source.pack").read_bytes())
    (tree / ".git/shallow").write_text(meta["base_commit"] + "\n")
    cmd(["git", "-c", "core.autocrlf=false", "checkout", "-q", "--detach", meta["base_commit"]], cwd=tree)
    for variant, changes in [("solution/solution.patch", "oracle_changes"), ("mutations/incorrect.patch", "mutant_changes")]:
        cmd(["git", "-c", "core.autocrlf=false", "restore", "."], cwd=tree)
        cmd(["git", "-c", "core.autocrlf=false", "apply", str(package / variant)], cwd=tree)
        assert all(digest((tree / k).read_bytes()) == v for k, v in meta[changes].items())


@pytest.mark.parametrize("path", ["../outside.py", "src/click/../../out.py", "tests/test_valid.py", ".git/config",
                                  "/tmp/x", "src/click/symlink", "src/click/a.py\tfoo", "C:/outside"])
def test_patch_paths(path):
    patch = f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-x\n+y\n"
    with pytest.raises(ValueError):
        check_patch(patch)


def test_preflight_tampering(package):
    old = fingerprint(package)
    (package / "environment/docker-compose.yaml").write_text("services: {}")
    assert fingerprint(package) != old
    with pytest.raises(Invalid):
        preflight(package)


def test_pack_must_contain_only_the_recorded_commit_and_tree(package, tiny):
    repo, info = tiny
    extra_doc = repo.git("hash-object", "-w", "--stdin", data=b"Unrelated fixture document").strip()
    ids = repo.snapshot_ids(info["base_commit"]) | {extra_doc}
    pack = repo.git("pack-objects", "--stdout", data=b"\n".join(sorted(ids)) + b"\n")
    (package / "environment/source.pack").write_bytes(pack)
    meta = read(package / "provenance.json")
    dump(package / "provenance.json", {**meta, "pack_sha256": digest(pack)})
    with pytest.raises(Invalid, match="outside the pinned snapshot"):
        preflight(package)


def test_feature_manifest(scripted):
    obj = FeatureTests(**scripted["tests"])
    assert len(check_tests(obj)) == 2
    obj.cases.reverse()
    obj.cases[0] = obj.cases[1]
    with pytest.raises(Invalid):
        check_tests(obj)


def test_failed_candidates_record_each_bounded_repair(tmp_path, tiny, config, scripted, monkeypatch):
    root = tmp_path / "rejections"
    config.limits.repair_attempts = 1
    repo, _ = tiny
    monkeypatch.setattr(pipeline, "doctor", lambda: {"fixture": {"ok": True, "output": "unit test", "remedy": ""}})
    monkeypatch.setattr(pipeline, "baseline", lambda *args: (root / "unused", {}))
    feedbacks = []
    def reject(session, repo, info, pack, inv, c, earlier, path, feedback, fixture):
        feedbacks.append(feedback)
        raise Invalid("Fixture mutant survived its designated test")
    monkeypatch.setattr(pipeline, "generate_attempt", reject)
    result = pipeline.start(repo.path, "HEAD", 1, config, root, upstream="HEAD", fixtures=scripted)
    assert result["accepted"] == 0 and len(result["candidates"]) == 2
    assert all(row["status"] == "rejected" and len(row["history"]) == 2 for row in result["candidates"])
    assert feedbacks == [[], ["Fixture mutant survived its designated test"]] * 2


def test_model_cache_budget_and_deadline(tmp_path, scripted, config):
    adapter = FixtureAdapter(scripted)
    s = Session(tmp_path, config, time.time() + 10, adapter)
    assert len(s.ask("plan", "plan", {}, Plan).candidates) == 2
    s = Session(tmp_path, config, time.time() + 10, FixtureAdapter({}))
    s.ask("plan", "plan", {}, Plan)
    assert len(read(tmp_path / "usage.json")) == 1
    config.limits.calls = 1
    with pytest.raises(Blocked, match="limit"):
        s.ask("plan", "new", {}, Plan)
    config.limits.calls = 20
    s.deadline = time.time() - 1
    with pytest.raises(Blocked, match="duration"):
        s.ask("plan", "new", {}, Plan)


def test_malformed_retries_persist(tmp_path, config):
    s = Session(tmp_path, config, time.time() + 10, FixtureAdapter({"plan": {"candidates": []}}))
    for _ in range(2):
        with pytest.raises(Invalid, match="malformed"):
            s.ask("plan", "x", {}, Plan)
    assert [e["state"] for e in read(tmp_path / "usage.json")] == ["invalid", "invalid"]


def test_secret_and_unknown_usage(tmp_path, config, scripted, monkeypatch):
    secret = "fake-private-value"
    monkeypatch.setenv(config.provider.credential_env, secret)
    assert config.provider.credential_env not in safe_env()
    config.provider.kind = "openai-compatible"
    config.provider.endpoint = "https://example.invalid/v1"
    adapter = Compatible(config)
    def timeout(*args, **kwargs):
        assert kwargs["env"]["CF_REQUEST_KEY"] == secret and secret not in str(args)
        raise subprocess.TimeoutExpired("worker", .1)
    monkeypatch.setattr(subprocess, "run", timeout)
    s = Session(tmp_path, config, time.time() + 10, adapter)
    with pytest.raises(Blocked, match="timed out"):
        s.ask("plan", "x", {}, Plan)
    event, = read(tmp_path / "usage.json")
    assert event["charged_tokens"] >= config.provider.output_tokens and event["state"] == "uncertain"
    assert secret not in (tmp_path / "usage.json").read_text()


@pytest.mark.parametrize("limits", [{"tokens": 1}, {"calls": 0}, {"dollars": .000001, "input_price": 1., "output_price": 2.}])
def test_budget_before_dispatch(tmp_path, config, limits):
    config.limits = config.limits.model_copy(update=limits)
    with pytest.raises(Blocked):
        Session(tmp_path, config, time.time() + 1, FixtureAdapter({})).ask("plan", "x", {}, Plan)
    assert not (tmp_path / "usage.json").exists()


def test_paid_calls_disabled_by_default(tmp_path):
    with pytest.raises(Blocked):
        Session(tmp_path, Config(), time.time()+10, Compatible(Config())).ask("plan", "x", {}, Plan)
    assert not (tmp_path / "usage.json").exists()


def test_pipeline_reuses_artifacts_after_interrupt(tmp_path, tiny, config, scripted, monkeypatch):
    root = tmp_path / "run"
    repo, info = tiny
    monkeypatch.setattr(pipeline, "doctor", lambda: {"test": {"ok": True, "output": "fixture", "remedy": ""}})
    def base(run, repo, info, deadline):
        pack = run / "base.pack"
        repo.pack(info["base_commit"], pack)
        return pack, {"passed": ["tests/test_old.py::test_old"], "skipped": []}
    monkeypatch.setattr(pipeline, "baseline", base)
    def crash(*args, **kwargs):
        raise KeyboardInterrupt()
    monkeypatch.setattr(pipeline, "validate", crash)
    with pytest.raises(KeyboardInterrupt):
        pipeline.start(repo.path, "HEAD", 1, config, root, upstream="HEAD", fixtures=scripted)
    assert read(root / "run.json")["candidates"][0]["status"] == "validating"
    ledger = (root / "usage.json").read_bytes()
    from codefoundry.models import Validation
    monkeypatch.setattr(pipeline, "validate", lambda *a: Validation(passed=True, detail="mock test only", fingerprint=fingerprint(a[0])))
    outcome = pipeline.resume(root)
    assert (root / "usage.json").read_bytes() == ledger and outcome["accepted"] == 0
    assert not (root / "export").exists()
    assert read(root / "run.json")["candidates"][0]["status"] == "fixture"
    assert report(root)["candidates"][0]["status"] == "stale"  # No real trial artifacts in this mock.


@pytest.mark.docker
def test_real_harbor_nop_oracle_and_mutation(tmp_path, tiny, config, scripted):
    checks = doctor()
    if not all(v["ok"] for v in checks.values()):
        pytest.skip("Requires Linux Docker, Compose and Harbor 0.25.x")
    repo, _ = tiny
    root = tmp_path / "real-fixture"
    result = pipeline.start(repo.path, "HEAD", 1, config, root, upstream="HEAD", fixtures=scripted)
    assert result["accepted"] == 0
    assert result["candidates"][0]["status"] == "fixture", result
    passes = result["candidates"][0]["history"][-1]["validation"]["passes"]
    assert [p["mode"] for p in passes] == ["nop", "oracle", "mutation"]
    assert [p["reward"] for p in passes] == [0.0, 1.0, 0.5]
    assert all(p["regression_count"] == 1 and p["feature_count"] == 2 for p in passes)
    image = result["baseline_verification"]["image_inspection"]
    assert image["before"] == image["after"]
    assert image["before"]["clean"] and image["before"]["hidden_asset_dirs"] == []
    assert image["before"]["head"] == tiny[1]["base_commit"]
