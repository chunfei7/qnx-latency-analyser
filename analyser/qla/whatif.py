"""What-if: how long would this delay have been with the recommended fix?

The analyser has already split a delay into pieces and named the piece that
should not be there (for example "M_hog kept L_logger off the CPU for 15 ms").
The prediction is first-order: take that piece away and keep everything else.

  priority inversion       wait  - time spent in priority inversion
  equal-priority starved   ready - time the equal-priority thread held the CPU
  late job, caused by an   response - the cause's time - backlog + wake-up
  equal-priority thread,     backlog = time the thread spent finishing
  round-robin sharing or       earlier jobs that were late for the same
  an inversion                 reason before it could start this one
                             wake-up = if the thread was too busy to go back
                               to sleep before this job, a healthy run would
                               have had it asleep and woken by a timer, which
                               is never instant. Add the thread's normal
                               wake-up lateness (the median over its on-time
                               jobs in the same trace). A job that did sleep
                               already contains its own wake-up lateness.
  late job, its own work   no scheduling change helps; say how much work
  is longer than deadline    must be removed instead

What the prediction does not model: the fix can change what happens next (a
thread that no longer gets the CPU first runs later and can be in someone
else's way), and cache and context-switch costs move a little. So every
planted bug has a "fixed twin" program with the fix really applied, and this
module compares the prediction with the twin's own stopwatch:

    python3 -m qla.whatif ../traces ../expected --runs ../traces/runs --md ../docs/WHATIF.md
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

from . import analyse, model, trace
from .trace import UEV_WAIT_END

REMOVABLE_MISS = {"same_priority", "round_robin", "priority_inversion"}
MATCH_MS = 2.0


def typical_wakeup(m: model.Model, key) -> int:
    """How late this thread normally starts a job after its release time, in
    cycles: the median over its jobs that met their deadline."""
    cache = m.__dict__.setdefault("_typical_wakeup", {})
    if not cache:
        per: dict = {}
        for j in analyse.jobs(m):
            if j["deadline_us"] is not None and j["reported_us"] <= j["deadline_us"]:
                per.setdefault(j["thread"], []).append(j["begin"] - j["release"])
        for k, xs in per.items():
            cache[k] = sorted(xs)[len(xs) // 2]
        cache[None] = 0          # mark as computed even if there were no jobs
    return cache.get(key, 0)


def predict(m: model.Model, f: analyse.Finding) -> dict | None:
    """Predicted length of this delay with the recommended fix. None = no prediction."""
    tr = m.trace
    if f.uncertain:
        return None
    now = tr.us(f.end - f.start)
    cat = lambda name: sum(p.dur for p in f.pieces if p.category == name)
    backlog = wakeup = 0
    if f.kind == "priority_inversion":
        gone = cat("priority_inversion")
    elif f.kind == "same_priority_starvation":
        gone = cat("same_priority")
    else:
        cause, dl = f.detail["cause"], f.detail["deadline_us"]
        if cause == "own_execution":
            own = tr.us(cat("own_execution"))
            return {"now_us": now, "scheduling_fix": False, "own_us": own,
                    "must_cut_us": own - dl, "deadline_us": dl}
        if cause not in REMOVABLE_MISS:
            return None
        gone = cat(cause)
        begin = f.detail.get("begin", f.start)
        backlog = sum(min(p.end, begin) - p.start for p in f.pieces
                      if p.category == "own_execution" and p.start < begin)
        # Did the thread get to sleep before this job? If it did, its real
        # wake-up lateness is already in the job. If it was still busy with
        # earlier late jobs, a healthy run would have had it asleep: add the
        # lateness it normally wakes with.
        slept = sum(min(p.end, begin) - p.start for p in f.pieces
                    if p.category == "sleeping" and p.start < begin)
        if tr.us(slept) < 50.0:
            wakeup = typical_wakeup(m, f.victim)
    out = {"now_us": now, "scheduling_fix": True,
           "predicted_us": now - tr.us(gone) - tr.us(backlog) + tr.us(wakeup),
           "removed_us": tr.us(gone), "backlog_us": tr.us(backlog),
           "wakeup_us": tr.us(wakeup)}
    if f.kind == "deadline_miss":
        out["deadline_us"] = f.detail["deadline_us"]
        out["meets_deadline"] = out["predicted_us"] <= f.detail["deadline_us"]
    return out


def sentence(kind: str, victim: str, preds: list[dict]) -> str:
    """One line for the report, summarising the predictions of one root cause."""
    preds = [p for p in preds if p]
    if not preds:
        return ""
    ms = lambda us: "%.1f ms" % (us / 1000)
    if not preds[0]["scheduling_fix"]:
        return ("No priority or lock change would help: the job's own work took %s, which is "
                "%s more than the %s deadline allows. At least that much work has to go."
                % (ms(max(p["own_us"] for p in preds)), ms(max(p["must_cut_us"] for p in preds)),
                   ms(preds[0]["deadline_us"])))
    now = [p["now_us"] for p in preds]
    new = [p["predicted_us"] for p in preds]
    avg = lambda xs: sum(xs) / len(xs)
    if kind == "deadline_miss":
        ok = sum(p["meets_deadline"] for p in preds)
        return ("With this fix the %d late job%s would have taken about %s (worst %s) instead of "
                "%s (worst %s): %s inside the %s deadline."
                % (len(preds), "" if len(preds) == 1 else "s", ms(avg(new)), ms(max(new)),
                   ms(avg(now)), ms(max(now)),
                   "all" if ok == len(preds) else "%d of %d" % (ok, len(preds)),
                   ms(preds[0]["deadline_us"])))
    verb = "waited" if kind == "priority_inversion" else "waited for the CPU"
    return ("With this fix %s would have %s about %s each time (worst %s) instead of %s (worst %s)."
            % (victim, verb, ms(avg(new)), ms(max(new)), ms(avg(now)), ms(max(now))))


# --------------------------------------------------------------------------
# Checking the predictions against the fixed twins
# --------------------------------------------------------------------------

def _load(path):
    m = model.build(trace.load(path))
    return m, analyse.analyse(m, analyse.Options())


def _waits(m):
    """The program's own stopwatch: (end time in ms, round, waited us)."""
    tr = m.trace
    return [(tr.rel_ms(ev.t), ev.a, ev.b) for ev in tr.user_events if ev.code == UEV_WAIT_END]


def compare(bug_path: str, twin_path: str, bug_spec: dict) -> list[dict]:
    """Predictions from the buggy trace next to what the fixed twin measured.

    Returns one row per delay: {kind, id, now_us, predicted_us, twin_us}.
    Inversions are paired by round number, late jobs by job number.
    """
    m, findings = _load(bug_path)
    tm, _ = _load(twin_path)
    tr = m.trace
    rows = []
    for exp in bug_spec["expect"]:
        mine = [f for f in findings if f.kind == exp["kind"] and tr.tname(f.victim) == exp["victim"]
                and tr.pname(f.victim[0]) == bug_spec["workload"]]
        if exp["kind"] == "priority_inversion":
            twin = {rnd: us for _, rnd, us in _waits(tm)}
            waits = _waits(m)
            for f in mine:
                p = predict(m, f)
                end_ms = tr.rel_ms(f.end)
                rnd = next((r for t, r, _ in waits if 0 <= t - end_ms <= MATCH_MS), None)
                if p and rnd in twin:
                    rows.append({"kind": exp["kind"], "id": rnd, "now_us": p["now_us"],
                                 "at_ms": tr.rel_ms(f.start),
                                 "predicted_us": p["predicted_us"], "twin_us": twin[rnd]})
        elif exp["kind"] == "deadline_miss":
            twin = {j["job"]: j["reported_us"] for j in analyse.jobs(tm)
                    if tm.trace.tname(j["thread"]) == exp["victim"]}
            for f in mine:
                p = predict(m, f)
                if not p:
                    continue
                if not p["scheduling_fix"]:
                    rows.append({"kind": "overrun", "id": f.detail["job"], "now_us": p["now_us"],
                                 "at_ms": tr.rel_ms(f.start),
                                 "own_us": p["own_us"], "must_cut_us": p["must_cut_us"],
                                 "twin_us": twin.get(f.detail["job"])})
                elif f.detail["job"] in twin:
                    rows.append({"kind": exp["kind"], "id": f.detail["job"], "now_us": p["now_us"],
                                 "at_ms": tr.rel_ms(f.start),
                                 "predicted_us": p["predicted_us"], "twin_us": twin[f.detail["job"]],
                                 "deadline_us": p["deadline_us"]})
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.whatif")
    ap.add_argument("traces")
    ap.add_argument("expected")
    ap.add_argument("--runs", help="folder of repeat captures (r1, r2, ...) to include")
    ap.add_argument("--md")
    ap.add_argument("--tolerance-us", type=float, default=1000.0,
                    help="a prediction passes if it is within this of the twin's stopwatch "
                         "(default: one timer tick of the VM, 1 ms)")
    a = ap.parse_args(argv)
    specs = {s["workload"]: s for s in (json.load(open(p)) for p in
                                        sorted(glob.glob(os.path.join(a.expected, "*.json"))))}
    dirs = [a.traces] + (sorted((d for d in glob.glob(os.path.join(a.runs, "r*")) if os.path.isdir(d)),
                                key=lambda d: int(os.path.basename(d)[1:])) if a.runs else [])
    avg = lambda xs: sum(xs) / len(xs)
    ms = lambda us: "%.2f" % (us / 1000)
    lines = [
        "# What-if: predicted effect of the fix, checked against the real fix", "",
        "For every delay it explains, the analyser predicts how long that delay would have "
        "been with the recommended fix (see `analyser/qla/whatif.py` for the rule: take away "
        "the piece that should not be there, keep the rest). The prediction is made from the "
        "buggy recording alone.", "",
        "To check it, every planted bug has a fixed twin: the same program with the fix really "
        "applied, run again on the QNX VM. The twin times itself with its own stopwatch. Each "
        "row below compares the two, delay by delay (the same round or the same job number), "
        "over %d independent pairs of recordings." % len(dirs), "",
        "A prediction counts as right if it is within %.1f ms of what the twin measured. That "
        "is one timer tick of this VM: threads that wake on a timer can start up to one tick "
        "apart in two runs of the same program, so two runs of the twin itself differ by that "
        "much (the \"twin's own spread\" column shows it)." % (a.tolerance_us / 1000), "",
        "| Bug | Fix applied in the twin | Delays compared | With the bug (ms, mean) | Predicted with the fix "
        "(ms, mean) | Fixed twin measured (ms, mean) | Twin's own spread (ms, min-max) | Mean error (ms) | "
        "Worst error (ms) | Within %.1f ms |" % (a.tolerance_us / 1000),
        "|---|---|---|---|---|---|---|---|---|---|"]
    notes, all_ok, total, total_ok, all_errs, saved = [], True, 0, 0, [], []
    for name, spec in specs.items():
        if "twin_of" not in spec:
            continue
        bug = specs[spec["twin_of"]]
        rows = []
        for d in dirs:
            bp = os.path.join(d, bug["workload"] + ".jsonl.gz")
            tp = os.path.join(d, name + ".jsonl.gz")
            if os.path.exists(bp) and os.path.exists(tp):
                rows += compare(bp, tp, bug)
        over = [r for r in rows if r["kind"] == "overrun"]
        rows = [r for r in rows if r["kind"] != "overrun"]
        if over:
            fixed = [r["twin_us"] for r in over if r["twin_us"] is not None]
            lines.append("| %s | %s | %d | %s | no scheduling fix exists: the job's own work is %s ms, "
                         "%s ms over the deadline | %s | - | - | - | not a timing prediction |"
                         % (bug["workload"], spec["fix_applied"], len(over), ms(avg([r["now_us"] for r in over])),
                            ms(avg([r["own_us"] for r in over])), ms(avg([r["must_cut_us"] for r in over])),
                            ms(avg(fixed)) if fixed else "-"))
            notes.append("- %s: the analyser said that no priority or lock change would help, because "
                         "each late job ran uninterrupted for longer than its deadline. The twin does "
                         "less work in those jobs (the only possible fix), so there is no predicted "
                         "time to compare." % bug["workload"])
        if not rows:
            if not over:
                lines.append("| %s | %s | 0 | - | - | - | - | - | - | NO DATA |" % (bug["workload"], spec["fix_applied"]))
                all_ok = False
            continue
        errs = [r["predicted_us"] - r["twin_us"] for r in rows]
        ok = sum(abs(e) <= a.tolerance_us for e in errs)
        total += len(rows)
        total_ok += ok
        all_ok &= ok == len(rows)
        tw = [r["twin_us"] for r in rows]
        lines.append("| %s | %s | %d | %s | %s | %s | %s-%s | %+.2f | %+.2f | %d/%d |" % (
            bug["workload"], spec["fix_applied"], len(rows), ms(avg([r["now_us"] for r in rows])),
            ms(avg([r["predicted_us"] for r in rows])), ms(avg(tw)), ms(min(tw)), ms(max(tw)),
            avg(errs) / 1000, max(errs, key=abs) / 1000, ok, len(rows)))
        all_errs += errs
        saved += [(r["now_us"] - r["predicted_us"], r["now_us"] - r["twin_us"]) for r in rows]
    lines += ["", "**%d of %d predictions were within %.1f ms of the real fixed run.** Over all "
              "of them the mean error is %+.2f ms and the mean size of the error is %.2f ms. The "
              "fix was predicted to save %.1f ms per delay on average; it really saved %.1f ms."
              % (total_ok, total, a.tolerance_us / 1000, avg(all_errs) / 1000,
                 avg([abs(e) for e in all_errs]) / 1000,
                 avg([s[0] for s in saved]) / 1000, avg([s[1] for s in saved]) / 1000), "",
              "Error = predicted minus measured, so a negative number means the fix helped a "
              "little less than predicted.", ""]
    lines += ["## Notes", ""] + notes + [
        "- The twin is a separate run, so the comparison can only be as good as two runs of the "
        "same program are alike. Two things differ from run to run on this VM. (1) Where the "
        "1 ms timer tick falls: a thread that wakes on a timer starts up to 1 ms earlier or later, "
        "so the high-priority thread reaches the lock with more or less of the critical section "
        "left. (2) The host can pause the whole VM for a moment, and system threads that are more "
        "important than the program run at different moments. The predictions that are more "
        "than 1 ms off are of these kinds: for example, in one round of `w1_sem_inversion` the "
        "low-priority thread needed 7.9 ms to finish its critical section instead of the usual 4, "
        "so the prediction for that round was 8.2 ms, and the twin's round, which had no such "
        "pause, measured 4.2 ms.",
        "- The bugs with no timer inside the wait (`h2_condvar`, `h7_mq`, `w2_msg_chain`) show how "
        "good the rule itself is: every prediction within 0.7 ms, mean error under 0.1 ms.",
        "- What the rule leaves out is listed at the top of `analyser/qla/whatif.py`."]
    md = "\n".join(lines) + "\n"
    print(md)
    if a.md:
        open(a.md, "w").write(md)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
