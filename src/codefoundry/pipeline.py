from __future__ import annotations

import os
import shutil
import time
import uuid
from pathlib import Path

from .io import RUN_DEADLINE, Blocked, Invalid, cmd, dump, fingerprint, read, remaining, run_lock
from .models import Assessment, Candidate, CandidateRecord, Config, Implementation, Review, Tests, plan_schema
from .package import build
from .planner import duplicate, duplicate_implementation, instruction
from .provider import Compatible, FixtureAdapter, Session
from .reporting import intact, matches_baseline, report, review_digest
from .repository import Repository, URL
from .validation import baseline, doctor, prepare_baseline, validate


def start(repo: Path, revision: str, count: int, cfg: Config, root: Path, *, upstream="refs/remotes/origin/main", fixtures=None):
    if not 1 <= count <= 20 or count + cfg.limits.candidate_surplus > 32:
        raise Invalid("Requested count must be 1–20 and total proposals at most 32")
    if root.resolve().is_relative_to(repo.resolve()):
        raise Invalid("Choose an output directory outside the source clone")
    fixture = cfg.provider.kind == "fixture"
    if fixture and fixtures is None:
        raise Invalid("Fixture mode requires explicitly supplied test responses")
    state = dict(format=1, status="proposed", config=cfg.model_dump(), repo=str(repo.resolve()), revision=revision,
                 upstream_ref=upstream, count=count, fixture=fixture, created=time.time(), elapsed_seconds=0.,
                 candidates=[], interventions=[], reason="")
    with run_lock(root):
        if any(p.name != ".lock" for p in root.iterdir()):
            raise Invalid("Choose a fresh run directory or use resume")
        if fixture:
            dump(root / "fixture-responses.json", fixtures)
        dump(root / "run.json", state)
    return resume(root)


def require_tools(state, root):
    state["checks"] = doctor()
    p, limits = state["config"]["provider"], state["config"]["limits"]
    state["model_settings"] = dict(endpoint_set=bool(p["endpoint"]), model=p["model"] or None,
                                  credential_present=bool(os.environ.get(p["credential_env"])),
                                  calls_limit=limits["calls"], tokens_limit=limits["tokens"])
    dump(root / "run.json", state)
    missing = [f"{k}: {v['remedy']}" for k, v in state["checks"].items() if not v["ok"]]
    if missing:
        raise Blocked(" ".join(missing))


def generate_attempt(session, repo, info, pack, inv, c, earlier, path, feedback, fixture):
    path.mkdir(parents=True, exist_ok=True)
    ev = {key: repo.evidence(info[key], c) for key in ("base_commit", "upstream_commit")}
    dump(path / "novelty.json", ev)
    small = {k: {f: v for f, v in obj.items() if f != "searched_paths"} for k, obj in ev.items()}
    if any(set(c.area) - set(obj["excerpts"]) for obj in ev.values()):
        raise Invalid("Candidate targets missing source at baseline or upstream")
    if any(not obj["hits"] for obj in ev.values()):
        raise Invalid("Insufficient novelty evidence: search terms must identify a related existing capability")
    prior = [dict(behavior=a.behavior, mechanism=a.mechanism, criteria=a.criteria) for a in earlier]
    assessment = session.ask(c.slug + ".assess",
        "Assess the specific new feature against both revisions and prior candidates. Reject bug fixes, cosmetic "
        "or synonymous variants, ambiguous criteria, unsupported claims of absence, or insufficient evidence. "
        "Cite relevant inspected upstream paths and explain the nearest supported behavior and concrete difference.",
        dict(candidate=c.model_dump(), evidence=small, prior=prior), Assessment)
    dump(path / "assessment.json", assessment.model_dump())
    shown = set(ev["upstream_commit"]["excerpts"]) | {p for v in ev["upstream_commit"]["hits"].values() for p, _, _ in v["examples"]}
    if not assessment.approved() or not set(assessment.upstream_paths) <= shown:
        raise Invalid("Planning assessment rejected: " + assessment.rationale)
    req = instruction(c)
    inputs = dict(requirements=req, context=small["base_commit"]["excerpts"], feedback=feedback,
                  patterns=info["samples"])
    tests = session.ask(c.slug + ".tests",
        "Write observable pytest feature tests, each a unique top-level non-parametrized test function in test_feature.py. "
        "The verifier collects these separately from Click's tests/conftest.py; instantiate click.testing.CliRunner "
        "directly or define local fixtures when needed. "
        "Exercise the public API, interactions and boundary behavior. No filesystem inspection of solution/verifier, "
        "no network, pytest hooks, plugins, skip, xfail or monkeypatching implementation. Each baseline case must "
        "fail in its call phase via an assert with a specific literal message given in cases[].missing_message. "
        "Handle expected missing APIs narrowly inside each test; avoid unconditional failure or catching broad exceptions.",
        inputs, Tests)
    impl = session.ask(c.slug + ".implement",
        "Implement the requirements using exact unique before/after strings in the supplied existing files. "
        "Return sequential edits on the clean baseline. The mutation is ONE further edit relative to the fixed "
        "implementation that changes an executable line, violates a real acceptance criterion and is caught by "
        "the designated feature test. Don't edit imports alone for the mutation. Never touch tests or alter test execution.",
        {**inputs, "tests": tests.model_dump()}, Implementation)
    review = session.ask(c.slug + ".review",
        "Independently review the requirements, tests, reference edits and mutant. Reject vacuous, structural or "
        "self-fulfilling tests, overly broad baseline exception handling, mismatched assertions, implementation leaks, "
        "unreviewable code, unsafe operations, task files or logging access and trivial mutations. Explain any gap.",
        {**inputs, "tests": tests.model_dump(), "implementation": impl.model_dump()}, Review)
    dump(path / "review.json", review.model_dump())
    if not review.approved():
        raise Invalid("Alignment review rejected: " + review.rationale)
    package = path / "task"
    build(package, repo, info, pack, inv, c, tests, impl, fixture)
    return package


def validate_row(root, state, row, deadline, inv, selected):
    package = root / row["package"]
    if fingerprint(package) != row["fingerprint"] or review_digest(package) != row.get("review_sha256"):
        raise Invalid("Package changed since review; rebuild from the reviewed artifacts")
    meta = read(package / "provenance.json")
    if not matches_baseline(package, meta, state, inv):
        raise Invalid("Package differs from the pinned run baseline or complete regression inventory")
    overlap = duplicate_implementation(meta, [(r["candidate"]["slug"], read(root / r["package"] / "provenance.json")) for r in selected])
    if overlap:
        raise Invalid(overlap)
    row["status"] = "validating"
    dump(root / "run.json", state)
    result = validate(package, root / "validation" / row["candidate"]["slug"], deadline)
    row["history"].append(dict(at=time.time(), detail=result.detail, validation=result.model_dump()))
    if not result.passed:
        if result.category == "environment":
            row["status"] = "blocked"
            raise Blocked(result.detail)
        raise Invalid(result.detail)
    row["status"] = "fixture" if state["fixture"] else "accepted"


def export(root, state):
    out = root / "export"
    selected = [r for r in state["candidates"] if not state["fixture"] and r["status"] == "accepted" and intact(root, r)]
    expected = {f"task-{i:03}": r for i, r in enumerate(selected, 1)}
    if out.exists():
        for p in list(out.iterdir()):
            if p.name not in expected or fingerprint(p) != expected[p.name]["fingerprint"]:
                dest = root / "superseded" / uuid.uuid4().hex
                dest.parent.mkdir(exist_ok=True)
                p.rename(dest)
    for name, row in expected.items():
        if not (out / name).exists():
            out.mkdir(exist_ok=True)
            shutil.copytree(root / row["package"], out / name)


def resume(root: Path, *, verify_only=False, config: Config | None = None):
    root = root.resolve()
    with run_lock(root):
        state = read(root / "run.json")
        if config is not None:
            if config.provider.kind != state["config"]["provider"]["kind"]:
                raise Invalid("A run cannot switch fixture provenance")
            old = Config.model_validate(state["config"])
            if (root / "usage.json").exists() and old.provider != config.provider:
                raise Invalid("Use a fresh run to change provider after a model request")
            if (root / "usage.json").exists() and (old.limits.input_price, old.limits.output_price) != (config.limits.input_price, config.limits.output_price):
                raise Invalid("Use a fresh run to change pricing after a model request")
            state["interventions"].append(dict(at=time.time(), action="Operator updated configuration", previous=old.model_dump()))
            state["config"] = config.model_dump()
        cfg = Config.model_validate(state["config"])
        opened = time.time()
        if state.get("active_since") is not None:
            state["elapsed_seconds"] += max(0, opened - state["active_since"])
        state["active_since"] = opened
        dump(root / "run.json", state)
        deadline = opened + cfg.limits.duration_seconds - state["elapsed_seconds"]
        clock_token = RUN_DEADLINE.set(deadline)
        try:
            state["stop_type"] = ""
            remaining(deadline, 1)
            repo = Repository(Path(state["repo"]))
            if "base_commit" not in state:
                info = repo.inspect(state["revision"], state["upstream_ref"], state["fixture"])
                dump(root / "analysis.json", info)
                state.update(base_commit=info["base_commit"], upstream_commit=info["upstream_commit"])
            else:
                info = read(root / "analysis.json")
                if (info["base_commit"], info["upstream_commit"]) != (state["base_commit"], state["upstream_commit"]):
                    raise Invalid("Stored repository analysis does not match the pinned revisions")
            print(f"Baseline {info['base_commit']} · upstream {info['upstream_commit']}", flush=True)
            prepare_baseline(root, repo, info)
            require_tools(state, root)
            pack, inv = baseline(root, repo, info, deadline)
            if not state["fixture"] and not state.get("official_refs"):
                listing = cmd(["git", "ls-remote", URL, "refs/heads/main"], timeout=remaining(deadline, 45)).stdout.decode()
                if listing.split()[:1] != [info["upstream_commit"]]:
                    raise Blocked("Local upstream snapshot differs from GitHub main. Fetch origin and start a fresh run.")
                repo.git("merge-base", "--is-ancestor", info["base_commit"], info["upstream_commit"])
                state["official_refs"] = listing.strip()
                dump(root / "run.json", state)
            session = Session(root, cfg, deadline, FixtureAdapter(read(root / "fixture-responses.json")) if state["fixture"] else Compatible(cfg))
            if not state["candidates"] and not verify_only:
                n = state["count"] + cfg.limits.candidate_surplus
                plan = session.ask("plan", f"Propose exactly {n} distinct, medium or hard Click features. "
                    "Each must add user-visible behavior, with precise public API and interactions. No fixes, aliases, "
                    "constant changes or mere renames. Use only existing listed implementation paths. Provide search "
                    "terms for both synonyms and existing APIs. State the exact requirements and acceptance criteria.",
                    dict(analysis={k: v for k, v in info.items() if k != "commands"}), plan_schema(n))
                state["candidates"] = [CandidateRecord(candidate=c).model_dump() for c in plan.candidates[:n]]
                dump(root / "run.json", state)
            selected = [r for r in state["candidates"] if r["status"] in ("accepted", "fixture") and intact(root, r)]
            for index, row in enumerate(state["candidates"]):
                remaining(deadline, 1)
                if len(selected) >= state["count"]:
                    break
                c = Candidate.model_validate(row["candidate"])
                if row in selected:
                    continue
                if row["status"] == "rejected" or (verify_only and not row["package"]):
                    continue
                earlier = [Candidate.model_validate(r["candidate"]) for r in selected]
                dup = duplicate(c, earlier)
                if dup:
                    row.update(status="rejected")
                    row["history"].append(dict(at=time.time(), detail=dup))
                    continue
                while row["attempt"] <= cfg.limits.repair_attempts:
                    attempt = row["attempt"]
                    print(f"{c.slug} · attempt {attempt + 1}", flush=True)
                    path = root / "candidates" / f"{index + 1:03}-{c.slug}" / f"attempt-{attempt + 1}"
                    try:
                        if row["package"] is None or (not row.get("review_sha256") and not verify_only):
                            feedback = [h["detail"][-2200:] for h in row["history"] if h.get("repair_feedback")][-3:]
                            package = generate_attempt(session, repo, info, pack, inv, c, earlier, path, feedback, state["fixture"])
                            row.update(package=package.relative_to(root).as_posix(), fingerprint=fingerprint(package),
                                       review_sha256=review_digest(package), status="generated")
                            dump(root / "run.json", state)
                        validate_row(root, state, row, deadline, inv, selected)
                        selected.append(row)
                        break
                    except (Invalid, SyntaxError, ValueError, KeyError) as exc:
                        changed = str(exc).startswith("Package changed since review")
                        row["history"].append(dict(at=time.time(), attempt=attempt + 1, detail=str(exc)[:3000],
                                                   repair_feedback=not changed))
                        if verify_only:
                            row["status"] = "blocked"
                            break
                        if attempt >= cfg.limits.repair_attempts or str(exc).startswith("Planning assessment rejected"):
                            row["status"] = "rejected"
                            break
                        row.update(attempt=attempt + 1, package=None, fingerprint=None, status="proposed")
                    finally:
                        dump(root / "run.json", state)
            winners = sum(r["status"] == "accepted" and intact(root, r) for r in state["candidates"])
            state.update(status="accepted" if winners == state["count"] else "blocked",
                         reason="" if winners == state["count"] else "Fixture run; ineligible for submission." if state["fixture"]
                         else "Candidate pool or validation limits did not yield the requested count. Inspect attempt histories.")
        except (Blocked, Invalid, KeyError, ValueError, OSError) as exc:
            state.update(status="blocked", reason=str(exc), stop_type="prerequisite" if isinstance(exc, Blocked) else "invalid")
        finally:
            RUN_DEADLINE.reset(clock_token)
            state["active_since"] = None
            state["elapsed_seconds"] += time.time() - opened
            dump(root / "run.json", state)
            export(root, state)
            summary = report(root)
        return summary
