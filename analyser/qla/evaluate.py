"""Grade the analyser against the planted bugs.

For every workload we know in advance what was planted (expected/*.json).
The workload also measured itself from the inside with user events: how long
each wait took (WAIT_END), how late each job was (JOB_END), and when the bug
was triggered (INJECT). That stopwatch is the ground truth.

What the analyser itself reads from those markers, and what it does not:

  * Inversions and starvation are found from the kernel's thread events
    alone. WAIT_END and INJECT are never read by the analyser, so those
    checks are independent.
  * Deadline misses are different. The kernel does not know what a "job" or
    a "deadline" is, so the analyser has to read JOB_BEGIN, JOB_END and
    TASK_INFO to know when each job was released and when it was due. That
    makes "the same jobs were reported" a consistency check, not an
    independent one. What IS tested for deadline misses is the cause the
    analyser names (the job's own work, an equal-priority thread, ...),
    which it works out from thread events.

This script checks:

  1. Detection: every time the planted bug actually fired (per the
     stopwatch), the analyser reports it with the right kind, victim, culprit
     and, for inversions, the thread that held things up (and, where the
     spec gives one, the exact blocking chain).
  2. Timing: the analyser's durations agree with the stopwatch.
  3. No false positives. In a healthy program (nothing planted) anything the
     analyser reports about it is a false positive, with no exceptions. In a
     program with a planted bug, anything extra must be something the
     stopwatch confirms really happened (listed as "real but not planted",
     e.g. a disk driver getting in the way). A deadline miss the stopwatch
     saw must never go unreported.

Usage: python3 -m qla.evaluate traces/ expected/ [--md docs/RESULTS.md]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

from . import analyse, model, report, trace
from .trace import UEV_INJECT, UEV_WAIT_END

MATCH_MS = 2.0      # a stopwatch WAIT_END comes at most this long after the wait ends


def _short(label: str | None) -> str | None:
    return label.rsplit("/", 1)[-1] if label else None


def who(exp: dict) -> str:
    """The expected culprit(s) of one spec entry, in words."""
    return " and ".join(exp["culprits"]) if "culprits" in exp else (exp.get("culprit") or "itself")


def _culprit_ok(c: dict, exp: dict) -> bool:
    if "culprits" in exp:      # several threads share the blame (e.g. one hog per CPU)
        named = {_short(c.get("culprit"))} | {_short(a) for a in c.get("also", [])}
        return named == set(exp["culprits"])
    return _short(c.get("culprit")) == exp.get("culprit") and not c.get("also")


def ground_truth(m: model.Model) -> dict:
    tr = m.trace
    waits = [(tr.rel_ms(ev.t), ev.b) for ev in tr.user_events if ev.code == UEV_WAIT_END]
    injects = [(ev.t, ev.a) for ev in tr.user_events if ev.code == UEV_INJECT]
    js = analyse.jobs(m)
    misses = [j for j in js if j["deadline_us"] is not None and j["reported_us"] > j["deadline_us"]]
    return {"waits": waits, "injects": injects, "jobs": js, "misses": misses}


def _match_wait(o: dict, waits: list) -> tuple | None:
    end_ms = o["at_ms"] + o["waited_us"] / 1000
    for w in waits:
        if 0 <= w[0] - end_ms <= MATCH_MS:
            return w
    return None


def _planted_jobs(m: model.Model, exp: dict, gt: dict, victim: str) -> set:
    tr = m.trace
    mine = [j for j in gt["misses"] if tr.tname(j["thread"]) == victim]
    how = exp.get("planted_jobs")
    if how == "inject_job":
        slow = {a for _, a in gt["injects"]}
        return {j["job"] for j in mine if j["job"] in slow}
    if how == "overlap_inject":
        w = exp["window_us"] * tr.cycles_per_sec / 1e6
        return {j["job"] for j in mine
                if any(j["release"] < t + w and t < j["end"] for t, _ in gt["injects"])}
    return {j["job"] for j in mine}


def _confirmed(c: dict, gt: dict, m: model.Model) -> bool:
    """Does the workload's own stopwatch confirm every occurrence of c?"""
    if c["kind"] == "deadline_miss":
        missed = {(m.trace.tname(j["thread"]), j["job"]) for j in gt["misses"]}
        return all((_short(c["victim"]), o["job"]) in missed for o in c["occurrences"])
    if c["kind"] == "priority_inversion":
        for o in c["occurrences"]:
            w = _match_wait(o, gt["waits"])
            if w is None or abs(w[1] - o["waited_us"]) > 1000:
                return False
        return True
    return False


def grade(trace_path: str, spec: dict) -> dict:
    tr = trace.load(trace_path)
    m = model.build(tr)
    findings = analyse.analyse(m, analyse.Options())
    causes = [report.describe(m, g) for g in report.group(findings)]
    gt = ground_truth(m)
    wl = spec["workload"]

    # "cannot tell" entries (the trace lost data there) are neither detections
    # nor false positives; they are counted separately.
    cannot_tell = [c for c in causes if c["kind"] == "cannot_tell"]
    causes = [c for c in causes if c["kind"] != "cannot_tell"]
    in_wl = [c for c in causes if c["victim"].split("/")[0] == wl]
    outside = [c for c in causes if c["victim"].split("/")[0] != wl]
    matched, rows = set(), []
    for exp in spec["expect"]:
        hit = None
        for i, c in enumerate(in_wl):
            if i in matched or c["kind"] != exp["kind"] or _short(c["victim"]) != exp["victim"]:
                continue
            if not _culprit_ok(c, exp):
                continue
            if exp["kind"] == "priority_inversion" and not c["chain"].endswith(exp["holder"]):
                continue
            if "chain" in exp and c.get("chain") != exp["chain"]:
                continue
            if exp["kind"] == "deadline_miss" and c.get("cause") != exp["cause"]:
                continue
            hit = i
            break
        row = {"expect": exp, "found": hit is not None, "ok": False}
        c = in_wl[hit] if hit is not None else None
        if hit is not None:
            matched.add(hit)
        if exp["kind"] == "priority_inversion":
            fired = [w for w in gt["waits"] if w[1] >= exp["fired_wait_us"]]
            row["want_count"] = len(fired)
            row["not_fired"] = len(gt["waits"]) - len(fired)
            if c:
                pairs = [(o, _match_wait(o, fired)) for o in c["occurrences"]]
                row["got_count"] = len(pairs)
                row["count_ok"] = (all(w is not None for _, w in pairs)
                                   and len({w for _, w in pairs}) == len(fired) == len(pairs))
                errs = [abs(o["waited_us"] - w[1]) for o, w in pairs if w]
                row["wait_err_us_max"] = max(errs) if errs else None
                row["inversion_us"] = [round(o["main_culprit_us"]) for o in c["occurrences"]]
                row["inversion_ok"] = all(exp["culprit_cpu_us"] <= o["main_culprit_us"] <= o["waited_us"]
                                          for o in c["occurrences"])
                row["ok"] = row["count_ok"] and row["inversion_ok"]
            else:
                row["ok"] = row["want_count"] == 0
        elif exp["kind"] == "deadline_miss":
            planted = _planted_jobs(m, exp, gt, exp["victim"])
            row["want_count"] = len(planted)
            if c:
                got = {o["job"] for o in c["occurrences"]}
                row["got_count"] = len(got)
                # A late job that was not planted is still a true report if the
                # program's own stopwatch says that job was late (in a VM the
                # host can pause the guest in the middle of a job).
                late = {j["job"] for j in gt["misses"] if tr.tname(j["thread"]) == exp["victim"]}
                row["extra_real_jobs"] = len((got - planted) & late)
                row["jobs_ok"] = planted <= got and got <= late
                errs = [abs(o["response_us"] - o["reported_us"]) for o in c["occurrences"]]
                row["response_err_us_max"] = max(errs) if errs else None
                row["ok"] = row["jobs_ok"]
            else:
                row["ok"] = not planted
        else:   # same_priority_starvation: one per burst the program injected
            want = len(gt["injects"]) if exp["count"] == "inject" else exp["count"]
            row["want_count"] = want
            if c:
                row["got_count"] = c["count"]
                row["ok"] = c["count"] == want
        rows.append(row)

    extra = [c for i, c in enumerate(in_wl) if i not in matched]
    healthy = not spec["expect"]      # nothing planted: every report is a false positive
    real = [c for c in extra if not healthy and _confirmed(c, gt, m)]
    false_pos = [c for c in extra if healthy or not _confirmed(c, gt, m)]
    # every deadline miss the stopwatch saw must be reported by someone
    reported = {(_short(c["victim"]), o["job"]) for c in in_wl if c["kind"] == "deadline_miss"
                for o in c["occurrences"]}
    unreported = [(tr.tname(j["thread"]), j["job"]) for j in gt["misses"]
                  if tr.pname(j["thread"][0]) == wl and (tr.tname(j["thread"]), j["job"]) not in reported]
    ok = all(r["ok"] for r in rows) and not false_pos and not unreported
    return {"workload": wl, "planted": spec["planted"], "rows": rows, "real_unplanted": real,
            "false_positives": false_pos, "unreported_misses": unreported, "outside": outside,
            "pass": ok, "events": tr.n_raw, "cannot_tell": cannot_tell,
            "events_dropped": sum(g[3] for g in tr.gaps), "loss_known": tr.loss_known}


def markdown(results: list[dict]) -> str:
    out = ["# Results: planted bugs vs. analyser", "",
           "Generated by `python3 -m qla.evaluate`. Each trace is a real `.kev` capture from "
           "QNX 8.0 in QEMU, decoded with `libtraceparser`. \"Expected\" counts come from the "
           "program's own stopwatch: the number of times the planted bug actually fired.", "",
           "The `w*` programs were written together with the analyser. The `h*` programs "
           "(`workloads/heldout.c`) were written afterwards, to look for cases where its rules "
           "give the wrong answer; see `docs/EXPLAINER.md` section 8 for what they found.", "",
           "For deadline misses the analyser needs the program's job markers to know each "
           "deadline, so \"same jobs\" is a consistency check. What is being tested there is the "
           "cause it names.", "",
           "| Workload | Expected | Reported | Found / fired | Timing check | Real but not planted | False positives | Result |",
           "|---|---|---|---|---|---|---|---|"]
    for r in results:
        fp = len(r["false_positives"]) + len(r["unreported_misses"])
        if not r["rows"]:
            out.append("| %s | nothing | %s | - | - | %d | %d | %s |" % (
                r["workload"], "nothing" if not (r["false_positives"] or r["real_unplanted"])
                else "%d causes" % (len(r["false_positives"]) + len(r["real_unplanted"])),
                len(r["real_unplanted"]), fp, "PASS" if r["pass"] else "FAIL"))
        for row in r["rows"]:
            e = row["expect"]
            exp = "%s: %s by %s" % (e["kind"].replace("_", " "), e["victim"], who(e))
            timing = []
            if row.get("wait_err_us_max") is not None:
                timing.append("wait within %.0f us of self-measured" % row["wait_err_us_max"])
            if "inversion_us" in row:
                timing.append("culprit's share %s us (at least %d expected)"
                              % (row["inversion_us"], e["culprit_cpu_us"]))
            if row.get("response_err_us_max") is not None:
                timing.append("response within %.0f us of self-measured; same jobs: %s"
                              % (row["response_err_us_max"], "yes" if row.get("jobs_ok") else "NO"))
            if row.get("extra_real_jobs"):
                timing.append("%d more late job(s), not planted, confirmed by the program's stopwatch"
                              % row["extra_real_jobs"])
            if row.get("not_fired"):
                timing.append("%d round(s) where the bug did not fire, correctly not reported" % row["not_fired"])
            out.append("| %s | %s | %s | %s/%s | %s | %d | %d | %s |" % (
                r["workload"], exp, "yes" if row["found"] else "MISSED",
                row.get("got_count", 0), row["want_count"], "; ".join(timing) or "-",
                len(r["real_unplanted"]), fp, "PASS" if r["pass"] else "FAIL"))
    out += ["", "## Real but not planted (confirmed by the program's own stopwatch)", ""]
    any_real = False
    for r in results:
        for c in r["real_unplanted"]:
            any_real = True
            out.append("- %s: %s, %d time(s) - %s" % (r["workload"], c["title"], c["count"], c["what"]))
    if not any_real:
        out.append("- none")
    out += ["", "## Reported outside the workload process (not graded)", ""]
    any_out = False
    for r in results:
        for c in r["outside"]:
            any_out = True
            out.append("- %s: %s, victim %s - %s" % (r["workload"], c["title"], c["victim"], c["what"]))
    if not any_out:
        out.append("- none")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.evaluate")
    ap.add_argument("traces")
    ap.add_argument("expected")
    ap.add_argument("--md", help="write a markdown scorecard here")
    a = ap.parse_args(argv)
    results = []
    for spec_path in sorted(glob.glob(os.path.join(a.expected, "*.json"))):
        spec = json.load(open(spec_path))
        tp = os.path.join(a.traces, spec["workload"] + ".jsonl.gz")
        results.append(grade(tp, spec))
    md = markdown(results)
    print(md)
    if a.md:
        os.makedirs(os.path.dirname(a.md) or ".", exist_ok=True)
        open(a.md, "w").write(md)
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
