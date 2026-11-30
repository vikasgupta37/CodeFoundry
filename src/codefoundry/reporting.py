from html import escape
from pathlib import Path

from .io import Blocked, dump, fingerprint, read, write, digest
from .models import Assessment, Review
from .validation import cached_trial, recorded_baseline


def review_digest(package):
    parent = package.parent
    if not Review.model_validate(read(parent / "review.json")).approved():
        raise ValueError("Implementation review did not approve this package")
    if not Assessment.model_validate(read(parent / "assessment.json")).approved():
        raise ValueError("Planning assessment did not approve this package")
    return digest("".join(digest((parent / name).read_bytes()) for name in ("assessment.json", "review.json", "novelty.json")))


def matches_baseline(pkg, meta, state, inv):
    return (meta["base_commit"] == state["base_commit"] and meta["upstream_commit"] == state["upstream_commit"]
            and meta["fixture"] is state["fixture"] and all(
                read(pkg / "tests" / name) == inv.get(key, []) for key, name in
                (("passed", "pass_to_pass.json"), ("skipped", "baseline_skips.json"), ("xfailed", "baseline_xfails.json"))))


def intact(run: Path, row: dict) -> bool:
    try:
        pkg = run / row["package"]
        fp = fingerprint(pkg)
        if fp != row["fingerprint"] or review_digest(pkg) != row.get("review_sha256"):
            return False
        state = read(run / "run.json")
        baseline = recorded_baseline(run / "baseline", state["base_commit"])
        meta = read(pkg / "provenance.json")
        if baseline is None or not matches_baseline(pkg, meta, state, baseline[1]):
            return False
        recorded = next((h["validation"] for h in reversed(row["history"]) if "validation" in h), {})
        modes = ("nop", "oracle", "mutation")
        if not recorded.get("passed") or recorded.get("fingerprint") != fp or [p["mode"] for p in recorded["passes"]] != list(modes):
            return False
        for mode, saved in zip(modes, recorded["passes"], strict=True):
            phase = run / "validation" / row["candidate"]["slug"] / fp / mode
            observed = cached_trial(phase, fp, mode, meta)
            if observed is None or any(saved.get(k) != v for k, v in observed.items() if k != "trial"):
                return False
        return True
    except (Blocked, OSError, KeyError, TypeError, ValueError, ImportError):
        return False


def report(run: Path):
    state = read(run / "run.json")
    rows, accepted = [], []
    for row in state["candidates"]:
        status = row["status"]
        if status in ("accepted", "fixture") and not intact(run, row):
            status = "stale"
        if status == "accepted" and not state["fixture"]:
            accepted.append(row["package"])
        rows.append({**row, "status": status})
    usage = read(run / "usage.json") if (run / "usage.json").exists() else []
    checked = recorded_baseline(run / "baseline", state.get("base_commit"))
    baseline = checked[0] if checked is not None else {}
    complete = len(accepted) == state["count"] and not state["fixture"]
    reason = state.get("reason", "")
    stale = [r["candidate"]["slug"] for r in rows if r["status"] == "stale"]
    if stale:
        reason = (reason + " Review or validation evidence needs rechecking for " + ", ".join(stale) + ".").strip()
    summary = dict(status="verified" if complete else "incomplete", run_state=state["status"],
                   requested=state["count"], accepted=len(accepted), packages=accepted,
                   reason=reason, stop_type=state.get("stop_type", ""), fixture=state["fixture"], candidates=rows,
                   baseline=state.get("base_commit"), upstream=state.get("upstream_commit"),
                   usage=usage, elapsed_seconds=state.get("elapsed_seconds", 0),
                   checks=state.get("checks", {}), model_settings=state.get("model_settings", {}),
                   baseline_verification=baseline, manual_interventions=state.get("interventions", []))
    dump(run / "report.json", summary)
    e = lambda x: escape(str(x))
    def link(name, label):
        return f'<a href="{e(name)}">{e(label)}</a>'
    table = "".join(f'<tr><td>{e(r["candidate"]["title"])}</td><td>{e(r["status"])}</td>'
                    f'<td>{r["attempt"] + 1}</td><td>{e(r["history"][-1]["detail"]) if r["history"] else ""}</td></tr>' for r in rows)
    checks = "".join(f'<li><b>{e(k)}</b> · {e(v["output"])} {e(v["remedy"] if not v["ok"] else "")}</li>' for k, v in summary["checks"].items())
    costs = ("Configured-rate estimate USD " + format(sum(u["reserved_or_estimated_usd"] for u in usage), ".4f")
             if state["config"]["limits"]["input_price"] is not None else "No price configured.")
    base_summary = (f"{baseline['passed']} passing regressions and {len(baseline['preexisting_skips'])} pre-existing skips."
                    if baseline else "The clean Docker build and full regression suite have no verified result.")
    model = summary["model_settings"]
    model_summary = (f"Model {e(model.get('model') or 'unconfigured')}. Call cap {model.get('calls_limit', 0)}, "
                     f"token cap {model.get('tokens_limit', 0)}.")
    artifacts = []
    for row in rows:
        package = row.get("package")
        if not package:
            continue
        proofs = [link(package + "/instruction.md", "Requirements"),
                  link(str(Path(package).parent.as_posix()) + "/novelty.json", "Upstream search"),
                  link(str(Path(package).parent.as_posix()) + "/review.json", "Review")]
        for h in row["history"]:
            for check in h.get("validation", {}).get("passes", []):
                trial = Path(check["trial"])
                if trial.is_relative_to(run.resolve()):
                    proofs.append(link(trial.relative_to(run.resolve()).as_posix() + "/result.json",
                                       f"{check['mode']} reward {check['reward']:g}"))
        artifacts.append(f"<li>{e(row['candidate']['title'])} · " + " · ".join(proofs) + "</li>")
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>CodeFoundry evidence</title><style>body{{max-width:62rem;margin:3rem auto;padding:0 1rem;font:16px/1.5 system-ui;color:#19342c}}
h1,h2{{line-height:1.2}}code{{overflow-wrap:anywhere}}td,th{{padding:.55rem;text-align:left;border-bottom:1px solid #cad7d0}}a{{color:#176556}}</style>
<h1>CodeFoundry run evidence</h1><p><strong>{summary['accepted']} of {summary['requested']} verified</strong> · {e(summary['status'])}</p>
<p>{e(summary['reason'])}</p><p>Baseline <code>{e(summary['baseline'])}</code><br>Upstream <code>{e(summary['upstream'])}</code></p>
<h2>Execution</h2><p>{e(base_summary)}</p><ul>{checks}</ul><p>{model_summary} {len(usage)} model requests recorded. {e(costs)} Elapsed time {summary['elapsed_seconds']:.1f} seconds.</p>
<h2>Candidates</h2>{('<table><tr><th>Feature</th><th>State</th><th>Attempt</th><th>Last outcome</th></tr>'+table+'</table>') if table else '<p>No candidates generated.</p>'}
{('<h2>Artifacts</h2><ul>' + ''.join(artifacts) + '</ul>') if artifacts else ''}
<p>{link('report.json','Machine-readable report')} · {link('run.json','Run history')} · {link('analysis.json','Repository analysis')}</p></html>"""
    write(run / "report.html", html)
    return summary
