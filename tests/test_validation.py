import time

import pytest

from codefoundry.io import dump, read, write
from codefoundry.scoring import inventory, outcomes, score, verify_mode
from codefoundry.validation import baseline_inventory, inspect_trial, logged

A, B, R = "test_feature.py::test_a", "test_feature.py::test_b", "tests/test_old.py::test_old"


def sample(mapping, *, hit=False):
    def phases(outcome):
        return dict(setup={"outcome": "passed"}, teardown={"outcome": "passed"},
                    call=dict(outcome=outcome, exc="AssertionError" if outcome == "failed" else None,
                              message="Missing expected feature" if outcome == "failed" else "", hits=[7] if hit else []))
    return dict(code=int("failed" in mapping.values()), errors=[], collected=list(mapping),
                records={n: phases(s) for n, s in mapping.items()})


@pytest.mark.parametrize(("mapping", "expected"), [({A: "passed", B: "passed"}, 1.0),
                         ({A: "failed", B: "passed"}, .5), ({A: "failed", B: "failed"}, 0.)])
def test_rewards(mapping, expected):
    assert score(sample(mapping), sample({R: "passed"}), [R], [], [A, B]) == expected
    assert score(sample(mapping), sample({R: "failed"}), [R], [], [A, B]) == 0


@pytest.mark.parametrize("fault", ["empty", "skip", "missing", "collection", "crash", "setup", "teardown", "duplicate", "xfail", "contradiction"])
def test_fail_closed(fault):
    f = sample({A: "passed", B: "passed"})
    if fault == "empty":
        f = sample({})
    elif fault == "skip":
        f["records"][A]["call"]["outcome"] = "skipped"
    elif fault == "missing":
        del f["records"][A]
    elif fault == "collection":
        f["errors"] = ["ImportError"]
    elif fault == "crash":
        f["code"] = 3
    elif fault in ("setup", "teardown"):
        f["records"][A][fault]["outcome"] = "failed"
    elif fault == "duplicate":
        f["collected"].append(A)
    elif fault == "xfail":
        f["records"][A]["call"]["xfail"] = True
    else:
        f["code"] = 1
    with pytest.raises(ValueError):
        score(f, sample({R: "passed"}), [R], [], [A, B])


def test_preexisting_platform_skips():
    r = sample({R: "passed", "win": "skipped"})
    inv = inventory(r)
    assert inv == {"passed": [R], "skipped": ["win"], "xfailed": []}
    assert score(sample({A: "passed"}), r, [R], ["win"], [A]) == 1
    with pytest.raises(ValueError, match="required"):
        score(sample({A: "passed"}), r, [R, "win"], [], [A])


def test_upstream_xfail_must_be_measured_and_cannot_mask_new_failure():
    r = sample({R: "passed", "known": "skipped"})
    r["records"]["known"]["call"]["xfail"] = True
    inv = inventory(r)
    assert inv["xfailed"] == ["known"]
    assert score(sample({A: "passed"}), r, [R], [], [A], inv["xfailed"]) == 1
    with pytest.raises(ValueError):
        score(sample({A: "passed"}), r, [R, "known"], [], [A])


def test_recorder_and_reward_with_real_pytest_phases(tmp_path, monkeypatch):
    from codefoundry.assets.pytest_driver import Recorder
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.chdir(tmp_path)
    # Fixed, factory-owned unit-test inputs. No generated or repository code runs on the host.
    write(tmp_path / "test_fixture_feature.py", 'import os\n\ndef test_behavior():\n'
          '    assert os.environ["CF_UNIT_RESULT"] == "enabled", "Missing expected feature"\n')
    write(tmp_path / "test_fixture_existing.py", 'def test_existing():\n    assert 3 + 4 == 7\n')
    def run(file):
        rec = Recorder({})
        code = pytest.main(["-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path), file], plugins=[rec])
        return dict(collected=rec.collected, records=rec.records, errors=rec.errors, code=int(code))
    cases = {"test_fixture_feature.py::test_behavior": "Missing expected feature"}
    for mode, value, expected in [("nop", "missing", 0.0), ("oracle", "enabled", 1.0)]:
        monkeypatch.setenv("CF_UNIT_RESULT", value)
        feature = run("test_fixture_feature.py")
        regression = run("test_fixture_existing.py")
        assert verify_mode(mode, feature, regression, ["test_fixture_existing.py::test_existing"], [], cases, expected) == expected


def test_nop_failure_reason_and_mutation_coverage():
    f, r = sample({A: "failed"}), sample({R: "passed"})
    case = {A: "Missing expected feature"}
    verify_mode("nop", f, r, [R], [], case, 0)
    with pytest.raises(ValueError, match="exercised"):
        verify_mode("mutation", f, r, [R], [], case, 0, {"killed_by": A, "lines": [7]})
    f["records"][A]["call"]["hits"] = [7]
    verify_mode("mutation", f, r, [R], [], case, 0, {"killed_by": A, "lines": [7]})
    f["records"][A]["call"]["exc"] = "ModuleNotFoundError"
    with pytest.raises(ValueError, match="assertion"):
        verify_mode("nop", f, r, [R], [], case, 0)
    with pytest.raises(ValueError):
        verify_mode("oracle", f, r, [R], [], case, float("nan"))


def test_trial_requires_all_artifacts(tmp_path, package):
    meta = read(package / "provenance.json")
    job = tmp_path / "jobs"
    trial = job / "job" / "task__id"
    dump(trial / "result.json", trial_record(trial, package, "oracle", 1.0))
    with pytest.raises(ValueError, match="Missing verifier reward"):
        inspect_trial(job, package, "oracle", meta)
    logs = trial / "verifier"
    write(logs / "reward.txt", "1.0")
    expected = {"head": meta["base_commit"], "untracked": [], "changes": meta["oracle_changes"]}
    dump(logs / "workspace.json", {"before": expected, "after": expected})
    dump(logs / "feature.json", sample({k: "passed" for k in meta["cases"]}))
    dump(logs / "regression.json", sample({R: "passed"}))
    assert inspect_trial(job, package, "oracle", meta)["reward"] == 1
    write(trial / "agent/exit-code.txt", "1")
    with pytest.raises(ValueError, match="oracle script"):
        inspect_trial(job, package, "oracle", meta)


def test_trial_rejects_wrong_package_and_classifies_sandbox_failure(tmp_path, package):
    from codefoundry.io import Blocked
    meta = read(package / "provenance.json")
    job = tmp_path / "jobs"
    trial = job / "job" / "fixture-trial"
    result = trial_record(trial, package, "nop", 0.0)
    path = trial / "result.json"
    dump(path, {**result, "task_checksum": "0"*64})
    with pytest.raises(ValueError, match="different task snapshot"):
        inspect_trial(job, package, "nop", meta)
    result["exception_info"] = {"exception_type": "SandboxBuildFailedError", "exception_message": "Fixture error",
                                "exception_traceback": "", "occurred_at": result["finished_at"]}
    dump(path, result)
    with pytest.raises(Blocked, match="infrastructure"):
        inspect_trial(job, package, "nop", meta)


@pytest.mark.parametrize("change", [dict(clean=False), dict(hidden_asset_dirs=["/tests"]),
                                    dict(hidden_asset_dirs=["/solution"]), dict(click_module="/other/click/__init__.py"),
                                    dict(head="0"*40)])
def test_baseline_rejects_dirty_or_wrong_image(change):
    sha = "1"*40
    expected = dict(head=sha, clean=True, hidden_asset_dirs=[], click_module="/repo/src/click/__init__.py")
    raw = {**sample({R: "passed"}), "image_inspection": {"before": expected, "after": expected}}
    assert baseline_inventory(raw, sha)["passed"] == [R]
    raw["image_inspection"]["before"] = {**expected, **change}
    with pytest.raises(ValueError, match="clean pinned Click"):
        baseline_inventory(raw, sha)


def test_command_timeout_keeps_evidence(tmp_path):
    import sys
    from codefoundry.io import Blocked
    with pytest.raises(Blocked):
        logged([sys.executable, "-c", "import time; time.sleep(2)"], tmp_path, time.time()+.1, 10)
    event = read(tmp_path / "command.json")
    assert "timed out" in event["failure"]


def trial_record(trial, task, agent, reward):
    pytest.importorskip("harbor")
    from codefoundry.validation import task_checksum
    return dict(task_name=task.name, trial_name=trial.name, trial_uri="file:///fixture",
                task_id={"path": str(task)}, task_checksum=task_checksum(task),
                config={"task": {"path": str(task)}, "agent": {"name": agent}}, agent_info={"name": agent, "version": "test"},
                finished_at="2026-01-01T00:00:01+00:00", verifier_result={"rewards": {"reward": reward}})


def test_validation_cache_requires_intact_artifacts_and_job_files(tmp_path, package, monkeypatch):
    from pathlib import Path
    from codefoundry import validation
    pytest.importorskip("harbor")
    calls = []
    def fixture_job(args, out, deadline, seconds):
        dump(out / "command.json", dict(argv=args, fixture=True))
        task = Path(args[args.index("-p") + 1])
        trial = Path(args[args.index("-o") + 1]) / "test-job" / "test-trial"
        agent = args[args.index("-a") + 1]
        mode = "mutation" if (task / "tests/trace.json").exists() else agent
        calls.append(mode)
        meta = read(task / "provenance.json")
        features = {n: "failed" if mode == "nop" or (mode == "mutation" and n == meta["mutation"]["killed_by"]) else "passed"
                    for n in meta["cases"]}
        feature = sample(features)
        for n in features:
            feature["records"][n]["call"].update(message=meta["cases"][n], hits=meta["mutation"]["lines"] if mode == "mutation" else [])
        value = sum(x == "passed" for x in features.values()) / len(features)
        changes = {"nop": {}, "oracle": meta["oracle_changes"], "mutation": meta["mutant_changes"]}[mode]
        state = dict(head=meta["base_commit"], changes=changes, untracked=[])
        dump(trial / "result.json", trial_record(trial, task, agent, value))
        dump(trial / "verifier/workspace.json", dict(before=state, after=state))
        dump(trial / "verifier/feature.json", feature)
        dump(trial / "verifier/regression.json", sample({R: "passed"}))
        write(trial / "verifier/reward.txt", str(value))
    monkeypatch.setattr(validation, "logged", fixture_job)
    output = tmp_path / "checks"
    def run():
        result = validation.validate(package, output, time.time() + 10)
        assert result.passed, result.detail
    run()
    run()
    assert calls == ["nop", "oracle", "mutation"]
    reward = next(output.glob("*/oracle/*/jobs/*/*/verifier/reward.txt"))
    reward.write_text("0")
    run()
    assert calls[-1] == "oracle" and len(calls) == 4
    next(output.glob("*/mutation/verified.json")).write_text("{")
    run()
    assert calls[4:] == ["mutation"]
    with (package / "instruction.md").open("a") as f:
        f.write("Updated wording.")
    run()
    assert calls[5:] == ["nop", "oracle", "mutation"]
