"""Command line: python3 -m qla <trace.jsonl[.gz]> [--process NAME] [--check] [--risk] [--json OUT]

The report has up to four parts:
  root causes   delays that are in the recording, with who caused them
  near misses   waits that were on time here but are not protected (nearmiss.py)
  close calls   jobs that met their deadline with little to spare (noreturn.py)
  risk table    all of the above in one scored table, with --risk (risk.py)

Exit code, so the command can be used as a pass/fail gate in a build:
  0  no latency problem found (near misses are listed, and fail only with --strict)
  1  at least one root cause found
  2  wrong command line
  3  nothing found, but the trace lost events where it matters, so a clean
     pass cannot be given
"""
from __future__ import annotations

import argparse
import json
import sys

from . import analyse, model, nearmiss, noreturn, report, risk, trace

EXIT_CLEAN, EXIT_FOUND, EXIT_INCOMPLETE = 0, 1, 3


def verdict(causes: list[dict], max_delay_us: float = 0.0) -> tuple[int, list[str]]:
    """(exit code, one line per reason) for a list of described root causes."""
    found, unsure = [], []
    for d in causes:
        if d["kind"] != "cannot_tell":
            worst = max((o.get("waited_us") or o.get("ready_us") or o.get("response_us") or 0.0)
                        for o in d["occurrences"])
            if worst <= max_delay_us:
                continue
            who = " by %s" % " and ".join([d["culprit"]] + d.get("also", [])) if d.get("culprit") else ""
            found.append("%s: %s%s, %d time%s, worst %.1f ms"
                         % (d["title"], d["victim"], who, d["count"],
                            "" if d["count"] == 1 else "s", worst / 1000))
        else:
            unsure.append("%s: %s, %d time%s" % (d["title"], d["victim"], d["count"],
                                                 "" if d["count"] == 1 else "s"))
    if found:
        return EXIT_FOUND, found
    if unsure:
        return EXIT_INCOMPLETE, unsure
    return EXIT_CLEAN, []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="qla", description="QNX latency root-cause analyser",
        epilog="Exit code: 0 nothing found, 1 root cause found, "
               "3 nothing found but the trace lost events so it is not a clean pass.")
    ap.add_argument("trace", help="kevdump output (.jsonl or .jsonl.gz)")
    ap.add_argument("--process", help="only report victims in processes whose name contains this")
    ap.add_argument("--check", action="store_true",
                    help="pass/fail mode for a build: print one line per root cause and PASS or FAIL")
    ap.add_argument("--max-delay-ms", type=float, default=0.0,
                    help="with --check: only fail on delays longer than this")
    ap.add_argument("--strict", action="store_true",
                    help="with --check: a near miss (not late here, but not protected) also fails")
    ap.add_argument("--risk", action="store_true",
                    help="also print the timing risk table: every weakness, scored")
    ap.add_argument("--risk-md", help="write the timing risk table as markdown to this file")
    ap.add_argument("--json", help="write the root causes, near misses and risk table as JSON to this file")
    ap.add_argument("--stories", action="store_true",
                    help="also print one plain sentence for every single delay")
    ap.add_argument("--include-recorder", action="store_true",
                    help="also list delays of the trace recorder's own threads (tracelogger)")
    ap.add_argument("--min-inversion-us", type=float, default=500.0)
    ap.add_argument("--min-same-prio-us", type=float, default=4000.0,
                    help="report equal-priority starvation when one FIFO thread held the CPU this "
                         "long in one go (default 4000: one QNX round-robin timeslice)")
    a = ap.parse_args(argv)

    tr = trace.load(a.trace)
    m = model.build(tr)
    opt = analyse.Options(min_inversion_us=a.min_inversion_us, min_same_prio_us=a.min_same_prio_us,
                          process=a.process, include_recorder=True)
    findings = analyse.analyse(m, opt)
    hidden = 0
    if not a.include_recorder:
        mine = [f for f in findings if analyse.is_recorder(m, f.victim) and not f.unchecked]
        hidden = len(mine)
        findings = [f for f in findings if not analyse.is_recorder(m, f.victim)]
    causes = [report.describe(m, g) for g in report.group(findings)]
    code, reasons = verdict(causes, a.max_delay_ms * 1000.0)
    quiet = analyse.Options(min_inversion_us=a.min_inversion_us, process=a.process,
                            include_recorder=a.include_recorder)
    misses = nearmiss.near_misses(m, quiet)
    all_calls = [c for c in noreturn.job_stats(m) if not a.process or a.process in c["thread"]]
    late = {d["victim"] for d in causes if d["kind"] == "deadline_miss"}
    calls = [c for c in all_calls if c["margin_us"] is not None and c["thread"] not in late
             and c["margin_us"] <= noreturn.CLOSE_SHARE * c["deadline_us"]]
    table = risk.rows(m, causes, misses, all_calls)
    if a.strict and misses and code != EXIT_FOUND:
        code, reasons = EXIT_FOUND, []
    note = ("Not shown: %d delay%s of the measuring tools themselves (tracelogger, qla_provoke). Such delays exist "
            "only because the trace was being recorded. --include-recorder lists them."
            % (hidden, "" if hidden == 1 else "s")) if hidden else ""

    if a.check:
        for line in report.loss_summary(m):
            print(line.strip())
        for r in reasons:
            print(("FOUND  " if code == EXIT_FOUND else "UNSURE ") + r)
        for d in misses:
            c = d["candidates"][0] if d["candidates"] else None
            print("RISK   Near miss: %s waits for %s with no protection, %d time%s. %s"
                  % (d["victim"], d["low_name"], d["count"], "" if d["count"] == 1 else "s",
                     "%s could make each wait about %.1f ms instead of %.1f ms%s"
                     % (c["thread"], c["would_wait_us"] / 1000, d["wait_us"] / 1000,
                        ", enough to miss its %.1f ms deadline" % (d["deadline"]["deadline_us"] / 1000)
                        if c.get("late_by_us") else "") if c else
                     "Any thread with priority %d to %d adds to the wait" % tuple(d["band"])))
        for c in calls:
            print("CLOSE  %s: job %s met its %.1f ms deadline with %.1f ms to spare"
                  % (c["thread"], c["job"], c["deadline_us"] / 1000, c["margin_us"] / 1000))
        n = len(misses)
        risky = (", but %d near miss%s (see RISK above; --strict makes this a failure)"
                 % (n, "" if n == 1 else "es")) if n else ""
        print({EXIT_CLEAN: "PASS: no latency problem found" + risky,
               EXIT_FOUND: ("FAIL: %d root cause%s" % (len(reasons), "" if len(reasons) == 1 else "s")
                            if reasons else "FAIL: %d near miss%s (--strict)" % (n, "" if n == 1 else "es")),
               EXIT_INCOMPLETE: "INCOMPLETE: nothing found, but the trace lost events where it "
                                "matters. Record again before trusting a pass"}[code]
              + (" in %s" % a.process if a.process else ""))
    else:
        print(report.text(m, causes))
        if misses:
            print(nearmiss.text(m, misses, tr.pname(misses[0]["victim_key"][0])))
        if calls:
            print("\nCLOSE CALLS - ON TIME, WITH LITTLE TO SPARE")
            for c in calls:
                print("    " + noreturn.close_call_sentence(c))
        if a.risk:
            print("\n" + risk.text(table))
        if note:
            print("\n" + note)
        if a.stories:
            print("\nEvery delay, one by one:")
            for d in causes:
                for o in d["occurrences"]:
                    if o.get("story"):
                        print("  %9.1f ms  %s%s" % (o["at_ms"], o["story"],
                              "  With the fix: about %.1f ms." % (o["predicted_us"] / 1000)
                              if "predicted_us" in o else ""))
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"trace": a.trace, "exit_code": code, "causes": causes,
                       "near_misses": misses, "close_calls": calls, "risk_table": table,
                       "recorder_delays_not_shown": hidden}, f, indent=1, default=str)
    if a.risk_md:
        with open(a.risk_md, "w", encoding="utf-8") as f:
            f.write("# Timing risk table: %s\n\n%s\n" % (a.trace.split("/")[-1], risk.markdown(table)))
    return code


if __name__ == "__main__":
    sys.exit(main())
