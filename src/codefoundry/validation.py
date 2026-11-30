from __future__ import annotations

import importlib.metadata
import platform
import re
import shutil
import sys
import time
import uuid
import warnings
from datetime import datetime
from pathlib import Path

from .io import RUN_DEADLINE, Blocked, Invalid, cmd, digest, dump, executable, fingerprint, read, remaining, verifier_revision
from .models import Validation
from .package import ASSETS, environment, preflight
from .scoring import inventory, verify_mode


class TrialEvidenceError(Invalid):
    """Harbor returned invalid or unrelated grading artifacts."""


def doctor():
    results = {}
    def probe(name, args, match, hint):
        try:
            r = cmd(args, timeout=45, check=False)
            output = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
            value = (r.stdout.strip() or r.stderr.strip()).decode("utf-8", "replace")
            ok = r.returncode == 0 and bool(re.search(match, value))
        except Blocked as exc:
            ok, output = False, str(exc)
        results[name] = dict(ok=ok, command=args, output=output[:1500], remedy="" if ok else hint)
    results["python"] = dict(ok=sys.version_info >= (3, 12), output=platform.python_version(), remedy="Use Python 3.12+")
    probe("git", ["git", "--version"], r"git version", "Install Git and put it on PATH.")
    probe("docker", [executable("docker"), "info", "--format", "{{.OSType}}"], r"^linux$",
          "Start a Linux Docker Engine or Docker Desktop in Linux container mode and check docker info.")
    probe("compose", [executable("docker"), "compose", "version", "--short"], r"\d+\.\d+",
          "Enable Docker Compose v2 for Harbor.")
    probe("harbor", [executable("harbor"), "--version"], r"\b0\.25\.\d+\b",
          "Install the pinned Harbor group in the active Python environment.")
    try:
        from harbor.models.task.task import Task
        version = importlib.metadata.version("harbor")
        if not version.startswith("0.25."):
            raise ValueError("Wrong Harbor schema version")
    except (ImportError, ValueError) as exc:
        results["harbor"].update(ok=False, remedy=f"Install harbor==0.25.0 in this interpreter ({exc})")
    return results


def logged(args, out: Path, deadline: float, seconds: int, data=None):
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    event = {"argv": args, "started": started}
    dump(out / "command.json", event)
    try:
        p = cmd(args, timeout=remaining(deadline, seconds), data=data, check=False)
        (out / "stdout.log").write_bytes(p.stdout)
        (out / "stderr.log").write_bytes(p.stderr)
        event["exit_code"] = p.returncode
        if p.returncode:
            raise Invalid((p.stderr + p.stdout).decode("utf-8", "replace")[-2200:] or f"Exit {p.returncode}")
        return p.stdout
    except (Blocked, Invalid) as exc:
        event["failure"] = str(exc)
        for stream in ("stdout", "stderr"):
            if hasattr(exc, stream):
                (out / (stream + ".log")).write_bytes(getattr(exc, stream))
        raise
    finally:
        event["elapsed_seconds"] = round(time.time() - started, 3)
        dump(out / "command.json", event)


def prepare_baseline(root: Path, repo, info):
    base = root / "baseline"
    pack = base / "source.pack"
    pack_manifest = base / "pack.json"
    record = read(pack_manifest) if pack_manifest.is_file() else {}
    if not pack.exists() or record.get("verified_snapshot") != 1 or record.get("commit") != info["base_commit"] or record.get("sha256") != digest(pack.read_bytes()):
        commands = repo.pack(info["base_commit"], pack)
        dump(pack_manifest, dict(commit=info["base_commit"], sha256=digest(pack.read_bytes()), commands=commands, verified_snapshot=1))
    env = base / "environment"
    environment(env, pack, info["base_commit"])
    return pack, env


def baseline(root: Path, repo, info, deadline):
    base = root / "baseline"
    pack, env = prepare_baseline(root, repo, info)
    driver = (ASSETS / "pytest_driver.py").read_bytes()
    saved = base / "verified.json"
    cached = recorded_baseline(base, info["base_commit"])
    if cached is not None:
        return pack, cached[1]
    signature = digest(fingerprint(env) + digest(driver))
    work = base / ("check-" + uuid.uuid4().hex[:12])
    work.mkdir(parents=True)
    tag = "codefoundry-" + uuid.uuid4().hex[:14]
    docker = executable("docker")
    try:
        logged([docker, "build", "--iidfile", str(work / "image-id"), "-t", tag, str(env)], work / "build", deadline, 900)
        # A private container, no bind mounts or inherited credentials. The driver arrives on stdin.
        logged([docker, "create", "--name", tag, "--network", "none", "--cpus", "2", "--memory", "2g",
                "--pids-limit", "256", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "-i", tag, "python", "-", "/tmp/baseline.json", "baseline", "-"], work / "create", deadline, 60)
        try:
            logged([docker, "start", "-a", "-i", tag], work / "regression", deadline, 600, data=driver)
            logged([docker, "cp", tag + ":/tmp/baseline.json", str(work / "results.json")], work / "copy", deadline, 60)
        finally:
            cleanup = RUN_DEADLINE.set(None)
            try:
                logged([docker, "rm", "-f", tag], work / "cleanup", time.time() + 30, 30)
            finally:
                RUN_DEADLINE.reset(cleanup)
        report = work / "results.json"
        raw = read(report)
        inv = baseline_inventory(raw, info["base_commit"])
    except (ValueError, KeyError, OSError) as exc:
        raise Blocked(f"Clean baseline build or full pytest check failed: {exc}") from exc
    dump(saved, dict(signature=signature, base_commit=info["base_commit"], report=report.relative_to(base).as_posix(),
                     report_sha256=digest(report.read_bytes()), image_id=(work / "image-id").read_text().strip(),
                     passed=len(inv["passed"]), preexisting_skips=inv["skipped"], preexisting_xfails=inv["xfailed"],
                     image_inspection=raw["image_inspection"]))
    return pack, inv


def baseline_inventory(raw, commit):
    expected = dict(head=commit, clean=True, hidden_asset_dirs=[], click_module="/repo/src/click/__init__.py")
    if not isinstance(raw, dict) or raw.get("image_inspection") != {"before": expected, "after": expected}:
        raise Invalid("Baseline image must contain a clean pinned Click checkout and no staged solution or hidden tests")
    return inventory(raw)


def recorded_baseline(base, commit):
    try:
        record = read(base / "verified.json")
        path = (base / record["report"]).resolve()
        if not path.is_relative_to(base.resolve()) or record["base_commit"] != commit:
            return None
        expected = digest(fingerprint(base / "environment") + digest((ASSETS / "pytest_driver.py").read_bytes()))
        if expected != record["signature"] or digest(path.read_bytes()) != record["report_sha256"]:
            return None
        raw = read(path)
        inv = baseline_inventory(raw, commit)
        if (record["passed"] != len(inv["passed"]) or record["preexisting_skips"] != inv["skipped"]
                or record["preexisting_xfails"] != inv["xfailed"] or record["image_inspection"] != raw["image_inspection"]):
            return None
        return record, inv
    except (OSError, ValueError, KeyError, TypeError):
        return None


def inspect_trial(job: Path, task: Path, mode: str, meta: dict):
    candidates = list(job.glob("*/*/result.json"))
    if len(candidates) != 1:
        raise TrialEvidenceError("Expected exactly one completed Harbor trial result")
    trial = candidates[0].parent
    result = read(candidates[0])
    from harbor.models.trial.result import TrialResult
    parsed = TrialResult.model_validate(result)
    if result["task_name"] != task.name or result["task_checksum"] != task_checksum(task):
        raise TrialEvidenceError("Harbor graded a different task snapshot")
    agent = "nop" if mode == "nop" else "oracle"
    if result["trial_name"] != trial.name or result["agent_info"]["name"] != agent:
        raise TrialEvidenceError("Harbor trial identity or agent differs from the requested pass")
    if result.get("exception_info") or not result.get("finished_at") or (trial / "agent/exit-code.txt").exists():
        detail = str(result.get("exception_info"))[:700]
        log = trial / "verifier/test-stdout.txt"
        if log.is_file():
            detail += " " + log.read_text("utf-8", errors="replace")[-900:]
        if parsed.exception_info:
            cause = parsed.exception_info.policy.cause.value
            if cause in {"sandbox_failed", "model_provider_failed", "harbor_failed", "cancelled"}:
                raise Blocked(f"Harbor infrastructure failure: {detail}")
            if parsed.exception_info.exception_type in {"RewardFileNotFoundError", "RewardFileEmptyError", "VerifierOutputParseError"}:
                raise TrialEvidenceError(f"Harbor could not read the verifier reward: {detail}")
        raise Invalid("Harbor trial or oracle script reported an error: " + detail)
    datetime.fromisoformat(result["finished_at"])
    logs = trial / "verifier"
    if not (logs / "reward.txt").is_file():
        stderr = logs / "test-stderr.txt"
        detail = stderr.read_text("utf-8", errors="replace")[-1200:] if stderr.is_file() else ""
        raise TrialEvidenceError("Missing verifier reward " + detail)
    reward = float((logs / "reward.txt").read_text().strip())
    if result["verifier_result"]["rewards"] != {"reward": reward}:
        raise Invalid("Harbor reward and verifier artifact disagree")
    changes = {"nop": {}, "oracle": meta["oracle_changes"], "mutation": meta["mutant_changes"]}[mode]
    state = dict(head=meta["base_commit"], untracked=[], changes=changes)
    observed = read(logs / "workspace.json")
    if observed != dict(before=state, after=state):
        raise Invalid("Trial workspace differs from expected committed tree and patch")
    feature, regression = read(logs / "feature.json"), read(logs / "regression.json")
    try:
        verify_mode(mode, feature, regression, read(task / "tests/pass_to_pass.json"),
                    read(task / "tests/baseline_skips.json"), meta["cases"], reward, meta["mutation"],
                    read(task / "tests/baseline_xfails.json"))
    except ValueError as exc:
        failures = [f"{n}: {phase.get('message', '')[:240]}" for suite in (feature, regression)
                    if isinstance(suite, dict) and isinstance(suite.get("records"), dict)
                    for n, record in suite["records"].items() if isinstance(record, dict)
                    for phase in record.values() if isinstance(phase, dict) and phase.get("outcome") == "failed"
                    and isinstance(phase.get("message", ""), str)]
        raise Invalid(f"{exc}. {' | '.join(failures[:4])}") from exc
    return dict(mode=mode, reward=reward, trial=str(trial), feature_count=len(feature["collected"]),
                regression_count=len(regression["collected"]), task_checksum=result["task_checksum"],
                killed_by=meta["mutation"]["killed_by"] if mode == "mutation" else None)


def task_checksum(task):
    from harbor.models.task.task import Task
    # 0.25.0 writes this value into TrialResult.task_checksum.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return Task(task).checksum


def trial_package(attempt, fp, mode):
    return attempt / f"cf-{fp[:10]}-{mode}-{attempt.name}"


def cached_trial(phase, fp, mode, meta):
    try:
        record = read(phase / "verified.json")
        directory = record["directory"]
        if not re.fullmatch(r"[0-9a-f]{12}", directory):
            return None
        old = phase / directory
        staged = trial_package(old, fp, mode)
        if (record.get("verifier_revision") != verifier_revision() or not staged.is_dir()
                or fingerprint(staged) != record["snapshot_sha256"]
                or fingerprint(old / "jobs") != record["evidence_sha256"]
                or fingerprint(old / "command") != record["command_sha256"]):
            return None
        return inspect_trial(old / "jobs", staged, mode, meta)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def validate(task: Path, out: Path, deadline: float):
    task, out = task.resolve(), out.resolve()
    fp = fingerprint(task)
    passes = []
    try:
        if not importlib.metadata.version("harbor").startswith("0.25."):
            raise Blocked("Validation requires Harbor 0.25.x in the factory environment")
        meta = preflight(task)
    except (Blocked, importlib.metadata.PackageNotFoundError) as exc:
        return Validation(passed=False, category="environment", detail=str(exc), fingerprint=fp)
    except (ValueError, KeyError, OSError, SyntaxError) as exc:
        return Validation(passed=False, category="packaging", detail=str(exc), fingerprint=fp)
    for mode in ("nop", "oracle", "mutation"):
        phase = out / fp / mode
        cache = phase / "verified.json"
        try:
            cached = cached_trial(phase, fp, mode, meta)
            if cached is not None:
                passes.append(cached)
                continue
            attempt = phase / uuid.uuid4().hex[:12]
            attempt.mkdir(parents=True)
            package = trial_package(attempt, fp, mode)
            shutil.copytree(task, package)
            if fingerprint(package) != fp:
                raise Invalid("Package changed while creating the trial snapshot")
            if mode == "mutation":
                shutil.copyfile(package / "mutations/incorrect.patch", package / "solution/solution.patch")
                dump(package / "tests/trace.json", meta["mutation"])
                (package / "tests/trace.json").chmod(0o644)
            snapshot = fingerprint(package)
            args = [executable("harbor"), "run", "-p", str(package), "-a", "nop" if mode == "nop" else "oracle",
                    "-k", "1", "-o", str(attempt / "jobs"), "--no-delete", "-y", "--force-build", "--max-retries", "0"]
            logged(args, attempt / "command", deadline, 1800)
            if fingerprint(package) != snapshot:
                raise Invalid("Staged task snapshot changed during the Harbor execution")
            summary = inspect_trial(attempt / "jobs", package, mode, meta)
            passes.append(summary)
            dump(cache, dict(directory=attempt.name, snapshot_sha256=snapshot, verifier_revision=verifier_revision(), evidence_sha256=fingerprint(attempt / "jobs"),
                             command_sha256=fingerprint(attempt / "command")))
        except (Blocked, OSError, ValueError, KeyError, TypeError) as exc:
            kind = "environment" if isinstance(exc, Blocked) else {"nop": "test", "oracle": "implementation", "mutation": "task-definition"}[mode]
            reason = str(exc)
            if any(w in reason.lower() for w in ("docker daemon", "daemon is not running", "buildtimeout", "environmentbuilderror", "docker is not installed", "network policy")):
                kind = "environment"
            if isinstance(exc, (FileNotFoundError, KeyError, TypeError, TrialEvidenceError)):
                kind = "packaging"
            return Validation(passed=False, category=kind, detail=f"{mode}: {reason}", fingerprint=fp, passes=passes)
    if fingerprint(task) != fp:
        return Validation(passed=False, category="packaging", detail="Package changed during validation", fingerprint=fp, passes=passes)
    return Validation(passed=True, detail="Verified nop, oracle, complete regression suite and exercised mutation", fingerprint=fp, passes=passes)
