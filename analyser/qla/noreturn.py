"""The point of no return of a late job, and the closest calls of on-time jobs.

A job has a deadline and some work of its own to do. At any instant it has
some spare time left:

    spare = time until the deadline - work it still has to do

While the job is working, its spare time stays the same. While it waits for
anything at all, its spare time runs down. The instant the spare time reaches
zero is the point of no return: from then on the deadline cannot be met, even
if the job got the CPU at once and kept it. The deadline itself passes later,
and the job finishes later still.

Why it matters. One number ("it finished 13 ms late") hides when things went
wrong. Early delays only eat spare time, and the job can still be saved. The
report says what was happening at the point of no return and, if something
else had used up most of the spare time before that, names it too.

"Work it still has to do" is taken from the recording in hindsight: it is the
CPU time the job used from that instant until it finished. Time the thread
spent before the job's own start marker, finishing earlier jobs that were
already late, is not this job's work. It counts as waiting.

The same sum for jobs that were on time gives their margin: how much spare
time was left when they finished. The smallest margin is the closest call.
"""
from __future__ import annotations

from .analyse import Finding, jobs
from .model import Model

CLOSE_SHARE = 0.25      # an on-time job is a close call if less than this share of its deadline was left

# What was going on at the point of no return, by category of that stretch.
REASON_WORDS = {
    "same_priority": "%(who)s, at the same priority, was holding the CPU",
    "round_robin": "%(who)s, at the same priority, was having its turn on the CPU",
    "higher_priority": "%(who)s, which is more important, was using the CPU",
    "lower_priority": "%(who)s was using the CPU",
    "boosted": "%(who)s, raised to the same priority for a while, was using the CPU",
    "priority_inversion": "%(who)s, a less important thread, was holding up work the job was waiting for",
    "dependency_work": "another thread was still doing work the job was waiting for",
    "blocked": "the job was blocked, waiting for another thread",
    "sleeping": "the job had not been woken up yet (its timer fired late)",
    "scheduling": "the job was ready and the CPU had not been handed to it yet",
    "backlog": "the thread was still finishing an earlier job that was already late",
}
# Time that should not have been spent, and how to say whose it was.
AVOIDABLE = {
    "priority_inversion": "a less important thread",
    "same_priority": "a thread of the same priority",
    "round_robin": "a thread of the same priority",
    "lower_priority": "a less important thread",
    "higher_priority": "a more important thread",
    "boosted": "a thread raised to its priority for a while",
}
MIN_BEFORE_US = 500.0       # an earlier delay shorter than this is not worth a sentence


def point_of_no_return(m: Model, f: Finding) -> dict | None:
    """For one late job: when its deadline was lost, and what was happening then."""
    if f.kind != "deadline_miss" or f.unchecked or f.detail.get("end_only") or not f.pieces:
        return None
    tr = m.trace
    dl_us = f.detail["deadline_us"]
    dl = int(dl_us * tr.cycles_per_sec / 1e6)
    begin = f.detail.get("begin", f.start)

    # Cut the job's life into stretches: (start, end, is this job's own work, category, piece)
    segs = []
    for p in f.pieces:
        if p.category != "own_execution":
            segs.append((p.start, p.end, False, p.category, p))
        elif p.end <= begin:
            segs.append((p.start, p.end, False, "backlog", p))
        elif p.start < begin:
            segs.append((p.start, begin, False, "backlog", p))
            segs.append((begin, p.end, True, "own_execution", p))
        else:
            segs.append((p.start, p.end, True, "own_execution", p))
    work = sum(e - s for s, e, own, _, _ in segs if own)
    spare = dl - work
    spare_at_release = spare
    series = [(0.0, tr.us(spare) / 1000)]
    lost_at, reason, piece = (f.start, "own_work", None) if spare <= 0 else (None, None, None)
    for s, e, own, cat, p in segs:
        if not own:
            if lost_at is None and spare - (e - s) <= 0:
                lost_at, reason, piece = s + spare, cat, p
                series.append((tr.us(lost_at - f.start) / 1000, 0.0))
            spare -= e - s
        series.append((tr.us(e - f.start) / 1000, tr.us(spare) / 1000))
    if lost_at is None:                      # cannot happen for a job that really was late
        return None

    who = who_prio = held_us = None
    if piece is not None and piece.culprit is not None and reason not in ("backlog", "scheduling"):
        who, who_prio = piece.culprit, piece.culprit_prio
        # how long that thread had been in the job's way by then
        held_us = tr.us(sum(min(p.end, lost_at) - p.start for p in f.pieces
                            if p.culprit == who and p.start < lost_at))
    # What had used up the spare time before that moment, if it was someone else.
    spent: dict = {}
    for p in f.pieces:
        if p.category in AVOIDABLE and p.culprit is not None and p.culprit != who and p.start < lost_at:
            k = (p.culprit, p.category)
            spent[k] = spent.get(k, [0, p.culprit_prio])
            spent[k][0] += min(p.end, lost_at) - p.start
    before = None
    if spent:
        (bk, bcat), (bcyc, bprio) = max(spent.items(), key=lambda kv: kv[1][0])
        if tr.us(bcyc) >= MIN_BEFORE_US:
            before = {"who": tr.label(bk), "who_name": tr.tname(bk), "who_prio": bprio,
                      "what": AVOIDABLE[bcat], "us": tr.us(bcyc)}
    after = tr.us(lost_at - f.start)
    out = {
        "lost_at": lost_at, "at_ms": tr.rel_ms(lost_at),
        "lost_after_us": after,                               # after the job's release
        "before_deadline_us": dl_us - after,                  # how long before the deadline passed
        "before_end_us": tr.us(f.end - lost_at),              # how long before the job finished
        "work_us": tr.us(work), "spare_at_release_us": tr.us(spare_at_release),
        "from_the_start": reason == "own_work",
        "reason": reason, "who": tr.label(who) if who else None,
        "who_name": tr.tname(who) if who else None, "who_prio": who_prio, "held_us": held_us,
        "before": before,
        "series_ms": [(round(x, 3), round(y, 3)) for x, y in series],
    }
    out["sentence"] = sentence(tr.tname(f.victim), dl_us, out)
    return out


def _ms(us: float) -> str:
    return "%.1f ms" % (us / 1000)


def sentence(victim: str, deadline_us: float, r: dict) -> str:
    if r["from_the_start"]:
        return ("This deadline was lost before the job began: the job needs %s of its own work and "
                "the deadline is %s. No change of priority can save it."
                % (_ms(r["work_us"]), _ms(deadline_us)))
    what = REASON_WORDS.get(r["reason"], "the job was waiting") % {
        "who": "%s (priority %s)" % (r["who_name"], r["who_prio"]) if r["who_name"] else "another thread"}
    held = (" (it had been in the way for %s by then)" % _ms(r["held_us"])) \
        if r["held_us"] and r["held_us"] >= 100 else ""
    b = r.get("before")
    earlier = (" Before that, %s (priority %s), %s, had already taken %s of its spare time."
               % (b["who_name"], b["who_prio"], b["what"], _ms(b["us"]))) if b else ""
    return ("The deadline passed %s after the job's release, but it was already lost at %s: with %s "
            "of work still to do, it could not have finished in time even with the CPU to itself. "
            "At that moment %s%s.%s"
            % (_ms(deadline_us), _ms(r["lost_after_us"]), _ms(r["work_us"]), what, held, earlier))


def job_stats(m: Model) -> list[dict]:
    """For every thread that marks its jobs: how many, how many late, how close the rest came.

    margin_us is the smallest spare time at the finish among the jobs that
    were on time (None if every job was late). tight counts the on-time jobs
    with less than CLOSE_SHARE of the deadline left.
    """
    tr = m.trace
    per: dict = {}
    for j in jobs(m):
        dl = j["deadline_us"]
        if dl is None:
            continue
        resp = tr.us(j["end"] - j["release"])
        d = per.setdefault(j["thread"], {"thread": tr.label(j["thread"]), "name": tr.tname(j["thread"]),
                                         "key": list(j["thread"]), "deadline_us": dl, "jobs": 0,
                                         "late": 0, "tight": 0, "margin_us": None})
        d["jobs"] += 1
        if resp > dl:
            d["late"] += 1
            continue
        if dl - resp <= CLOSE_SHARE * dl:
            d["tight"] += 1
        if d["margin_us"] is None or dl - resp < d["margin_us"]:
            d.update(margin_us=dl - resp, job=j["job"], at_ms=tr.rel_ms(j["release"]),
                     response_us=resp)
    return list(per.values())


def closest_calls(m: Model, limit_share: float = 1.0) -> list[dict]:
    """job_stats for the threads whose closest on-time job had at most this share of its deadline left."""
    return [d for d in job_stats(m)
            if d["margin_us"] is not None and d["margin_us"] <= limit_share * d["deadline_us"]]


def close_call_sentence(c: dict) -> str:
    return ("%s met its %s deadline in %d of %d jobs, but %d of them had less than a quarter of it "
            "to spare. The closest was job %s at %.1f ms: it finished with %s left."
            % (c["thread"], _ms(c["deadline_us"]), c["jobs"] - c["late"], c["jobs"], c["tight"],
               c["job"], c["at_ms"], _ms(c["margin_us"])))
