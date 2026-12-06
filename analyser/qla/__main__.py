"""Command line: python3 -m qla <trace.jsonl[.gz]> [--process NAME] [--json OUT]"""
from __future__ import annotations

import argparse
import json
import sys

from . import analyse, model, report, trace


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla", description="QNX latency root-cause analyser")
    ap.add_argument("trace", help="kevdump output (.jsonl or .jsonl.gz)")
    ap.add_argument("--process", help="only report victims in processes whose name contains this")
    ap.add_argument("--json", help="write the root causes as JSON to this file")
    ap.add_argument("--stories", action="store_true",
                    help="also print one plain sentence for every single delay")
    ap.add_argument("--min-inversion-us", type=float, default=500.0)
    ap.add_argument("--min-same-prio-us", type=float, default=1000.0)
    a = ap.parse_args(argv)

    tr = trace.load(a.trace)
    m = model.build(tr)
    opt = analyse.Options(min_inversion_us=a.min_inversion_us,
                          min_same_prio_us=a.min_same_prio_us, process=a.process)
    findings = analyse.analyse(m, opt)
    causes = [report.describe(m, g) for g in report.group(findings)]
    print(report.text(m, causes))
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
            json.dump({"trace": a.trace, "causes": causes}, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
