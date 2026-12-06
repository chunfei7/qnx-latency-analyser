"""Grade several independent captures of each workload (traces/runs/r*/).

One good trace could be luck. This runs the same grading as qla.evaluate on
every repeat capture and summarises how stable the answers are.

Usage: python3 -m qla.repeats ../traces/runs ../expected --md ../docs/REPEATS.md
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

from .evaluate import grade, who


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.repeats")
    ap.add_argument("runs")
    ap.add_argument("expected")
    ap.add_argument("--md")
    a = ap.parse_args(argv)
    run_dirs = sorted((d for d in glob.glob(os.path.join(a.runs, "r*")) if os.path.isdir(d)),
                      key=lambda d: int(os.path.basename(d)[1:]))
    specs = [json.load(open(p)) for p in sorted(glob.glob(os.path.join(a.expected, "*.json")))]
    lines = ["# Repeat runs: is the answer stable?", "",
             "Each workload was captured %d more times, each a fresh run on the QNX VM, "
             "and every trace was graded exactly like `docs/RESULTS.md`." % len(run_dirs), "",
             "| Workload | Planted cause | Runs passed | Found / times the bug fired, per run | "
             "Worst timing error vs. self-measured (us) | Culprit's share (us, min-max) | "
             "Real but not planted | False positives |",
             "|---|---|---|---|---|---|---|---|"]
    all_ok = True
    real_lines = []
    for spec in specs:
        res = []
        for d in run_dirs:
            tp = os.path.join(d, spec["workload"] + ".jsonl.gz")
            if os.path.exists(tp):
                res.append((d, grade(tp, spec)))
        passed = sum(r["pass"] for _, r in res)
        all_ok &= passed == len(res) and len(res) > 0
        fp = sum(len(r["false_positives"]) + len(r["unreported_misses"]) for _, r in res)
        real = sum(len(r["real_unplanted"]) for _, r in res)
        for d, r in res:
            for c in r["real_unplanted"]:
                real_lines.append("- %s, %s: %s, %d time(s) - %s"
                                  % (os.path.basename(d), spec["workload"], c["title"], c["count"], c["what"]))
        if not spec["expect"]:
            lines.append("| %s | none (healthy) | %d/%d | - | - | - | %d | %d |"
                         % (spec["workload"], passed, len(res), real, fp))
            continue
        for i, exp in enumerate(spec["expect"]):
            rows = [r["rows"][i] for _, r in res]
            for (d, _), row in zip(res, rows):
                if row.get("extra_real_jobs"):
                    real += row["extra_real_jobs"]
                    real_lines.append("- %s, %s: %d more late job(s) of %s that nobody planted. The "
                                      "program's own stopwatch confirms each was late. The analyser "
                                      "says the job's own work took longer than usual, which is all "
                                      "that can be seen from inside a VM when the host pauses it."
                                      % (os.path.basename(d), spec["workload"], row["extra_real_jobs"],
                                         exp["victim"]))
            found = ", ".join("%s/%s" % (row.get("got_count", 0), row["want_count"]) for row in rows)
            errs = [row.get("wait_err_us_max") or row.get("response_err_us_max") for row in rows]
            errs = [e for e in errs if e is not None]
            share = [v for row in rows for v in row.get("inversion_us", [])]
            lines.append("| %s | %s by %s | %d/%d | %s | %s | %s | %d | %d |" % (
                spec["workload"], exp["kind"].replace("_", " "), who(exp),
                passed, len(res), found, "%.0f" % max(errs) if errs else "-",
                "%d-%d" % (min(share), max(share)) if share else "-", real, fp))
    lines += ["", "## Real but not planted (confirmed by the program's own stopwatch)", ""]
    lines += real_lines or ["- none"]
    md = "\n".join(lines) + "\n"
    print(md)
    if a.md:
        open(a.md, "w").write(md)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
