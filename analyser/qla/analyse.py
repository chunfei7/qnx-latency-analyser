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
                                 handoff=(sp.key == last_waker and ss == iv.start)))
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


@dataclass
class Options:
    min_inversion_us: float = 500.0     # report an inversion if it cost at least this
    min_same_prio_us: float = 1000.0    # report equal-priority starvation of at least this
    min_wait_us: float = 200.0          # don't bother explaining shorter waits
    process: str | None = None          # only report victims in processes matching this


def _victim_ok(m: Model, key, opt: Options) -> bool:
    if key[0] == 1:                      # procnto's own threads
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
            if m.trace.us(inv_cyc) < opt.min_inversion_us:
                continue
            # the chain from the victim to the thread that was kept off the CPU
            longest = max(inv, key=lambda p: p.dur)
            chain = [k for k, _ in longest.path] + [longest.thread]
            via = [s for _, s in longest.path]
            holder = longest.thread
            found.append(Finding(
                "priority_inversion", key, iv.start, iv.end, iv.prio,
                detail={
                    "wait_state": iv.state_name,
                    "inversion_cycles": inv_cyc,
                    "culprits": culprits(pieces, "priority_inversion"),
                    "chain": chain, "via": via, "holder": holder,
                    "holder_prio": longest.prio,
                    "totals": totals(pieces),
                },
                pieces=pieces))
    # A thread in the middle of someone else's chain also "waited" (e.g. srvA
    # waited on srvB). Keep only the outermost victim of each chain.
    keep = []
    for f in found:
        absorbed = any(g is not f and f.victim in g.detail["chain"][1:]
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
            if m.trace.us(iv.end - iv.start) < opt.min_same_prio_us:
                continue
            pieces = explain(m, key, iv.start, iv.end)
            classify(m, pieces, iv.prio)
            same = culprits(pieces, "same_priority")
            cyc = sum(same.values())
            if m.trace.us(cyc) >= opt.min_same_prio_us:
                found.append(Finding("same_priority_starvation", key, iv.start, iv.end, iv.prio,
                                     detail={"same_priority_cycles": cyc, "culprits": same,
                                             "totals": totals(pieces)},
                                     pieces=pieces))
    return found


def jobs(m: Model):
    """Pair JOB_BEGIN/JOB_END user events per thread into job windows.

    Each job runs from its planned release time (JOB_BEGIN time minus the
    lateness the workload reported) to JOB_END. The deadline comes from the
    thread's TASK_INFO event.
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
            release = t - int(ev.b * m.trace.cycles_per_sec / 1e6)
            begin[key] = (ev.a, release)
        elif ev.code == UEV_JOB_END and key in begin:
            job, release = begin.pop(key)
            out.append({"thread": key, "job": job, "release": release, "end": t,
                        "deadline_us": deadline.get(key), "reported_us": ev.b})
    return out


def _writer(m: Model, cpu: int, t: int):
    for sp, s, e in m.cpu_slice(cpu, t, t + 1):
        return sp.key
    return None


def find_deadline_misses(m: Model, opt: Options) -> list[Finding]:
    found = []
    for j in jobs(m):
        key, dl = j["thread"], j["deadline_us"]
        if dl is None or not _victim_ok(m, key, opt):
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
                                     "reported_us": j["reported_us"], "cause": cause,
                                     "culprits": culprits(pieces, cause), "totals": tot},
                             pieces=pieces))
    return found


def analyse(m: Model, opt: Options | None = None) -> list[Finding]:
    opt = opt or Options()
    return find_inversions(m, opt) + find_same_prio(m, opt) + find_deadline_misses(m, opt)
