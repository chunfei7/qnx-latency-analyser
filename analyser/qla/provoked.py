"""Check the near-miss predictions against what really happens on QNX.

    python3 -m qla.provoked ../traces --md ../docs/NEARMISS.md

The near-miss detector (nearmiss.py) reads a recording in which nothing was
late and predicts: "if a thread with such a priority is busy for B ms while H
waits, H waits B ms longer". This module checks that claim two ways.

  A. A thread that was not there. scripts/provoke-all.sh runs each program
     again together with qla_provoke, which is busy for 5 ms at a priority
     inside the band each time H waits. Predicted wait = the wait in the quiet
     recording + 5 ms. Measured = what the analyser finds in the new recording.
  B. The program's own thread. Each "lucky" program is a buggy program whose
     trouble-making thread happens to run at another moment. The detector
     names that thread and predicts the wait if it lands in the window. The
     original buggy program is exactly that case, and it was recorded 11 times
     for the other checks. Measured = the waits in those recordings.

It also counts false alarms: recordings of healthy programs in which the
detector reports a near miss although the program is protected.

A prediction counts as right within 1 ms, one timer tick of the VM, for the
same reason as in whatif.py: the two numbers come from two different runs.
"""
from __future__ import annotations

import argparse
import glob
import os
import sys

from . import analyse, model, nearmiss, noreturn, report, trace

TOLERANCE_US = 1000.0
# Healthy programs (from expected/): no near miss may be reported for these...
PROTECTED = ["w1_sem_inversion_fixed", "w2_msg_chain_fixed", "w3_same_prio_hog_fixed",
             "w4_deadline_miss_fixed", "w5_control", "h1_timeout", "h3_mutex_none_fixed",
             "h4_smp_fixed", "h5_rr", "h6_mixed_fixed", "demo/demo_drone_fixed"]
# ... and these two "fixed" programs are still exposed (see the notes).
STILL_EXPOSED = ["h2_condvar_fixed", "h7_mq_fixed"]


def _load(path):
    return model.build(trace.load(path))


def _waits(path: str, victim_name: str, culprit_process: str | None = None) -> list[float]:
    """How long the victim waited each time an inversion really happened in this recording."""
    m = _load(path)
    out = []
    for g in report.group(analyse.analyse(m, analyse.Options())):
        d = report.describe(m, g)
        if d["kind"] != "priority_inversion" or d["victim"].split("/")[-1] != victim_name:
            continue
        if culprit_process and not d["culprit"].startswith(culprit_process + "/"):
            continue
        out += [o["waited_us"] for o in d["occurrences"]]
    return out


def _runs(root: str, sub: str, name: str) -> list[str]:
    first = os.path.join(root, sub, name + ".jsonl.gz")
    more = sorted(glob.glob(os.path.join(root, sub, "r*", name + ".jsonl.gz")),
                  key=lambda p: int(os.path.basename(os.path.dirname(p))[1:]))
    return ([first] if os.path.exists(first) else []) + more


def _row(pred: float, measured: list[float]) -> dict:
    errs = [pred - x for x in measured]
    return {"n": len(measured), "pred": pred,
            "mean": sum(measured) / len(measured) if measured else 0.0,
            "lo": min(measured, default=0.0), "hi": max(measured, default=0.0),
            "mean_err": sum(errs) / len(errs) if errs else 0.0,
            "worst_err": max(errs, key=abs, default=0.0),
            "ok": sum(abs(e) <= TOLERANCE_US for e in errs)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.provoked")
    ap.add_argument("traces", help="the traces/ folder")
    ap.add_argument("--md")
    a = ap.parse_args(argv)
    root = a.traces
    ms = lambda us: "%.2f" % (us / 1000)

    quiet = sorted(glob.glob(os.path.join(root, "lucky", "*.jsonl.gz"))) \
        + [os.path.join(root, n + ".jsonl.gz") for n in STILL_EXPOSED]
    found, part_a, part_b = [], [], []
    for q in quiet:
        name = os.path.basename(q)[:-len(".jsonl.gz")]
        m = _load(q)
        clean = not [f for f in analyse.analyse(m, analyse.Options()) if not f.unchecked]
        misses = nearmiss.near_misses(m)
        if not misses:
            found.append((name, clean, None))
            continue
        d = misses[0]
        found.append((name, clean, d))
        # A. a thread that was not there
        p = d["provoke"]
        runs = _runs(root, "provoked", name)
        measured = [w for r in runs for w in _waits(r, d["victim_name"], "qla_provoke")]
        if measured:
            part_a.append((name, d, len(runs), _row(d["wait_us"] + p["burst_us"], measured)))
        # B. the program's own thread
        if name.endswith("_lucky") and d["candidates"]:
            c = d["candidates"][0]
            base = name[:-len("_lucky")]
            runs = [os.path.join(root, "demo", base + ".jsonl.gz")] if base.startswith("demo") \
                else _runs(root, "", base) + _runs(root, "runs", base)
            runs = [r for r in runs if os.path.exists(r)]
            measured = [w for r in runs for w in _waits(r, d["victim_name"])]
            if measured:
                part_b.append((name, base, d, c, len(runs), _row(c["would_wait_us"], measured)))
        print("%-26s clean=%s near miss: %s waits for %s, band %d-%d" % (
            name, clean, d["victim_name"], d["low_name"], d["band"][0], d["band"][1]))

    # False alarms: healthy, protected programs.
    alarms, n_protected = [], 0
    for name in PROTECTED:
        sub, base = os.path.split(name)
        for r in _runs(root, sub, base) + (_runs(root, "runs", base) if not sub else []):
            n_protected += 1
            if nearmiss.near_misses(_load(r)):
                alarms.append(r)
    n_exposed = n_exposed_found = 0
    for name in STILL_EXPOSED:
        for r in _runs(root, "", name) + _runs(root, "runs", name):
            n_exposed += 1
            n_exposed_found += bool(nearmiss.near_misses(_load(r)))

    dl_ok = True
    tot_a = (sum(r["ok"] for *_, r in part_a), sum(r["n"] for *_, r in part_a))
    tot_b = (sum(r["ok"] for *_, r in part_b), sum(r["n"] for *_, r in part_b))
    lines = [
        "# Near misses: a bug found before it happened, then made to happen",
        "",
        "Generated by `python3 -m qla.provoked traces --md docs/NEARMISS.md` "
        "(after `scripts/provoke-all.sh` and `scripts/provoke-all.sh 5`).",
        "",
        "Every other check here is about a delay that is in the recording. This one is about a "
        "delay that is not. The near-miss detector (`analyser/qla/nearmiss.py`) reads a recording "
        "in which nothing was late and looks for a moment that nothing protected: an important "
        "thread is waiting for a less important one, and nothing lends that thread the waiter's "
        "priority. Any thread with a priority in between that is busy at that moment makes the "
        "important thread wait longer. The detector says who is exposed, which priorities can "
        "hurt, and how long the wait becomes.",
        "",
        "A warning like that is only worth something if it comes true. So we made it happen.",
        "",
        "## 1. What the detector found in quiet recordings",
        "",
        "The `_lucky` programs are our buggy programs with one change: the thread that triggers "
        "the bug does its work 40 ms later in each round, when nobody is waiting. The bug is still "
        "in the code. The last two rows are two of our own *fixed* programs (see the notes).",
        "",
        "| Recording | Ordinary analysis | Near miss found | Priorities that can hurt | Wait now (ms) |",
        "|---|---|---|---|---|",
    ]
    for name, clean, d in found:
        if d is None:
            lines.append("| `%s` | %s | none | - | - |" % (name, "nothing to report" if clean else "FINDINGS"))
            continue
        lines.append("| `%s` | %s | %s (priority %d) waits for %s (priority %d) through %s | %d to %d | %s |" % (
            name, "nothing to report" if clean else "FINDINGS", d["victim_name"], d["victim_prio"],
            d["low_name"], d["low_prio"],
            d["mechanism"] if d["mechanism"] == "message passing" else "a " + d["mechanism"],
            d["band"][0], d["band"][1], ms(d["wait_us"])))
    lines += [
        "",
        "## 2. Made to happen by a thread that was not there",
        "",
        "`qla_provoke` (`workloads/qla_provoke.c`) starts the program and is busy for 5 ms, at a "
        "priority inside the band, each time the important thread is waiting. The detector chose "
        "its arguments. Predicted wait = wait in the quiet recording + 5 ms. Measured = what the "
        "analyser reports for the provoked run. Each program was provoked in %d separate runs."
        % max((n for _, _, n, _ in part_a), default=0),
        "",
        "| Program | Busy at priority | Waits compared | Predicted (ms) | Measured (ms, mean) | Measured (min-max) | Mean error (ms) | Worst error (ms) | Within 1.0 ms |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, d, n_runs, r in part_a:
        lines.append("| `%s` | %d | %d | %s | %s | %s-%s | %+.2f | %+.2f | %d/%d |" % (
            name, d["provoke"]["prio"], r["n"], ms(r["pred"]), ms(r["mean"]), ms(r["lo"]), ms(r["hi"]),
            r["mean_err"] / 1000, r["worst_err"] / 1000, r["ok"], r["n"]))
    lines += [
        "",
        "**%d of %d predictions were within 1.0 ms of what really happened.**" % tot_a,
        "",
    ]
    # Where the waiting thread marks its jobs, the detector also knows the deadline.
    for name, d, n_runs, r in part_a:
        if not (d.get("deadline") and d["provoke"]["late_by_us"]):
            continue
        late = total = 0
        for run in _runs(root, "provoked", name):
            for c in noreturn.job_stats(_load(run)):
                if c["name"] == d["victim_name"]:
                    late, total = late + c["late"], total + c["jobs"]
        dl_ok &= late == total
        lines += [
            "**A missed deadline, predicted and then seen.** `%s` in `%s` marks its jobs: each must "
            "finish within %s ms. In the quiet recording every job was on time, and the closest one had "
            "%s ms to spare. Being held up for 5 ms is more than that, so the detector predicted that "
            "the deadline would be missed. In the provoked runs **%d of %d jobs missed it**."
            % (d["victim_name"], name, ms(d["deadline"]["deadline_us"]), ms(d["deadline"]["margin_us"]),
               late, total),
            "",
        ]
    lines += [
        "## 3. Made to happen by the program's own thread",
        "",
        "In each quiet recording the detector also names a thread that is already there and could "
        "land in the window, and takes the length of its longest stretch of work. Predicted wait "
        "= wait in the quiet recording + that stretch. The original buggy program is exactly this "
        "case, so its recordings, made earlier for the other checks, are the measurement.",
        "",
        "| Quiet recording | Thread named | Its longest stretch of work (ms) | Recordings of the real bug | Waits compared | Predicted (ms) | Measured (ms, mean) | Measured (min-max) | Mean error (ms) | Worst error (ms) | Within 1.0 ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, base, d, c, n_runs, r in part_b:
        lines.append("| `%s` | %s (priority %d) | %s | %d of `%s` | %d | %s | %s | %s-%s | %+.2f | %+.2f | %d/%d |" % (
            name, c["name"], c["prio"], ms(c["burst_us"]), n_runs, base, r["n"], ms(r["pred"]),
            ms(r["mean"]), ms(r["lo"]), ms(r["hi"]), r["mean_err"] / 1000, r["worst_err"] / 1000,
            r["ok"], r["n"]))
    lines += [
        "",
        "**%d of %d predictions were within 1.0 ms.**" % tot_b,
        "",
        "Error = predicted minus measured.",
        "",
        "## 4. False alarms",
        "",
        "A detector that warns about everything is useless. In the %d recordings of our healthy, "
        "protected programs (the fixed twins that use a mutex with priority inheritance or a "
        "server that takes on its client's priority, and the healthy programs) it reported "
        "**%d near misses**." % (n_protected, len(alarms)),
        "",
        "## Notes",
        "",
        "- **It also flagged two programs we had listed as fixed.** `h2_condvar_fixed` and "
        "`h7_mq_fixed` run the low thread at priority 25, above the one busy thread in the program "
        "(priority 20). The important thread is at 30. The detector reported, in all %d of %d "
        "recordings, that priorities 26 to 29 can still get in between. Section 2 shows that made "
        "to happen. Raising a priority narrowed the gap, and a lock that lends priority would "
        "close it." % (n_exposed_found, n_exposed),
        "- The prediction and the measurement come from two different runs. On this VM a thread "
        "that wakes on a timer can start up to one tick (1 ms) earlier or later from run to run, "
        "which moves the wait by the same amount. That is why 1 ms is the tolerance.",
        "- `qla_provoke` looks at the thread states once per clock tick, so it starts being busy up "
        "to 1 ms into the wait. The low thread still has work left then, so the whole 5 ms lands "
        "inside the wait.",
        "- With a semaphore, a condition variable or a message queue, the recording does not say "
        "whether the low thread \"holds a lock\" or \"will hand over data\". The detector only "
        "claims that the important thread's timing depends on it, which is true in both cases.",
        "- A near miss is not reported when the same weak spot already turned into a real "
        "inversion in the recording. Then it is a root cause, and the ordinary report has it.",
    ]
    if a.md:
        with open(a.md, "w") as f:
            f.write("\n".join(lines) + "\n")
    print("A: %d of %d within 1 ms   B: %d of %d within 1 ms   false alarms: %d in %d" % (
        tot_a + tot_b + (len(alarms), n_protected)))
    for r in alarms:
        print("  false alarm:", r)
    quiet_ok = all(clean and d is not None for _, clean, d in found)
    return 0 if quiet_ok and dl_ok and not alarms and tot_a[1] and tot_b[1] else 1


if __name__ == "__main__":
    sys.exit(main())
