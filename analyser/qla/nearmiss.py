"""Near misses: a delay bug that is in the program but did not happen (yet).

    python3 -m qla.nearmiss recording.jsonl.gz

The rest of the analyser explains delays that are in the recording. This
module reads a recording in which nothing went wrong and looks for a delay
that is waiting to happen.

The rule. An important thread H waits for another thread L (for a lock it
holds, a message it will send, a reply it will give). While H waits, L is
doing the work H is waiting for. Look at the priority L has during that work:

  * L runs at H's priority: QNX lent it H's priority (a mutex with priority
    inheritance, or a server working for a client). Nothing can get in
    between. Safe.
  * L still runs at its own, lower priority: nothing protects it. Any thread
    with a priority between L's and H's that becomes busy at that moment
    takes the CPU from L, and H waits that much longer. H was on time only
    because no such thread happened to be busy just then. That is a near miss.

What it predicts. A thread with a priority in that band that is busy for B ms
during the wait makes the wait B ms longer. So "would wait" = the wait seen in
this recording + B. The module also looks for threads already in the recording
that fit the band, and takes B from the longest stretch of work each one did.

How the prediction is checked. `qla_provoke` (workloads/qla_provoke.c) is a
small program for QNX that is busy at a chosen priority exactly when H is
waiting for L. Recording that run shows how long H really waited.
`python3 -m qla.provoked` compares the two (docs/NEARMISS.md).

What it cannot know. With a semaphore, a condition variable or a message
queue, the recording does not say whether L "holds a lock" or "will hand over
data". Either way H's timing depends on L, and that is all this module claims.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field

from . import analyse, model, noreturn, report, trace
from .analyse import Options
from .model import DEPENDENCY_STATES, Model
from .trace import READY, RUNNING

MIN_EXPOSED_US = 500.0      # shorter than this is not worth a warning
MIN_BURST_US = 500.0        # a thread must work at least this long at a time to be named
DEFAULT_BURST_US = 5000     # how long qla_provoke is busy, unless told otherwise


@dataclass
class Exposure:
    """One wait of `victim` during which the thread it depends on ran unprotected."""
    victim: tuple
    victim_prio: int
    start: int
    end: int
    low: tuple                     # the thread at the end of the chain
    low_prio: int                  # the priority it worked at
    chain: list                    # victim, ..., low
    via: list                      # the state of each waiting thread in the chain
    exposed: int                   # cycles of low's work at low priority
    struck: bool                   # a priority inversion really happened in this wait
    cpus: set = field(default_factory=set)
    pieces: list = field(default_factory=list)     # the whole wait, cut up by analyse.explain


def exposures(m: Model, opt: Options | None = None) -> list[Exposure]:
    opt = opt or Options()
    tr = m.trace
    found = []
    for key, tl in m.threads.items():
        if not analyse._victim_ok(m, key, opt):
            continue
        for iv in tl.intervals:
            if iv.state not in DEPENDENCY_STATES or iv.end is None or iv.prio is None:
                continue
            if tr.us(iv.end - iv.start) < opt.min_wait_us:
                continue
            pieces = analyse.explain(m, key, iv.start, iv.end)
            if any(p.lossy for p in pieces):
                continue                       # lost data: say nothing either way
            analyse.classify(m, pieces, iv.prio)
            per = defaultdict(int)
            where = {}
            for p in pieces:
                # the thread we depend on is working, at a priority that leaves
                # room for someone between it and us (at least one level)
                if (p.depth >= 1 and p.kind == "running" and p.prio is not None
                        and p.prio <= iv.prio - 2):
                    k = (p.thread, p.prio)
                    per[k] += p.dur
                    where.setdefault(k, (p.path, set()))[1].add(p.cpu)
            if not per:
                continue
            (low, low_prio), cyc = max(per.items(), key=lambda kv: kv[1])
            if tr.us(cyc) < MIN_EXPOSED_US:
                continue
            path, cpus = where[(low, low_prio)]
            inv = sum(p.dur for p in pieces if p.category == "priority_inversion")
            struck = (tr.us(inv) >= opt.min_inversion_us
                      and inv >= opt.min_inversion_share * (iv.end - iv.start))
            found.append(Exposure(key, iv.prio, iv.start, iv.end, low, low_prio,
                                  [k for k, _ in path] + [low], [s for _, s in path],
                                  cyc, struck, cpus, pieces))
    # A thread in the middle of a chain waits too (the server between a client
    # and a lock). Keep only the outermost victim, as for inversions.
    keep = []
    for x in found:
        inner = any(y is not x and x.victim in y.chain[1:] and y.start <= x.start and x.end <= y.end
                    for y in found)
        if not inner:
            keep.append(x)
    return keep


def _busy_periods(m: Model, key):
    """(start, end, cycles of CPU work, priority) for each stretch in which the thread wanted the CPU."""
    out, cur = [], None
    for iv in m.threads[key].intervals:
        if iv.state in (RUNNING, READY) and iv.end is not None:
            if cur is None:
                cur = [iv.start, iv.end, 0, iv.prio]
            cur[1] = iv.end
            if iv.state == RUNNING:
                cur[2] += iv.end - iv.start
        elif cur is not None:
            out.append(tuple(cur))
            cur = None
    if cur is not None:
        out.append(tuple(cur))
    return out


def _cpus_used(m: Model, key) -> set:
    return {iv.cpu for iv in m.threads[key].intervals if iv.state == RUNNING}


WHY = {
    "semaphore": "A semaphore has no owner, so QNX cannot lend %(v)s's priority to %(l)s while it waits.",
    "mutex": "This mutex does not lend the waiter's priority to its owner (priority inheritance is off).",
    "message passing": "%(l)s does not take on the priority of the client it is working for "
                       "(look for _NTO_CHF_FIXED_PRIORITY on its channel).",
    "condition variable": "A condition variable has no owner, so the thread that will signal it is not raised.",
    "message queue": "A message queue has no owner, so the thread that will send is not raised.",
}
FIX = {
    "semaphore": "Protect the shared data with a pthread mutex (priority inheritance is the QNX default).",
    "mutex": "Use a mutex with PTHREAD_PRIO_INHERIT (the QNX default).",
    "message passing": "Create the server channel without _NTO_CHF_FIXED_PRIORITY.",
    "condition variable": "Run %(l)s at %(v)s's priority or above, or do not make %(v)s wait for it.",
    "message queue": "Run %(l)s at %(v)s's priority or above, or do not make %(v)s wait for it.",
}


def near_misses(m: Model, opt: Options | None = None, include_struck: bool = False,
                keep_pieces: bool = False) -> list[dict]:
    """One entry for each (victim, low thread, way of waiting) that was exposed.

    By default only the ones that never turned into a real inversion in this
    recording: those are the near misses. include_struck adds the ones that
    did (the risk table wants both).
    """
    tr = m.trace
    groups = defaultdict(list)
    for x in exposures(m, opt):
        groups[(x.victim, x.low, tuple(x.via))].append(x)
    # threads that mark their jobs: the deadline, and the least spare time an on-time job had
    jobs = {tuple(c["key"]): c for c in noreturn.job_stats(m) if c["margin_us"] is not None}
    out = []
    for (victim, low, via), xs in groups.items():
        n_struck = sum(x.struck for x in xs)
        if n_struck and not include_struck:
            continue
        quiet = [x for x in xs if not x.struck] or xs
        x0 = max(xs, key=lambda x: x.exposed)
        waits = [tr.us(x.end - x.start) for x in quiet]
        lo, hi = max(x.low_prio for x in xs) + 1, x0.victim_prio - 1
        mech = report._mechanism(list(via))
        used = set().union(*(x.cpus for x in xs)) - {None}
        all_cpus = sorted(m.cpus)
        chain_set = set(x0.chain)
        v, l = tr.tname(victim), tr.tname(low)

        # Threads already in the recording that fit the band.
        cands = []
        for k in m.threads:
            base = m.base_prio(k)
            if (k in chain_set or base is None or not lo <= base <= hi or m.is_idle(k)
                    or analyse.is_recorder(m, k)):
                continue
            periods = [bp for bp in _busy_periods(m, k) if bp[3] is not None and lo <= bp[3] <= hi
                       and tr.us(bp[2]) >= MIN_BURST_US]
            if not periods:
                continue
            burst = max(bp[2] for bp in periods)
            # how close did one of its working stretches come to one of the waits?
            gap, after = min((max(bs - x.end, x.start - be, 0), bs >= x.end)
                             for bs, be, _, _ in periods for x in quiet)
            cands.append({"thread": tr.label(k), "name": tr.tname(k), "prio": base, "key": list(k),
                          "burst_us": tr.us(burst), "closest_us": tr.us(gap),
                          "closest_is_after": after,
                          "would_wait_us": sum(waits) / len(waits) + tr.us(burst),
                          "would_wait_worst_us": max(waits) + tr.us(burst)})
        cands.sort(key=lambda c: -c["burst_us"])
        # Does the victim have a deadline? Then a longer wait than its spare time is a late job.
        job = jobs.get(victim)
        deadline = {"deadline_us": job["deadline_us"], "margin_us": job["margin_us"]} if job else None
        for c in cands:
            c["late_by_us"] = max(c["burst_us"] - job["margin_us"], 0.0) if job else 0.0

        # qla_provoke gets a priority in the band that no thread in the recording
        # uses, so that it does not have to share the CPU with an equal.
        taken = {iv.prio for tl in m.threads.values() for iv in tl.intervals}
        mid = (lo + hi) // 2
        prio = next((p for d in range(hi - lo + 1) for p in (mid + d, mid - d)
                     if lo <= p <= hi and p not in taken), mid)
        provoke = {"watch": [[k[1], tr_state] for k, tr_state in
                             zip(x0.chain[:-1], [_state_number(s) for s in via])],
                   "low_tid": low[1], "prio": prio, "burst_us": DEFAULT_BURST_US, "cpus": all_cpus,
                   "predicted_wait_us": sum(waits) / len(waits) + DEFAULT_BURST_US,
                   "predicted_worst_us": max(waits) + DEFAULT_BURST_US,
                   "late_by_us": max(DEFAULT_BURST_US - job["margin_us"], 0.0) if job else 0.0}
        provoke["args"] = " ".join(["-w %d:%d" % (t, s) for t, s in provoke["watch"]]
                                   + ["-l %d" % low[1], "-p %d" % prio, "-b %d" % DEFAULT_BURST_US,
                                      "-c " + ",".join(str(c) for c in all_cpus)])
        out.append({
            "kind": "near_miss" if not n_struck else "exposed_and_struck",
            "victim": tr.label(victim), "victim_name": v, "victim_prio": x0.victim_prio,
            "victim_key": list(victim),
            "low": tr.label(low), "low_name": l, "low_prio": lo - 1, "low_key": list(low),
            "mechanism": mech, "via": list(via),
            "chain": " -> ".join("%s [%s]" % (tr.tname(k), s) for k, s in zip(x0.chain, via)) + " -> " + l,
            "chain_keys": [list(k) for k in x0.chain],
            "band": [lo, hi], "deadline": deadline,
            "count": len(xs), "struck": n_struck,
            "wait_us": sum(waits) / len(waits), "wait_worst_us": max(waits),
            "exposed_us": sum(tr.us(x.exposed) for x in quiet) / len(quiet),
            "cpus_seen": sorted(used),
            "per_second": len(xs) / max(tr.us(m.t_end - tr.t0) / 1e6, 1e-9),
            "candidates": cands[:3],
            "why": WHY.get(mech, "") % {"v": v, "l": l},
            "fix": FIX.get(mech, "") % {"v": v, "l": l},
            "provoke": provoke,
            "occurrences": [{"at_ms": tr.rel_ms(x.start), "waited_us": tr.us(x.end - x.start),
                             "exposed_us": tr.us(x.exposed), "struck": x.struck,
                             "start": x.start, "end": x.end} for x in xs],
        })
        if keep_pieces:                    # for the timeline; not for JSON
            for o, x in zip(out[-1]["occurrences"], xs):
                o["pieces"] = x.pieces
    out.sort(key=lambda d: -(d["victim_prio"] * 1e9 + d["wait_us"]))
    return out


def _state_number(name: str) -> int:
    for num, n in trace.STATE_NAMES.items():
        if n == name:
            return num
    return -1


def _ms(us: float) -> str:
    return "%.1f ms" % (us / 1000)


def story(d: dict) -> str:
    """The near miss in two or three plain sentences."""
    s = ("%s (priority %d) waited %s for %s, which was working at priority %d the whole time. "
         "Nothing went wrong, but nothing protected that moment either: any thread with a priority "
         "from %d to %d that is busy then is added to the wait, millisecond for millisecond."
         % (d["victim_name"], d["victim_prio"], _ms(d["wait_us"]), d["low_name"], d["low_prio"],
            d["band"][0], d["band"][1]))
    if d["candidates"]:
        c = d["candidates"][0]
        s += (" %s (priority %d) is such a thread. It works for up to %s at a time, and here it "
              "happened to do so at another moment. If it does it during the wait, %s waits about "
              "%s instead of %s." % (c["name"], c["prio"], _ms(c["burst_us"]), d["victim_name"],
                                    _ms(c["would_wait_us"]), _ms(d["wait_us"])))
        if c["late_by_us"]:
            s += " " + _deadline_words(d, c["late_by_us"])
    return s


def _deadline_words(d: dict, late_by_us: float) -> str:
    return ("Its jobs had as little as %s to spare, so that job would finish about %s after its %s "
            "deadline." % (_ms(d["deadline"]["margin_us"]), _ms(late_by_us), _ms(d["deadline"]["deadline_us"])))


def text(m: Model, misses: list[dict], program: str | None = None) -> str:
    lines = []
    for i, d in enumerate(misses, 1):
        cpus = d["cpus_seen"]
        lines += ["", "NEAR MISS [%d] - NOT LATE IN THIS RECORDING, BUT NOT PROTECTED" % i,
                  "    Who:      %s (priority %d) waits for %s (priority %d) through %s, %d time%s"
                  % (d["victim"], d["victim_prio"], d["low_name"], d["low_prio"],
                     d["mechanism"] if d["mechanism"] == "message passing" else "a " + d["mechanism"],
                     d["count"], "" if d["count"] == 1 else "s"),
                  "    Chain:    %s" % d["chain"],
                  "    Now:      each wait is about %s (longest %s). While it lasts, %s works at "
                  "priority %d." % (_ms(d["wait_us"]), _ms(d["wait_worst_us"]), d["low_name"], d["low_prio"]),
                  "    Risk:     Any thread with a priority from %d to %d that is busy at that moment "
                  "takes the CPU from %s (it ran on CPU %s here%s). %s then waits that much longer."
                  % (d["band"][0], d["band"][1], d["low_name"], " and ".join(str(c) for c in cpus),
                     "; it takes one busy thread on each" if len(cpus) > 1 else "", d["victim_name"]),
                  "    Why:      %s" % d["why"]]
        for c in d["candidates"]:
            lines.append("    Could be: %s (priority %d) works for up to %s at a time. Here the closest "
                         "it came was %s %s a wait. If it lands in one, %s waits about %s (up to %s)."
                         % (c["thread"], c["prio"], _ms(c["burst_us"]), _ms(c["closest_us"]),
                            "after" if c["closest_is_after"] else "before", d["victim_name"],
                            _ms(c["would_wait_us"]), _ms(c["would_wait_worst_us"]))
                         + (" " + _deadline_words(d, c["late_by_us"]) if c["late_by_us"] else ""))
        if not d["candidates"]:
            lines.append("    Could be: no thread in this recording has such a priority and works long "
                         "enough to matter. The next one that is added will.")
        p = d["provoke"]
        lines += ["    Fix:      %s" % d["fix"],
                  "    Prove it: scripts/provoke.sh %s %s" % (program or "PROGRAM", p["args"]),
                  "              is busy for %s at priority %d during each wait. Predicted: %s waits "
                  "about %s (up to %s)%s." % (_ms(p["burst_us"]), p["prio"], d["victim_name"],
                                              _ms(p["predicted_wait_us"]), _ms(p["predicted_worst_us"]),
                                              ", and misses its %s deadline" % _ms(d["deadline"]["deadline_us"])
                                              if p["late_by_us"] else "")]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.nearmiss",
                                 description="Find delays that are waiting to happen")
    ap.add_argument("trace")
    ap.add_argument("--json", help="write the near misses as JSON to this file")
    ap.add_argument("--args", action="store_true",
                    help="print only the qla_provoke arguments for the first near miss")
    a = ap.parse_args(argv)
    tr = trace.load(a.trace)
    m = model.build(tr)
    misses = near_misses(m)
    if a.args:
        if misses:
            print(misses[0]["provoke"]["args"])
        return 0 if misses else 1
    program = tr.pname(misses[0]["victim_key"][0]) if misses else None
    print("Trace: %s" % a.trace)
    for line in report.loss_summary(m):
        print(line)
    print(text(m, misses, program) if misses else "\nNo near misses found.")
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"trace": a.trace, "near_misses": misses}, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
