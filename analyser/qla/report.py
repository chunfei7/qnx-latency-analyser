"""Group findings into root causes and describe them in plain words."""
from __future__ import annotations

from collections import OrderedDict

from . import noreturn, whatif
from .analyse import Finding
from .model import Model

CATEGORY_WORDS = {
    "own_execution": "its own work",
    "dependency_work": "work it was waiting for",
    "higher_priority": "more important threads",
    "same_priority": "an equally important thread",
    "round_robin": "sharing the CPU round-robin with equally important threads",
    "boosted": "a thread raised to its priority for a while (by a lock or a client)",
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
        if f.uncertain:
            # The trace lost data inside this delay: say so instead of guessing.
            g = groups.setdefault(("cannot_tell", f.victim, f.kind, f.unchecked),
                                  {"kind": "cannot_tell", "victim": f.victim, "culprit": None,
                                   "findings": [], "unchecked": f.unchecked})
            g["findings"].append(f)
            continue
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
            # be to blame. Name every one with a real share, not only the biggest:
            # those blamed on the CPU the thread ended up on, and those that
            # held the other CPUs it could have used.
            every = dict(total)
            for f in g["findings"]:
                for c, cyc in f.detail.get("on_other_cpus", {}).items():
                    every[c] = every.get(c, 0) + cyc
            g["also"] = sorted((c for c in every if c != g["culprit"]
                                and every[c] >= ALSO_SHARE * total[g["culprit"]]),
                               key=lambda c: -every[c])
    # explained causes first, then "cannot tell", then "could not be checked"
    return sorted(groups.values(), key=lambda g: (g["kind"] == "cannot_tell", g.get("unchecked", False)))


def _mechanism(via: list[str]) -> str:
    if "SEM" in via:
        return "semaphore"
    if "MUTEX" in via or "MUON_MUTEX" in via:
        return "mutex"
    if "MQ_SEND" in via or "MQ_RECEIVE" in via:
        return "message queue"
    if "SEND" in via or "REPLY" in via:
        return "message passing"
    if "CONDVAR" in via:
        return "condition variable"
    return via[0].lower() if via else "wait"


def _ms(us: float) -> str:
    return "%.1f ms" % (us / 1000)


WAITED_FOR = {
    "semaphore": "for a semaphore held by %s",
    "mutex": "for a mutex held by %s",
    "message passing": "for a reply that depended on %s",
    "condition variable": "for %s to signal a condition variable",
    "message queue": "for %s to put a message on its queue",
}


def story(m: Model, f: Finding) -> str:
    """Why was this one delay as long as it was? One or two plain sentences,
    built from the same pieces the analyser used for its verdict."""
    tr = m.trace
    v = tr.tname(f.victim)
    us = lambda cat: tr.us(sum(p.dur for p in f.pieces if p.category == cat))
    total = tr.us(f.end - f.start)

    def blamed(cat):
        """The thread(s) behind one category of lost time, biggest first."""
        t: dict = {}
        for p in f.pieces:
            if p.category == cat and p.culprit is not None:
                t[p.culprit] = t.get(p.culprit, 0) + p.dur
        top = sorted(t, key=lambda k: -t[k])
        top = [k for k in top if t[k] >= ALSO_SHARE * t[top[0]]]
        prio = {k: next(p.culprit_prio for p in f.pieces if p.culprit == k and p.category == cat)
                for k in top}
        return " and ".join("%s (priority %s)" % (tr.tname(k), prio[k]) for k in top), len(top)

    if f.kind == "priority_inversion":
        holder = tr.tname(f.detail["holder"])
        who, n = blamed("priority_inversion")
        top = max(f.detail["culprits"].values())
        for k, cyc in sorted(f.detail.get("on_other_cpus", {}).items(), key=lambda kv: -kv[1]):
            if cyc >= ALSO_SHARE * top and ("%s (priority" % tr.tname(k)) not in who:
                who += " and %s (priority %s)" % (tr.tname(k), f.detail["on_other_cpus_prio"][k])
                n += 1
        asleep = us("blocked") + us("sleeping")
        rest = (" For another %s, %s was itself waiting for something this trace cannot explain."
                % (_ms(asleep), holder)) if asleep >= 0.1 * total else ""
        return ("%s (priority %s) waited %s %s. The work it was waiting for took only %s. For "
                "%s of the wait, %s, which %s less important than %s, kept %s off the CPU.%s"
                % (v, f.victim_prio, _ms(total),
                   WAITED_FOR.get(_mechanism(f.detail["via"]), "on %s") % holder,
                   _ms(us("dependency_work")), _ms(us("priority_inversion")), who,
                   "is" if n == 1 else "are", v, holder, rest))
    if f.kind == "same_priority_starvation":
        who, _ = blamed("same_priority")
        return ("%s was ready to run for %s, but %s held the CPU for %s of that, %s in one go. "
                "Under FIFO scheduling a thread of equal priority never has to give way."
                % (v, _ms(total), who, _ms(us("same_priority")),
                   _ms(tr.us(f.detail.get("longest_turn_cycles", 0)))))
    cause, dl = f.detail["cause"], f.detail["deadline_us"]
    head = ("Job %s of %s took %s from its release, against a deadline of %s."
            % (f.detail["job"], v, _ms(total), _ms(dl)))
    if cause == "own_execution":
        return head + (" Nothing got in its way: %s of that was its own work, so no change of "
                       "priority would have saved it." % _ms(us("own_execution")))
    begin = f.detail.get("begin", f.start)
    backlog = tr.us(sum(min(p.end, begin) - p.start for p in f.pieces
                        if p.category == "own_execution" and p.start < begin))
    who, _ = blamed(cause)
    words = {"same_priority": "%s, at the same priority, held the CPU for %s",
             "round_robin": "it had to share the CPU in turns with %s, which cost %s",
             "priority_inversion": "%s, a less important thread, held up work it was waiting "
                                   "for, for %s",
             "higher_priority": "%s, which is more important, used the CPU for %s"}.get(cause)
    if words and who:
        because = words % (who, _ms(us(cause)))
    else:
        because = "%s cost %s" % (CATEGORY_WORDS.get(cause, cause), _ms(us(cause)))
    return head + (" Its own work for this job took only %s: %s%s."
                   % (_ms(us("own_execution") - backlog), because,
                      (", and another %s went to finishing earlier jobs that were already late"
                       % _ms(backlog)) if backlog >= 50 else ""))


def describe(m: Model, g: dict) -> dict:
    out = _describe(m, g)
    if g["kind"] != "cannot_tell":
        preds = [whatif.predict(m, f) for f in g["findings"]]
        out["whatif"] = whatif.sentence(g["kind"], m.trace.tname(g["victim"]), preds)
        for o, f, p in zip(out["occurrences"], g["findings"], preds):
            if p and p["scheduling_fix"]:
                o["predicted_us"] = p["predicted_us"]
            o["story"] = story(m, f)
            # a late job: the instant its deadline could no longer be met
            lost = noreturn.point_of_no_return(m, f)
            if lost:
                if lost["from_the_start"]:
                    o["lost_from_start"] = True
                else:
                    o["lost_after_us"] = lost["lost_after_us"]
                o["no_return"] = lost
        # show a typical late job, not the first one (a first round is often slower)
        lost = sorted((o for o in out["occurrences"] if o.get("no_return")),
                      key=lambda o: o["no_return"]["lost_after_us"])
        if lost:
            o = lost[len(lost) // 2]
            out["no_return"] = "Job %s: %s" % (o["job"], o["no_return"]["sentence"])
    return out


def _describe(m: Model, g: dict) -> dict:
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

    if g["kind"] == "cannot_tell":
        about = {"priority_inversion": "waited on another thread",
                 "same_priority_starvation": "was ready but did not get the CPU",
                 "deadline_miss": "missed its deadline"}[f0.kind]
        if g.get("unchecked"):
            what = {"priority_inversion": "%s waited on another thread" % v,
                    "same_priority_starvation": "%s was ready and waiting for a CPU" % v,
                    "deadline_miss": "%s was in the middle of a job" % v}[f0.kind] + (
                " while the kernel was dropping trace events. Nothing wrong shows in what was "
                "recorded, but one lost event can hide a real problem, so this is not cleared.")
        else:
            what = ("%s %s, but the kernel dropped trace events during that time. What the "
                    "other threads did while events were being dropped is not in the trace, so "
                    "any cause named here would be a guess." % (v, about))
        out.update(
            title=("Could not be checked: the trace lost data here" if g.get("unchecked")
                   else "Cannot tell: the trace lost data here"),
            checked=not g.get("unchecked"),
            lost_us=sum(tr.us(f.end - f.start) for f in fs), suspected=f0.kind,
            what=what,
            why="The kernel's trace buffers filled up faster than tracelogger could empty them.",
            fix="Record again with more kernel buffers (tracelogger -k), fewer event classes, "
                "or a tracelogger that is not starved of CPU.",
            occurrences=[{"at_ms": tr.rel_ms(f.start), "lasted_us": tr.us(f.end - f.start),
                          "events_dropped": sum(n for s, e, c, n in tr.gaps
                                                if s <= f.end and e >= f.start)}
                         | ({"job": f.detail["job"]} if f.kind == "deadline_miss" else {})
                         for f in fs])
        return out

    if g["kind"] == "priority_inversion":
        via = f0.detail["via"]
        chain = f0.detail["chain"]
        holder = tr.tname(f0.detail["holder"])
        hprio = f0.detail["holder_prio"]
        lost = [tr.us(f.detail["inversion_cycles"]) for f in fs]
        mech = _mechanism(via)
        named = [g["culprit"]] + list(g.get("also", []))
        also_prio = {k: next((p.culprit_prio for f in fs for p in f.pieces if p.culprit == k),
                             next((f.detail["on_other_cpus_prio"][k] for f in fs
                                   if k in f.detail.get("on_other_cpus_prio", {})), None))
                     for k in named[1:]}
        who = " and ".join(["%s (priority %s)" % (c, cprio)]
                           + ["%s (priority %s)" % (tr.tname(k), also_prio[k]) for k in named[1:]])
        out["also"] = [tr.label(k) for k in named[1:]]
        out["also_prio"] = [also_prio[k] for k in named[1:]]
        out.update(
            title="Priority inversion through %s" % (mech if mech == "message passing" else "a " + mech),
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
                "message queue": "A message queue has no owner, so the thread at the other end "
                                 "of the queue is not boosted while %s waits for it." % v,
            }.get(mech, ""),
            fix={
                "semaphore": "Protect the shared data with a pthread mutex (priority "
                             "inheritance is the QNX default) instead of a semaphore.",
                "mutex": "Use a mutex with PTHREAD_PRIO_INHERIT (the QNX default).",
                "message passing": "Create the server channel without _NTO_CHF_FIXED_PRIORITY "
                                   "so the server thread floats to its client's priority.",
                "condition variable": "Raise the signalling thread's priority, or use a mutex-based handoff.",
                "message queue": "Raise %s's priority above the thread that got in its way, or do not make "
                                 "a high-priority thread wait for data from a low-priority one."
                                 % holder,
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
                   "higher_priority": "Check the priority assignment or the CPU budget.",
                   "priority_inversion": "Remove the priority inversion that holds %s up. It is listed "
                                         "as a root cause of its own, with its fix." % v,
                   }.get(cause, "")
        out.update(title="Missed deadlines (%s)" % ("priority inversion" if cause == "priority_inversion"
                                                    else CATEGORY_WORDS.get(cause, cause)),
                   lost_us=sum(late), cause=cause, what=what, why=why, fix=fix,
                   breakdown_us=tot,
                   occurrences=[{"at_ms": tr.rel_ms(f.start), "job": f.detail["job"],
                                 "response_us": f.detail["response_us"],
                                 "reported_us": f.detail["reported_us"],
                                 "deadline_us": f.detail["deadline_us"]} for f in fs])
    return out


def loss_summary(m: Model) -> list[str]:
    """One or two lines saying whether the trace is complete."""
    tr = m.trace
    if not tr.loss_known:
        return ["NOTE: this trace was converted by an old kevdump, so it is not known "
                "whether the kernel dropped any events."]
    if not tr.gaps:
        return []
    return ["WARNING: the trace is incomplete. The kernel dropped %d events in %d place%s "
            "(%.1f ms in total, first at %.1f ms). Delays that touch lost data are listed "
            "as \"cannot tell\", not explained."
            % (sum(g[3] for g in tr.gaps), len(tr.gaps), "" if len(tr.gaps) == 1 else "s",
               sum(tr.us(e - s) for s, e in m.gaps) / 1000, tr.rel_ms(m.gaps[0][0]))]


# One delay as a line of the text report. The JSON output keeps every number.
OCCURRENCE_WORDS = [
    ("waited_us", "waited %s"), ("ready_us", "ready but not running for %s"),
    ("response_us", "took %s"), ("deadline_us", "deadline %s"),
    ("lost_after_us", "already lost at %s"), ("lasted_us", "lasted %s"),
    ("inversion_us", "%s of it behind less important threads"),
    ("starved_us", "%s of it behind the equal-priority thread"),
    ("predicted_us", "about %s with the fix"),
]


def _occurrence_line(o: dict) -> str:
    parts = ["job %s" % o["job"]] if o.get("job") is not None else []
    parts += [w % _ms(o[k]) for k, w in OCCURRENCE_WORDS if isinstance(o.get(k), (int, float))]
    if o.get("lost_from_start"):
        parts.append("lost before it began")
    if o.get("events_dropped"):
        parts.append("%d events lost in it" % o["events_dropped"])
    return "at %.1f ms: %s" % (o["at_ms"], ", ".join(parts))


def text(m: Model, causes: list[dict]) -> str:
    tr = m.trace
    lines = ["Trace: %s  (%d events, %.0f ms, %d CPUs)"
             % (tr.path, tr.n_raw, tr.rel_ms(m.t_end), tr.cpu_num)]
    lines += loss_summary(m)
    unchecked = [d for d in causes if d.get("checked") is False]
    causes = [d for d in causes if d.get("checked") is not False]
    if not causes:
        lines.append("\nNo latency problems found%s."
                     % (" in the parts of the trace that are complete" if tr.gaps else ""))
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
        if d.get("whatif"):
            lines.append("    What-if: %s" % d["whatif"])
        if d["occurrences"] and d["occurrences"][0].get("story"):
            lines.append("    Example: %s" % d["occurrences"][0]["story"])
        if d.get("no_return"):
            lines.append("    Lost at: %s" % d["no_return"])
        if d.get("breakdown_us"):
            parts = sorted(d["breakdown_us"].items(), key=lambda kv: -kv[1])
            lines.append("    Time:    " + ", ".join("%s %.2f ms" % (CATEGORY_WORDS.get(k, k), v / 1000)
                                                   for k, v in parts if v >= 1))
        for o in d["occurrences"][:8]:
            lines.append("      - " + _occurrence_line(o))
        if len(d["occurrences"]) > 8:
            lines.append("      ... %d more" % (len(d["occurrences"]) - 8))
    if unchecked:
        lines += ["", "COULD NOT BE CHECKED - %d stretches in %d threads touch lost trace data. Nothing "
                      "wrong shows in what was recorded there, but a lost event can hide a real "
                      "problem, so they are not cleared:"
                  % (sum(d["count"] for d in unchecked), len({d["victim"] for d in unchecked}))]
        words = {"priority_inversion": "waiting on another thread",
                 "same_priority_starvation": "ready, waiting for a CPU", "deadline_miss": "in a job"}
        for d in unchecked:
            lines.append("      - %s: %d time%s %s, longest %.1f ms, first at %.1f ms"
                         % (d["victim"], d["count"], "" if d["count"] == 1 else "s", words[d["suspected"]],
                            max(o["lasted_us"] for o in d["occurrences"]) / 1000,
                            d["occurrences"][0]["at_ms"]))
    return "\n".join(lines)
