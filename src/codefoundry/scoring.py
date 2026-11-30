"""Pure, strict scoring shared by the verifier and host evidence reader."""
import math


def outcomes(report):
    if not isinstance(report, dict):
        raise ValueError("Malformed pytest report")
    nodes, records = report.get("collected"), report.get("records")
    if (not isinstance(nodes, list) or not isinstance(records, dict) or report.get("errors") != []
            or not nodes or not all(isinstance(n, str) and n for n in nodes)
            or len(set(nodes)) != len(nodes) or set(records) != set(nodes)
            or type(report.get("code")) is not int or report["code"] not in (0, 1)):
        raise ValueError("Empty, incomplete, duplicate or uncollectable test inventory")
    result = {}
    for node, phases in records.items():
        if not isinstance(phases, dict) or not all(isinstance(p, dict) for p in phases.values()):
            raise ValueError(f"Malformed phase records: {node}")
        if phases.get("teardown", {}).get("outcome") != "passed":
            raise ValueError(f"Teardown error: {node}")
        setup = phases.get("setup", {}).get("outcome")
        expected = {"setup", "teardown"} if setup == "skipped" else {"setup", "call", "teardown"}
        if set(phases) != expected:
            raise ValueError(f"Incomplete or contradictory phases: {node}")
        if setup == "skipped":
            result[node] = "skipped"
        elif setup != "passed":
            raise ValueError(f"Setup error: {node}")
        else:
            call = phases["call"]
            result[node] = call.get("outcome")
            if (not isinstance(call.get("message"), str) or not isinstance(call.get("hits"), list)
                    or not all(type(line) is int and line > 0 for line in call["hits"])
                    or (result[node] == "passed" and call.get("exc") is not None)
                    or (result[node] == "failed" and not isinstance(call.get("exc"), str))):
                raise ValueError(f"Malformed call evidence: {node}")
        if result[node] not in ("passed", "failed", "skipped"):
            raise ValueError(f"Unknown outcome: {node}")
        if any(p.get("xfail") for p in phases.values()):
            if result[node] != "skipped":
                raise ValueError(f"Unexpected xpass or malformed xfail: {node}")
            result[node] = "xfailed"
    if (report["code"] == 1) != ("failed" in result.values()):
        raise ValueError("Process exit code contradicts report")
    return result


def inventory(regression):
    statuses = outcomes(regression)
    if "failed" in statuses.values() or "passed" not in statuses.values():
        raise ValueError("Baseline regression suite failed or had no passes")
    return {s: sorted(n for n, status in statuses.items() if status == s) for s in ("passed", "skipped", "xfailed")}


def score(feature, regression, required, allowed_skips, cases, expected_failures=()):
    features, regressions = outcomes(feature), outcomes(regression)
    if set(features) != set(cases) or not set(features.values()) <= {"passed", "failed"}:
        raise ValueError("Feature manifest mismatch or required feature skipped")
    full_manifest = [*required, *allowed_skips, *expected_failures]
    if not required or len(full_manifest) != len(set(full_manifest)) or set(regressions) != set(full_manifest):
        raise ValueError("Full regression collection differs from the verified baseline")
    if any(regressions[n] in {"skipped", "xfailed"} for n in required):
        raise ValueError("A required regression test skipped")
    if {n for n, status in regressions.items() if status == "xfailed"} != set(expected_failures):
        raise ValueError("Upstream expected-failure inventory changed")
    if any(v == "failed" for v in regressions.values()):
        return 0.0
    return sum(v == "passed" for v in features.values()) / len(features)


def verify_mode(mode, feature, regression, required, skipped, cases, reward, mutant=None, expected_failures=()):
    value = score(feature, regression, required, skipped, cases, expected_failures)
    if not math.isfinite(reward) or value != reward:
        raise ValueError("Reward disagrees with independently recomputed score")
    if "failed" in outcomes(regression).values():
        raise ValueError("Existing regression failed")
    if mode == "oracle" and value != 1:
        raise ValueError("Reference implementation failed feature tests")
    if mode == "nop":
        if value != 0:
            raise ValueError("Feature already partially supported on baseline")
        for n, message in cases.items():
            call = feature["records"][n]["call"]
            if call["exc"] != "AssertionError" or not (call["message"] == message or call["message"].startswith(message + "\n")):
                raise ValueError(f"Baseline failure lacks the reviewed missing-behavior assertion: {n}")
    if mode == "mutation":
        c = feature["records"][mutant["killed_by"]]["call"]
        if c["outcome"] != "failed" or c["exc"] != "AssertionError" or not set(c["hits"]) & set(mutant["lines"]):
            raise ValueError("Mutated line was not exercised and killed by the designated behavior test")
    return value
