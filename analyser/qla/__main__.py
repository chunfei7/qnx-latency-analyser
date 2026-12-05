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
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"trace": a.trace, "causes": causes}, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
