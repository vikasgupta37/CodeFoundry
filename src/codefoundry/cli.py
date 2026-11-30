from __future__ import annotations

import argparse
import sys
import time
import uuid
from pathlib import Path

from pydantic import ValidationError

from .io import Blocked, Invalid, dump, read, run_lock
from .models import Config
from .pipeline import export, resume, start
from .reporting import report
from .repository import Repository
from .validation import baseline, doctor, validate


def parser():
    cli = argparse.ArgumentParser(prog="codefoundry", description="Build and verify independent Click feature tasks.")
    sub = cli.add_subparsers(dest="command", required=True)
    d = sub.add_parser("doctor", help="Check Python, Git, Linux Docker, Compose and Harbor 0.25.x")
    d.add_argument("--json", type=Path, help="Write machine-readable diagnostics")
    a = sub.add_parser("analyze", help="Inspect two immutable Git revisions without touching the checkout")
    g = sub.add_parser("generate", help="Generate candidates, run validation and export accepted packages")
    for p in (a, g):
        p.add_argument("--repo", type=Path, required=True, help="Local pallets/click clone")
        p.add_argument("--commit", required=True, help="Tag, revision or full commit hash")
        p.add_argument("--upstream", default="refs/remotes/origin/main", help="Locally fetched upstream revision")
    a.add_argument("--out", type=Path, default=Path("runs/analysis"))
    a.add_argument("--verify-baseline", action="store_true", help="Build the pinned image and run complete upstream pytest")
    g.add_argument("--config", type=Path, required=True)
    g.add_argument("--count", type=int, default=5)
    g.add_argument("--out", type=Path, help="Fresh run directory")
    v = sub.add_parser("validate", help="Recheck a package or all generated packages in a run")
    target = v.add_mutually_exclusive_group(required=True)
    target.add_argument("--task", type=Path)
    target.add_argument("--run", type=Path)
    v.add_argument("--out", type=Path, help="Evidence directory for standalone validation")
    for name, help_text in [("resume", "Continue a saved run and reuse successful calls"), ("report", "Refresh HTML and JSON evidence")]:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--run", type=Path, required=True)
        if name == "resume":
            p.add_argument("--config", type=Path, help="Explicitly update settings or limits and record the intervention")
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "doctor":
            checks = doctor()
            for k, v in checks.items():
                print(f"{'OK' if v['ok'] else 'MISSING'}  {k}  {v['output'] if v['ok'] else v['remedy']}")
            if args.json:
                dump(args.json, checks)
            return 0 if all(v["ok"] for v in checks.values()) else 3
        if args.command == "analyze":
            if args.out.resolve().is_relative_to(args.repo.resolve()):
                raise Invalid("Choose an analysis directory outside the source clone")
            repo = Repository(args.repo)
            info = repo.inspect(args.commit, args.upstream)
            dump(args.out / "analysis.json", info)
            print(f"Baseline {info['base_commit']}\nUpstream {info['upstream_commit']}\nAnalysis {args.out.resolve()}")
            if args.verify_baseline:
                _, inv = baseline(args.out.resolve(), repo, info, time.time() + 1800)
                print(f"Baseline passed {len(inv['passed'])} required regressions")
            return 0
        if args.command == "validate" and args.task:
            task = args.task.resolve()
            root = (args.out or task.parent / (task.name + "-validation")).resolve()
            if root == task or root.is_relative_to(task):
                raise Invalid("Evidence directory must be outside the task")
            with run_lock(root):
                res = validate(task, root, time.time() + 5400)
                dump(root / "validation.json", res.model_dump())
            print(f"{res.detail}\nEvidence {root}")
            return 0 if res.passed else 3 if res.category == "environment" else 4
        if args.command == "generate":
            root = args.out or Path("runs") / (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6])
            summary = start(args.repo, args.commit, args.count, Config.load(args.config), root, upstream=args.upstream)
        else:
            root = args.run
            if not (root / "run.json").is_file():
                raise Invalid("Missing run.json; supply a CodeFoundry run directory")
            if args.command == "report":
                with run_lock(root):
                    export(root, read(root / "run.json"))
                    summary = report(root)
            else:
                cfg = Config.load(args.config) if getattr(args, "config", None) else None
                summary = resume(root, verify_only=args.command == "validate", config=cfg)
        print(f"{summary['accepted']}/{summary['requested']} accepted. {summary['reason']}\nReport {(root / 'report.html').resolve()}")
        if args.command == "report":
            return 0
        if summary["stop_type"] == "prerequisite":
            return 3
        return 0 if summary["status"] == "verified" else 4
    except ValidationError as exc:
        errors = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_input=False)]
        print("Invalid configuration or data: " + "; ".join(errors), file=sys.stderr)
        return 2
    except (Blocked, Invalid, OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 3 if isinstance(exc, Blocked) else 2
