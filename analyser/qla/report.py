"""Group findings into root causes and describe them in plain words."""
from __future__ import annotations

from collections import OrderedDict

from .analyse import Finding
from .model import Model

CATEGORY_WORDS = {
    "own_execution": "its own work",
    "dependency_work": "work it was waiting for",
    "higher_priority": "more important threads",
    "same_priority": "an equally important thread",
    "round_robin": "sharing the CPU round-robin with equally important threads",
    "priority_inversion": "a less important thread (priority inversion)",
    "lower_priority": "a less important thread on another CPU",
    "blocked": "waiting on something else",
    "sleeping": "a late wake-up (still asleep after its release time)",
    "scheduling": "scheduler dispatch",
    "other": "other",
}


ALSO_SHARE = 0.25     # name a second culprit if it cost at least this much of the main one


def _top(culprits: dict) -> tuple | None:
    return max(culprits, key=culprits.get) if culprits else None


def group(findings: list[Finding]) -> list[dict]:
    groups: "OrderedDict[tuple, dict]" = OrderedDict()
    for f in findings:
        top = _top(f.detail.get("culprits", {}))
        if f.kind == "priority_inversion":
            # One root cause = the same victim stuck behind the same holder through
            # the same mechanism. Whoever preempted the holder can vary from round
            # to round (a disk driver once, the hog the next time); the fix is the same.
            k = (f.kind, f.victim, f.detail["holder"], tuple(f.detail["via"]))
        elif f.kind == "deadline_miss":
            k = (f.kind, f.victim, f.detail["cause"], top)
        else:
            k = (f.kind, f.victim, top)
        g = groups.setdefault(k, {"kind": f.kind, "victim": f.victim, "culprit": top,
                                  "findings": []})
        g["findings"].append(f)
    for g in groups.values():
        if g["kind"] == "priority_inversion":
            total: dict = {}
            for f in g["findings"]:
                for c, cyc in f.detail["culprits"].items():
                    total[c] = total.get(c, 0) + cyc
            g["culprit"] = _top(total)
            # On several CPUs (or from round to round) more than one thread can
            # be to blame. Name every one with a real share, not only the biggest.
            g["also"] = sorted((c for c in total if c != g["culprit"]
                                and total[c] >= ALSO_SHARE * total[g["culprit"]]),
                               key=lambda c: -total[c])
    return list(groups.values())


def _mechanism(via: list[str]) -> str:
    if "SEM" in via:
        return "semaphore"
    if "MUTEX" in via or "MUON_MUTEX" in via:
        return "mutex"
    if "SEND" in via or "REPLY" in via:
        return "message passing"
    if "CONDVAR" in via:
        return "condition variable"
    return via[0].lower() if via else "wait"


def describe(m: Model, g: dict) -> dict:
    tr = m.trace
    fs: list[Finding] = g["findings"]
    f0 = fs[0]
    v = tr.tname(g["victim"])
    c = tr.tname(g["culprit"]) if g["culprit"] else None
    cprio = None
    if g["culprit"]:
        cprio = m.prio_at(g["culprit"], max(f0.pieces, key=lambda p: p.dur).start) \
            if f0.pieces else None
        cps = [p.culprit_prio for f in fs for p in f.pieces if p.culprit == g["culprit"]]
        cprio = cps[0] if cps else cprio
    out = {"kind": g["kind"], "victim": tr.label(g["victim"]), "victim_prio": f0.victim_prio,
           "culprit": tr.label(g["culprit"]) if g["culprit"] else None, "culprit_prio": cprio,
           "count": len(fs)}

    if g["kind"] == "priority_inversion":
        via = f0.detail["via"]
        chain = f0.detail["chain"]
        holder = tr.tname(f0.detail["holder"])
        hprio = f0.detail["holder_prio"]
        lost = [tr.us(f.detail["inversion_cycles"]) for f in fs]
        mech = _mechanism(via)
        named = [g["culprit"]] + list(g.get("also", []))
        also_prio = {k: next((p.culprit_prio for f in fs for p in f.pieces if p.culprit == k), None)
                     for k in named[1:]}
        who = " and ".join(["%s (priority %s)" % (c, cprio)]
                           + ["%s (priority %s)" % (tr.tname(k), also_prio[k]) for k in named[1:]])
        out["also"] = [tr.label(k) for k in named[1:]]
        out["also_prio"] = [also_prio[k] for k in named[1:]]
        out.update(
            title="Priority inversion through a %s" % mech,
            lost_us=sum(lost),
            chain=" -> ".join("%s [%s]" % (tr.tname(k), s) for k, s in zip(chain, via))
                  + " -> %s" % holder,
            what=("%s (priority %s) waited on %s (priority %s). While %s was ready to run, "
                  "the CPU went to %s, which %s less important than %s."
                  % (v, f0.victim_prio, holder, hprio, holder, who,
                     "are" if len(named) > 1 else "is", v)),
            why={
                "semaphore": "A semaphore has no owner, so QNX cannot lend %s's priority to "
                             "%s. Priority inheritance only works for mutexes." % (v, holder),
                "mutex": "The mutex owner was not boosted to the waiter's priority "
                         "(the mutex may have priority inheritance turned off).",
                "message passing": "%s handled %s's request at priority %s instead of %s: the "
                                   "server did not inherit (float to) the client's priority. "
                                   "Check its channel for _NTO_CHF_FIXED_PRIORITY or code that "
                                   "sets the server's priority." % (holder, v, hprio, f0.victim_prio),
                "condition variable": "Condition variables have no owner, so the thread that "
                                      "will signal is not boosted.",
            }.get(mech, ""),
            fix={
                "semaphore": "Protect the shared data with a pthread mutex (priority "
                             "inheritance is the QNX default) instead of a semaphore.",
                "mutex": "Use a mutex with PTHREAD_PRIO_INHERIT (the QNX default).",
                "message passing": "Create the server channel without _NTO_CHF_FIXED_PRIORITY "
                                   "so the server thread floats to its client's priority.",
                "condition variable": "Raise the signalling thread's priority, or use a mutex-based handoff.",
            }.get(mech, ""),
            occurrences=[{"at_ms": tr.rel_ms(f.start), "waited_us": tr.us(f.end - f.start),
                          "inversion_us": tr.us(f.detail["inversion_cycles"]),
                          "main_culprit_us": tr.us(sum(f.detail["culprits"].get(k, 0) for k in named)),
                          "other_culprits": {tr.label(k): round(tr.us(cyc), 1)
                                             for k, cyc in f.detail["culprits"].items()
                                             if k not in named}} for f in fs])
    elif g["kind"] == "same_priority_starvation":
        lost = [tr.us(f.detail["same_priority_cycles"]) for f in fs]
        out.update(
            title="Starved by an equal-priority thread",
            lost_us=sum(lost),
            what=("%s (priority %s) was ready to run but %s, at the same priority, kept the "
                  "CPU." % (v, f0.victim_prio, c)),
            why="Under SCHED_FIFO a running thread keeps the CPU until it blocks or yields; "
                "an equal-priority thread cannot preempt it.",
            fix="Run %s at a lower priority than %s, or make it yield (sched_yield) or use "
                "SCHED_RR so it gives up the CPU every timeslice." % (c, v),
            occurrences=[{"at_ms": tr.rel_ms(f.start), "ready_us": tr.us(f.end - f.start),
                          "starved_us": l,
                          "main_culprit_us": tr.us(f.detail["culprits"].get(g["culprit"], 0))}
                         for f, l in zip(fs, lost)])
    else:  # deadline_miss
        cause = f0.detail["cause"]
        late = [f.detail["response_us"] - f.detail["deadline_us"] for f in fs]
        tot = {}
        for f in fs:
            for k, cyc in f.detail["totals"].items():
                tot[k] = tot.get(k, 0) + tr.us(cyc)
        if cause == "own_execution":
            what = ("%s missed its %.1f ms deadline %d times. In those jobs it was never held "
                    "up by anything else: its own work took longer than the deadline."
                    % (v, f0.detail["deadline_us"] / 1000, len(fs)))
            why = "The job's execution time exceeded its deadline (an overrun)."
            fix = "Make the slow path cheaper, split it across periods, or move it to a lower-priority thread."
        else:
            what = ("%s missed its %.1f ms deadline %d times, mostly because of %s%s."
                    % (v, f0.detail["deadline_us"] / 1000, len(fs), CATEGORY_WORDS.get(cause, cause),
                       (": %s (priority %s)" % (c, cprio)) if c else ""))
            why = {"same_priority": "An equal-priority SCHED_FIFO thread held the CPU.",
                   "round_robin": "Equal-priority round-robin threads take turns on the CPU, "
                                  "one timeslice each, so the job did not get enough of it in time.",
                   "higher_priority": "More important threads used the CPU.",
                   "priority_inversion": "A less important thread delayed work the job waited on."
                   }.get(cause, "")
            fix = {"same_priority": "Give %s a lower priority than %s." % (c, v),
                   "round_robin": "Give %s a higher priority than the threads it shares with." % v,
                   "higher_priority": "Check the priority assignment or the CPU budget."
                   }.get(cause, "")
        out.update(title="Missed deadlines (%s)" % CATEGORY_WORDS.get(cause, cause),
                   lost_us=sum(late), cause=cause, what=what, why=why, fix=fix,
                   breakdown_us=tot,
                   occurrences=[{"at_ms": tr.rel_ms(f.start), "job": f.detail["job"],
                                 "response_us": f.detail["response_us"],
                                 "reported_us": f.detail["reported_us"],
                                 "deadline_us": f.detail["deadline_us"]} for f in fs])
    return out


def text(m: Model, causes: list[dict]) -> str:
    tr = m.trace
    lines = ["Trace: %s  (%d events, %.0f ms, %d CPUs)"
             % (tr.path, tr.n_raw, tr.rel_ms(m.t_end), tr.cpu_num)]
    if not causes:
        lines.append("\nNo latency problems found.")
        return "\n".join(lines)
    for i, d in enumerate(causes, 1):
        lines.append("")
        lines.append("[%d] %s - %d time%s, %.2f ms lost"
                     % (i, d["title"].upper(), d["count"], "" if d["count"] == 1 else "s",
                        d["lost_us"] / 1000))
        lines.append("    Victim:  %s (priority %s)" % (d["victim"], d["victim_prio"]))
        if d.get("culprit"):
            lines.append("    Culprit: %s (priority %s)" % (d["culprit"], d["culprit_prio"])
                         + "".join(" and %s (priority %s)" % (a, p)
                                   for a, p in zip(d.get("also", []), d.get("also_prio", []))))
        if d.get("chain"):
            lines.append("    Chain:   %s" % d["chain"])
        lines.append("    What:    %s" % d["what"])
        if d.get("why"):
            lines.append("    Why:     %s" % d["why"])
        if d.get("fix"):
            lines.append("    Fix:     %s" % d["fix"])
        if d.get("breakdown_us"):
            parts = sorted(d["breakdown_us"].items(), key=lambda kv: -kv[1])
            lines.append("    Time:    " + ", ".join("%s %.2f ms" % (CATEGORY_WORDS.get(k, k), v / 1000)
                                                   for k, v in parts if v >= 1))
        for o in d["occurrences"][:8]:
            lines.append("      - " + ", ".join(
                "%s=%.2f" % (k, v) if isinstance(v, float) else "%s=%s" % (k, v)
                for k, v in o.items()))
        if len(d["occurrences"]) > 8:
            lines.append("      ... %d more" % (len(d["occurrences"]) - 8))
    return "\n".join(lines)
