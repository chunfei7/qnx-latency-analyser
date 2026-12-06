"""Fault injection: delete events from a good trace and see what the analyser says.

A real trace can lose events when the kernel's trace buffers fill up. The
kernel then writes a DROPPED marker when logging resumes. This tool does the
same to a complete trace on purpose: it removes every event in a time window
and writes the marker the kernel would have written.

  one damaged copy, to look at:
    python3 -m qla.lossdemo cut ../traces/w1_sem_inversion.jsonl.gz --at-ms 213 --for-ms 2 \\
        -o ../traces/lossy/w1_sem_inversion_cut.jsonl.gz

  the experiment (docs/LOSS.md): cut a window at many places around every
  planted delay, and count how often the answer is right, wrong, or an
  honest "cannot tell". Each cut is analysed twice: once as it is, and once
  "blind", with the DROPPED marker removed, which is what a tool that does
  not look for lost data would see.
    python3 -m qla.lossdemo sweep ../traces ../expected --md ../docs/LOSS.md
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import sys
from multiprocessing import Pool

from . import analyse, model, report, trace

C_CONTROL, CTL_DROPPED = 1, 8


def cut(rows: list[dict], a: int, b: int, marker: bool = True) -> list[dict]:
    """Remove every event with a <= t < b. With marker=True, add what the
    kernel writes when logging resumes: one DROPPED event per CPU that lost
    something, carrying the number of events lost."""
    out, lost = [], {}
    for o in rows:
        if a <= o["t"] < b:
            lost[o["cpu"]] = lost.get(o["cpu"], 0) + 1
        else:
            out.append(o)
    if marker:
        out += [{"t": b, "cpu": cpu, "c": C_CONTROL, "e": CTL_DROPPED, "d": [n, 0], "lossdemo": 1}
                for cpu, n in sorted(lost.items())]
    return out


def _answers(rows, header, path, process):
    """The analyser's answer for one set of rows: explained delays and "cannot tell"s."""
    tr = trace.from_rows(list(rows), header, path)
    m = model.build(tr)
    explained, unsure = [], []
    for f in analyse.analyse(m, analyse.Options()):
        if tr.pname(f.victim[0]) != process:
            continue
        at_ms = round(tr.rel_ms(f.start), 2)
        if f.uncertain:
            unsure.append((f.kind, tr.label(f.victim), at_ms, round(tr.rel_ms(f.end), 2)))
            continue
        # judged delay by delay: every thread blamed for a real share of it,
        # the blocking chain, and (for a late job) the cause
        blame = dict(f.detail.get("culprits", {}))
        top = max(blame.values(), default=0)
        for k, v in f.detail.get("on_other_cpus", {}).items():
            blame[k] = blame.get(k, 0) + v
        who = tuple(sorted(tr.label(k) for k, v in blame.items() if v >= report.ALSO_SHARE * top))
        chain = tuple(tr.tname(k) for k in f.detail.get("chain", ())) + tuple(f.detail.get("via", ()))
        explained.append((f.kind, tr.label(f.victim), who, chain, f.detail.get("cause"),
                          at_ms, round(tr.us(f.end - f.start) / 20)))
    return tr, explained, unsure


def sweep_one(args):
    path, process, for_ms, step_ms, pad_ms = args
    rows, header = trace.read_rows(path)
    tr, truth, _ = _answers(rows, header, path, process)
    cyc = lambda ms: int(ms * tr.cycles_per_sec / 1e3)
    truth_set = set(truth)
    # windows around every delay the complete trace explains
    spans = sorted({(t[5], t[6]) for t in truth})
    starts = set()
    for at_ms, len20 in spans:
        x = at_ms - pad_ms
        while x <= at_ms + len20 * 20 / 1000 + pad_ms:
            starts.add(round(x, 3))
            x += step_ms
    res = {"trace": os.path.basename(path).replace(".jsonl.gz", ""), "cuts": 0, "truth": len(truth)}
    for mode in ("honest", "blind"):
        res[mode] = {"right": 0, "wrong": 0, "cannot_tell": 0, "cuts_with_wrong": 0, "examples": [],
                     "silent": 0, "inside": 0, "start_lost": 0}
    for s in sorted(starts):
        a = tr.t0 + cyc(s)
        b = a + cyc(for_ms)
        res["cuts"] += 1
        for mode in ("honest", "blind"):
            _, explained, unsure = _answers(cut(rows, a, b, marker=(mode == "honest")), header, path, process)
            wrong = [e for e in explained if e not in truth_set]
            r = res[mode]
            r["right"] += len(explained) - len(wrong)
            r["wrong"] += len(wrong)
            r["cannot_tell"] += len(unsure)
            r["cuts_with_wrong"] += bool(wrong)
            # delays of the complete trace that this copy neither explains nor flags
            for t in truth:
                t_end = t[5] + t[6] * 20 / 1000
                if t in explained or any(u[1] == t[1] and u[2] <= t_end and u[3] >= t[5] for u in unsure):
                    continue
                if any(w[1] == t[1] and w[5] <= t_end and w[5] + w[6] * 20 / 1000 >= t[5] for w in wrong):
                    continue                      # already counted as a wrong answer
                if s <= t[5] and t_end <= s + for_ms:
                    r["inside"] += 1              # every event of this delay was deleted
                elif s - 0.02 <= t[5] <= s + for_ms + 0.02:
                    r["start_lost"] += 1          # the event that begins the delay was deleted
                else:
                    r["silent"] += 1
            if wrong and len(r["examples"]) < 2:
                w = wrong[0]
                near = min(truth, key=lambda t: abs(t[5] - w[5]))
                name = lambda ws: " and ".join(x.split("/")[-1] for x in ws) or "itself"
                r["examples"].append("cut at %.1f ms: said %s, %s by %s%s, lasting %.1f ms; the complete "
                                     "trace says %s by %s, lasting %.1f ms"
                                     % (s, w[0].replace("_", " "), w[1].split("/")[-1], name(w[2]),
                                        (" (%s)" % w[4]) if w[4] else "", w[6] * 20 / 1000,
                                        near[0].replace("_", " "), name(near[2]), near[6] * 20 / 1000))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.lossdemo")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cut")
    c.add_argument("trace")
    c.add_argument("--at-ms", type=float, required=True)
    c.add_argument("--for-ms", type=float, default=2.0)
    c.add_argument("-o", "--out", required=True)
    s = sub.add_parser("sweep")
    s.add_argument("traces")
    s.add_argument("expected")
    s.add_argument("--for-ms", type=float, default=1.0)
    s.add_argument("--step-ms", type=float, default=1.0)
    s.add_argument("--pad-ms", type=float, default=2.0)
    s.add_argument("--md")
    a = ap.parse_args(argv)

    if a.cmd == "cut":
        rows, header = trace.read_rows(a.trace)
        t0 = min(o["t"] for o in rows)
        cps = float(header["cycles_per_sec"])
        x = t0 + int(a.at_ms * cps / 1e3)
        out = cut(rows, x, x + int(a.for_ms * cps / 1e3))
        out.sort(key=lambda o: o["t"])
        header = dict(header, control=1, damaged_on_purpose="%.1f ms removed at %.1f ms" % (a.for_ms, a.at_ms))
        with gzip.open(a.out, "wt") as f:
            for o in out:
                f.write(json.dumps(o, separators=(",", ":")) + "\n")
            f.write(json.dumps(header, separators=(",", ":")) + "\n")
        print("wrote %s (%d of %d events removed)" % (a.out, len(rows) - sum(1 for o in out if "lossdemo" not in o), len(rows)))
        return 0

    jobs = []
    for sp in sorted(glob.glob(os.path.join(a.expected, "*.json"))):
        spec = json.load(open(sp))
        tp = os.path.join(a.traces, spec["workload"] + ".jsonl.gz")
        if spec["expect"] and os.path.exists(tp):
            jobs.append((tp, spec["workload"], a.for_ms, a.step_ms, a.pad_ms))
    with Pool(min(len(jobs), os.cpu_count() or 2)) as pool:
        results = pool.map(sweep_one, jobs)

    tot = {m: {k: sum(r[m][k] for r in results)
               for k in ("right", "wrong", "cannot_tell", "cuts_with_wrong", "silent", "inside",
                         "start_lost")}
           for m in ("honest", "blind")}
    cuts = sum(r["cuts"] for r in results)
    lines = [
        "# Lost trace data: does the analyser say so, or guess?", "",
        "When the kernel's trace buffers fill up, events are lost and the kernel writes a DROPPED "
        "marker when logging resumes. The analyser reads that marker. Any delay that touches a "
        "stretch with lost events is reported as \"cannot tell\" and is not explained.", "",
        "This experiment damages good recordings on purpose. For every recording with a planted "
        "bug it deletes all events in a %.0f ms window, at every %.0f ms step from %.0f ms before "
        "each delay to %.0f ms after it, and writes the marker the kernel would write. That is "
        "%d damaged copies. Each one is analysed twice:" % (a.for_ms, a.step_ms, a.pad_ms, a.pad_ms, cuts), "",
        "- **With the check**: the analyser as it is.",
        "- **Without the check**: the same damaged copy with the DROPPED marker taken out, which is "
        "what a tool that does not look for lost data sees.", "",
        "An answer is **right** if it is exactly an answer the complete recording gives (same kind, "
        "victim, every thread blamed, blocking chain, start time, and length within 0.02 ms). Each delay is judged on its own. Anything else that names "
        "a cause is **wrong**.", "",
        "A delay is **silently missing** if the complete recording has it and the damaged copy "
        "neither explains it, nor flags it, nor gets it wrong: it is simply gone from the report. "
        "**Start lost** counts the one case the check cannot catch: the deleted window contained "
        "the very event that begins the delay (\"H starts waiting\"), so nothing in the copy says "
        "the thread ever waited.", "",
        "| Recording | Damaged copies | With the check: right | wrong | cannot tell | silently missing | "
        "start lost | Without the check: right | wrong | silently missing or start lost | "
        "copies with a wrong answer |",
        "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        h, b = r["honest"], r["blind"]
        lines.append("| %s | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d of %d |" % (
            r["trace"], r["cuts"], h["right"], h["wrong"], h["cannot_tell"], h["silent"], h["start_lost"],
            b["right"], b["wrong"], b["silent"] + b["start_lost"], b["cuts_with_wrong"], r["cuts"]))
    h, b = tot["honest"], tot["blind"]
    lines.append("| **Total** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d of %d** |" % (
        cuts, h["right"], h["wrong"], h["cannot_tell"], h["silent"], h["start_lost"], b["right"], b["wrong"],
        b["silent"] + b["start_lost"], b["cuts_with_wrong"], cuts))
    lines += ["", "With the check, %d damaged copies produced %d wrong answers and %d honest \"cannot "
              "tell\"s. %d delays went missing because the event that begins them was deleted, and "
              "%d went missing for any other reason. Without the check, %d copies gave at least one "
              "wrong answer (%d wrong answers in all) and %d delays went missing with no warning at all."
              % (cuts, h["wrong"], h["cannot_tell"], h["start_lost"], h["silent"], b["cuts_with_wrong"],
                 b["wrong"], b["silent"] + b["start_lost"]),
              "",
              "The check is cautious: %d of those %d \"cannot tell\"s would have come out right "
              "without it. That is the price of never guessing."
              % (b["right"] - h["right"], h["cannot_tell"])]
    lines += ["", "## What a wrong answer looks like (without the check)", ""]
    ex = [e for r in results for e in r["blind"]["examples"]]
    lines += ["- %s: %s" % (r["trace"], e) for r in results for e in r["blind"]["examples"]][:8] or ["- none"]
    if h["wrong"]:
        lines += ["", "## Wrong answers that got through the check", ""]
        lines += ["- %s: %s" % (r["trace"], e) for r in results for e in r["honest"]["examples"]]
    lines += ["", "## Limits", "",
              "- If the event that begins a wait is lost, the thread never appears to wait, so "
              "that delay cannot be listed even as \"cannot tell\" (the \"start lost\" column). The "
              "same goes for a delay that lies completely inside a lost stretch. The report still "
              "starts with a warning that the trace is incomplete, with how many events were lost "
              "and where, and the threads around it show up as \"could not be checked\".",
              "- A late job is the exception: its end marker carries the job's own stopwatch time, "
              "so a late job is still listed as \"cannot tell\" even when its begin marker is lost.",
              "- The damage here is a clean cut on all CPUs. Real loss is per CPU and can be "
              "shorter than one event apart; `traces/lossy/` has two recordings with real loss "
              "(made with too few kernel buffers) for comparison."]
    md = "\n".join(lines) + "\n"
    print(md)
    if a.md:
        open(a.md, "w").write(md)
    return 0 if h["wrong"] == 0 and h["silent"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
