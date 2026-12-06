"""Root-cause analysis on top of the thread state machine.

The core is `explain(thread, a, b)`: account for every cycle of one thread's
time between a and b. Each piece of time is one of

  running    the thread was on a CPU doing its own work
  preempted  the thread was READY; whoever held its CPU is the culprit
  blocked    the thread waited for another thread (SEM, MUTEX, SEND, REPLY,
             ...). We look up who woke it (the waker) and explain the waker's
             time over the same stretch, one level deeper. That recursion is
             the blocking chain: H waited on L, L was preempted by M.
  waiting    the thread slept or waited on something that is not a thread
             (a timer, an interrupt), or the trace cannot say who woke it

The pieces always add up exactly to b - a, so every microsecond of a delay
is accounted for. Each piece is then classified against the priority of the
thread we started from (the victim):

  own_execution      the victim's own running time
  dependency_work    a thread the victim waited on was running (legitimate)
  higher_priority    preempted by something more important than the victim
  same_priority      kept off the CPU by an equally important SCHED_FIFO
                     thread, which never has to give the CPU up
  round_robin        sharing the CPU in time slices with an equally important
                     round-robin thread (by design, not a fault)
  boosted            kept off the CPU by a thread that is normally less
                     important but was raised to the victim's priority for a
                     while: by a mutex (inheritance or a priority ceiling) or
                     by a client it is serving. That is the lock protocol
                     doing its job, not a thread configured too high
  priority_inversion a thread the victim waited on was preempted by something
                     LESS important than the victim
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .model import DEPENDENCY_STATES, Model
from .trace import (READY, RUNNING, STATE_NAMES, UEV_JOB_BEGIN, UEV_JOB_END,
                    UEV_TASK_INFO)

MAX_DEPTH = 8
# Policies whose threads hand the CPU to an equal-priority thread every
# timeslice: SCHED_RR and SCHED_OTHER (which QNX treats as round-robin).
ROUND_ROBIN = {2, 3}
# Right after thread W wakes thread T, W is still on the CPU finishing its
# kernel call, so T sits READY "behind" W for a moment. In our traces that
# moment is about 1 us (longest seen: 0.33 ms). Up to this limit it is
# counted as dispatch latency; if W keeps the CPU longer, W is simply
# running instead of T and is judged like any other thread.
HANDOFF_MAX_US = 500.0


@dataclass
class Piece:
    start: int
    end: int
    kind: str                      # running | preempted | blocked-leaf | waiting
    thread: tuple[int, int]
    depth: int
    prio: int | None               # prio of `thread` during the piece
    state: str
    path: tuple                    # ((key, state), ...) from the victim down to `thread`
    culprit: tuple[int, int] | None = None
    culprit_prio: int | None = None
    culprit_policy: int | None = None
    cpu: int | None = None
    category: str = ""
    handoff: bool = False          # READY just after being woken; culprit is the waker
    lossy: bool = False            # built from an interval during which events were dropped

    @property
    def dur(self) -> int:
        return self.end - self.start


def explain(m: Model, key, a: int, b: int, depth: int = 0, path: tuple = ()) -> list[Piece]:
    tl = m.threads.get(key)
    out: list[Piece] = []
    if tl is None or b <= a:
        return out
    first = tl.intervals[0].start if tl.intervals else b
    if a < first:                                   # before the thread's first event
        out.append(Piece(a, min(first, b), "waiting", key, depth, None, "UNKNOWN", path))
        a = min(first, b)
    chain = {k for k, _ in path} | {key}
    last_waker = None
    for iv, s, e in tl.slice(a, b):
        n0 = len(out)
        if iv.state == RUNNING:
            out.append(Piece(s, e, "running", key, depth, iv.prio, "RUNNING", path, cpu=iv.cpu))
        elif iv.state == READY:
            cpu = tl.next_running_cpu(e)
            if cpu is None:
                cpu = iv.cpu
            covered = s
            for sp, ss, se in m.cpu_slice(cpu, s, e):
                if ss > covered:
                    out.append(Piece(covered, ss, "waiting", key, depth, iv.prio, "READY", path, cpu=cpu))
                out.append(Piece(ss, se, "preempted", key, depth, iv.prio, "READY", path,
                                 culprit=sp.key, culprit_prio=sp.prio,
                                 culprit_policy=sp.policy, cpu=cpu,
                                 handoff=(sp.key == last_waker and ss == iv.start),
                                 lossy=sp.lossy))
                covered = se
            if covered < e:
                out.append(Piece(covered, e, "waiting", key, depth, iv.prio, "READY", path, cpu=cpu))
        elif (iv.state in DEPENDENCY_STATES and iv.waker is not None
              and iv.waker not in chain and depth < MAX_DEPTH and not m.is_idle(iv.waker)):
            out.extend(explain(m, iv.waker, s, e, depth + 1,
                               path + ((key, iv.state_name),)))
        else:
            out.append(Piece(s, e, "waiting", key, depth, iv.prio, iv.state_name, path))
        if iv.state != READY:
            last_waker = iv.waker
        if iv.lossy:
            for p in out[n0:]:
                p.lossy = True
    return out


def classify(m: Model, pieces: list[Piece], victim_prio: int | None) -> None:
    for p in pieces:
        if p.kind == "running":
            p.category = "own_execution" if p.depth == 0 else "dependency_work"
        elif p.kind == "preempted":
            in_chain = p.culprit in {k for k, _ in p.path} or p.culprit == p.thread
            if m.is_idle(p.culprit) or (p.handoff and m.trace.us(p.dur) <= HANDOFF_MAX_US):
                # The CPU was idle, or the thread that just woke us was still
                # finishing its kernel call: dispatch latency, nobody's fault.
                p.category = "scheduling"
            elif in_chain:
                p.category = "dependency_work"
            elif victim_prio is None or p.culprit_prio is None:
                p.category = "other"
            elif p.culprit_prio > victim_prio:
                p.category = "higher_priority"
            elif p.culprit_prio == victim_prio:
                base = m.base_prio(p.culprit)
                if base is not None and base < p.culprit_prio:
                    p.category = "boosted"
                else:
                    p.category = ("round_robin" if p.culprit_policy in ROUND_ROBIN
                                  else "same_priority")
            elif p.depth >= 1:
                p.category = "priority_inversion"
            else:
                p.category = "lower_priority"       # only possible across CPUs
        else:
            p.category = "blocked" if p.depth else ("sleeping" if p.state in ("NANOSLEEP",) else "blocked")
            if p.depth == 0 and p.state == "READY":
                p.category = "scheduling"


def totals(pieces: list[Piece]) -> dict[str, int]:
    t: dict[str, int] = defaultdict(int)
    for p in pieces:
        t[p.category] += p.dur
    return dict(t)


def culprits(pieces: list[Piece], category: str) -> dict[tuple[int, int], int]:
    c: dict[tuple[int, int], int] = defaultdict(int)
    for p in pieces:
        if p.category == category and p.culprit is not None:
            c[p.culprit] += p.dur
    return dict(c)


@dataclass
class Finding:
    kind: str                      # priority_inversion | same_priority_starvation | deadline_miss
    victim: tuple[int, int]
    start: int
    end: int
    victim_prio: int | None
    detail: dict = field(default_factory=dict)
    pieces: list[Piece] = field(default_factory=list)

    @property
    def uncertain(self) -> bool:
        """The kernel dropped trace events somewhere inside this finding, so
        its cause cannot be worked out. It is reported as "cannot tell"."""
        return (self.unchecked or bool(self.detail.get("end_only"))
                or bool(self.detail.get("lossy_elsewhere"))
                or any(p.lossy for p in self.pieces))

    @property
    def unchecked(self) -> bool:
        """A wait (or job) that touches lost data and shows nothing wrong in
        what WAS recorded. One lost event can hide a whole inversion (a lost
        "L runs again" makes it look as if the hog was the one being waited
        for), so it cannot be cleared either. Listed as "could not be checked"."""
        return bool(self.detail.get("unchecked"))


@dataclass
class Options:
    min_inversion_us: float = 500.0     # report an inversion if it cost at least this
    min_inversion_share: float = 0.05   # ... and at least this share of the whole wait
    # Report equal-priority starvation if one FIFO thread held the CPU at least
    # this long in one go. The default is one round-robin timeslice of QNX
    # (4 clock ticks of 1 ms): anything shorter would be the same under SCHED_RR,
    # so the choice of FIFO did not cause it.
    min_same_prio_us: float = 4000.0
    min_wait_us: float = 200.0          # don't bother explaining shorter waits
    process: str | None = None          # only report victims in processes matching this
    include_recorder: bool = False      # also report delays of the trace recorder itself


# The program that records the trace. Its threads only exist because we are
# measuring, and they wait behind the system under test by design (they run at
# low priority so as not to disturb it). Their delays say nothing about the
# system, so they are not reported as victims unless asked. As a culprit the
# recorder is always shown: if it delays a thread of the system, that is real.
# qla_provoke is ours: the helper that makes a near miss happen on purpose.
RECORDERS = ("tracelogger", "qla_provoke")


def is_recorder(m: Model, key) -> bool:
    return m.trace.pname(key[0]).rsplit("/", 1)[-1] in RECORDERS


def _victim_ok(m: Model, key, opt: Options) -> bool:
    if key[0] == 1:                      # procnto's own threads
        return False
    if not opt.include_recorder and is_recorder(m, key):
        return False
    return opt.process is None or opt.process in m.trace.pname(key[0])


def find_inversions(m: Model, opt: Options) -> list[Finding]:
    found = []
    for key, tl in m.threads.items():
        if not _victim_ok(m, key, opt):
            continue
        for iv in tl.intervals:
            if iv.state not in DEPENDENCY_STATES or iv.end is None:
                continue
            if m.trace.us(iv.end - iv.start) < opt.min_wait_us:
                continue
            pieces = explain(m, key, iv.start, iv.end)
            classify(m, pieces, iv.prio)
            inv = [p for p in pieces if p.category == "priority_inversion"]
            inv_cyc = sum(p.dur for p in inv)
            # A root cause must matter: at least min_inversion_us, and at least a
            # twentieth of the wait. (A 1500 ms wait with 1 ms of inversion in it
            # is not "an inversion": something else is the cause.)
            if (m.trace.us(inv_cyc) < opt.min_inversion_us
                    or inv_cyc < opt.min_inversion_share * (iv.end - iv.start)):
                if any(p.lossy for p in pieces):
                    found.append(Finding(
                        "priority_inversion", key, iv.start, iv.end, iv.prio,
                        detail={"unchecked": True, "wait_state": iv.state_name, "culprits": {},
                                "chain": [key], "via": [], "totals": totals(pieces)},
                        pieces=pieces))
                continue
            # the chain from the victim to the thread that was kept off the CPU
            longest = max(inv, key=lambda p: p.dur)
            chain = [k for k, _ in longest.path] + [longest.thread]
            via = [s for _, s in longest.path]
            holder = longest.thread
            # More than one CPU: the thread that could not run was kept out by
            # whoever was running on EVERY CPU it may use, not only on the one
            # it ended up on. Name the less important threads on the others too.
            others: dict = defaultdict(int)
            others_prio: dict = {}
            others_lossy = False
            in_chain = set(chain) | {key}
            for p in inv:
                if p.cpu is None:
                    continue
                avoided = m.cpus_avoided(p.thread)
                for cpu in m.cpus:
                    if cpu == p.cpu or cpu in avoided:
                        continue
                    for sp, s, e in m.cpu_slice(cpu, p.start, p.end):
                        others_lossy |= sp.lossy
                        if (m.is_idle(sp.key) or sp.key in in_chain or sp.prio is None
                                or iv.prio is None or sp.prio >= iv.prio):
                            continue
                        others[sp.key] += e - s
                        others_prio[sp.key] = sp.prio
            found.append(Finding(
                "priority_inversion", key, iv.start, iv.end, iv.prio,
                detail={
                    "wait_state": iv.state_name,
                    "inversion_cycles": inv_cyc,
                    "culprits": culprits(pieces, "priority_inversion"),
                    "chain": chain, "via": via, "holder": holder,
                    "holder_prio": longest.prio,
                    "on_other_cpus": dict(others), "on_other_cpus_prio": others_prio,
                    "lossy_elsewhere": others_lossy,
                    "totals": totals(pieces),
                },
                pieces=pieces))
    # A thread in the middle of someone else's chain also "waited" (e.g. srvA
    # waited on srvB). Keep only the outermost victim of each chain.
    keep = []
    for f in found:
        absorbed = any(g is not f and not g.unchecked and f.victim in g.detail["chain"][1:]
                       and g.start <= f.start and f.end <= g.end for g in found)
        if not absorbed:
            keep.append(f)
    return keep


def find_same_prio(m: Model, opt: Options) -> list[Finding]:
    found = []
    for key, tl in m.threads.items():
        if not _victim_ok(m, key, opt):
            continue
        for iv in tl.intervals:
            if iv.state != READY or iv.end is None:
                continue
            if m.trace.us(iv.end - iv.start) < min(opt.min_same_prio_us, 1000.0):
                continue
            pieces = explain(m, key, iv.start, iv.end)
            classify(m, pieces, iv.prio)
            same = culprits(pieces, "same_priority")
            cyc = sum(same.values())
            # the longest turn one equal-priority FIFO thread had while we waited
            # (more important threads cutting in do not end its turn)
            longest = turn = 0
            holder = None
            for p in pieces:
                if p.category == "same_priority":
                    turn = turn + p.dur if p.culprit == holder else p.dur
                    holder = p.culprit
                    longest = max(longest, turn)
                elif p.category not in ("higher_priority", "scheduling"):
                    holder, turn = None, 0
            starved = m.trace.us(longest) >= opt.min_same_prio_us
            if starved or (m.trace.us(iv.end - iv.start) >= opt.min_same_prio_us
                           and any(p.lossy for p in pieces)):
                found.append(Finding("same_priority_starvation", key, iv.start, iv.end, iv.prio,
                                     detail={"same_priority_cycles": cyc, "culprits": same,
                                             "longest_turn_cycles": longest,
                                             "totals": totals(pieces),
                                             "unchecked": not starved},
                                     pieces=pieces))
    return found


def jobs(m: Model, incomplete: bool = False):
    """Pair JOB_BEGIN/JOB_END user events per thread into job windows.

    Each job runs from its planned release time (JOB_BEGIN time minus the
    lateness the workload reported) to JOB_END. The deadline comes from the
    thread's TASK_INFO event.

    With incomplete=True, also return jobs whose end marker never came (the
    next marker of that thread was something else), flagged "incomplete".
    """
    out = []
    deadline: dict = {}
    begin: dict = {}
    running_on: dict[int, tuple] = {}
    # user events carry no thread id; the thread running on that CPU wrote it
    cpu_events = sorted(((ev.t, 0, ev) for ev in m.trace.user_events), key=lambda x: x[0])
    for t, _, ev in cpu_events:
        key = _writer(m, ev.cpu, t)
        if key is None:
            continue
        if ev.code == UEV_TASK_INFO:
            deadline[key] = ev.b
        elif ev.code == UEV_JOB_BEGIN:
            if key in begin and incomplete:
                out.append(_open_job(key, begin[key], t, deadline.get(key)))
            release = t - int(ev.b * m.trace.cycles_per_sec / 1e6)
            begin[key] = (ev.a, release, t)
        elif ev.code == UEV_JOB_END and (key not in begin or begin[key][0] != ev.a):
            # An end marker whose begin marker is not in the trace. The end
            # marker carries the job's response time, so the job's window is
            # still known: it ran from (now - response) to now.
            if key in begin and incomplete:
                out.append(_open_job(key, begin.pop(key), t, deadline.get(key)))
            begin.pop(key, None)
            if incomplete:
                release = t - int(ev.b * m.trace.cycles_per_sec / 1e6)
                out.append({"thread": key, "job": ev.a, "release": release, "begin": release, "end": t,
                            "deadline_us": deadline.get(key), "reported_us": ev.b,
                            "incomplete": True, "end_only": True})
        elif ev.code == UEV_JOB_END:
            job, release, started = begin.pop(key)
            out.append({"thread": key, "job": job, "release": release, "begin": started, "end": t,
                        "deadline_us": deadline.get(key), "reported_us": ev.b})
    if incomplete:
        # A job that began and has no later marker at all: either the capture
        # stopped in the middle of it, or its end marker was lost.
        for key, begun in begin.items():
            out.append(_open_job(key, begun, m.t_end, deadline.get(key)))
    return out


def _open_job(key, begun, t, deadline_us):
    job, release, started = begun
    return {"thread": key, "job": job, "release": release, "begin": started, "end": t,
            "deadline_us": deadline_us, "reported_us": None, "incomplete": True}


def _writer(m: Model, cpu: int, t: int):
    for sp, s, e in m.cpu_slice(cpu, t, t + 1):
        return sp.key
    return None


def find_deadline_misses(m: Model, opt: Options) -> list[Finding]:
    found = []
    for j in jobs(m, incomplete=True):
        key, dl = j["thread"], j["deadline_us"]
        if dl is None or not _victim_ok(m, key, opt):
            continue
        if j.get("end_only"):
            # Only the end marker survived. Its own stopwatch says how long the
            # job took; if that is over the deadline and events were lost in
            # the job, it is a real miss whose cause cannot be told.
            if j["reported_us"] > dl and m.lost(j["release"], j["end"]):
                pieces = explain(m, key, j["release"], j["end"])
                classify(m, pieces, m.prio_at(key, j["end"]))
                found.append(Finding("deadline_miss", key, j["release"], j["end"],
                                     m.prio_at(key, j["end"]),
                                     detail={"job": j["job"], "deadline_us": dl,
                                             "response_us": float(j["reported_us"]),
                                             "reported_us": j["reported_us"], "cause": None,
                                             "begin": j["begin"], "culprits": {},
                                             "totals": totals(pieces), "unchecked": False,
                                             "end_only": True},
                                     pieces=pieces))
            continue
        if j.get("incomplete"):
            # The job's end marker is missing. If events were lost around it,
            # we cannot say whether it met its deadline.
            if m.lost(j["release"], j["end"]):
                found.append(Finding("deadline_miss", key, j["release"], j["end"],
                                     m.prio_at(key, j["begin"]),
                                     detail={"unchecked": True, "job": j["job"], "deadline_us": dl,
                                             "culprits": {}, "totals": {}}))
            continue
        resp_us = m.trace.us(j["end"] - j["release"])
        if resp_us <= dl:
            continue
        prio = m.prio_at(key, j["release"])
        # the thread's own base priority: use its priority while running the job
        run_prios = [iv.prio for iv, s, e in m.threads[key].slice(j["release"], j["end"])
                     if iv.state == RUNNING and iv.prio is not None]
        if run_prios:
            prio = min(run_prios)
        pieces = explain(m, key, j["release"], j["end"])
        classify(m, pieces, prio)
        tot = totals(pieces)
        own_us = m.trace.us(tot.get("own_execution", 0))
        if own_us > dl:
            cause = "own_execution"
        else:
            cause = max((c for c in tot if c != "own_execution"), key=lambda c: tot[c],
                        default="own_execution")
        found.append(Finding("deadline_miss", key, j["release"], j["end"], prio,
                             detail={"job": j["job"], "deadline_us": dl, "response_us": resp_us,
                                     "begin": j["begin"],
                                     "reported_us": j["reported_us"], "cause": cause,
                                     "culprits": culprits(pieces, cause), "totals": tot},
                             pieces=pieces))
    return found


def analyse(m: Model, opt: Options | None = None) -> list[Finding]:
    opt = opt or Options()
    return find_inversions(m, opt) + find_same_prio(m, opt) + find_deadline_misses(m, opt)
