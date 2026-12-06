"""The thread state machine.

Every thread-class event in a QNX kernel trace says "thread T entered state S
(at priority P) on CPU C". Replaying them in time order gives, for each
thread, an unbroken list of intervals: RUNNING from here to here, then
READY, then SEM, ... That list is the thread's timeline.

Two extra facts are recorded while replaying:

* Which thread was running on each CPU at every moment (the CPU timeline).
  When a thread sits READY, this says who had the CPU instead.

* For every blocked interval (SEM, MUTEX, SEND, REPLY, ...), who ended it.
  The kernel logs "T became READY" inside the kernel call that woke it, on
  the CPU that made the call, so the thread running on that CPU at that
  instant is the waker: the thread that posted the semaphore, unlocked the
  mutex, or replied to the message. Knowing the waker is what lets us follow
  a blocking chain, even for semaphores, which have no owner.

  One exception: a wait with a timeout (sem_timedwait, ...) that runs out is
  ended by procnto's per-CPU clock thread. The victim was not waiting for
  the clock thread to do anything, so such an interval gets no waker.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field

from .trace import RUNNING, READY, STATE_NAMES, Trace

# States where a thread waits for another thread to release something or to
# answer it. JOIN is deliberately not here: pthread_join() waits for a whole
# thread to finish, which is not a shared resource, so following it would
# blame everything that thread ever waited for.
DEPENDENCY_STATES = {
    4: "SEND", 6: "REPLY", 13: "MUTEX", 14: "CONDVAR", 17: "SEM",
    19: "RWLOCK_READ", 20: "RWLOCK_WRITE", 7: "MQ_SEND",
    21: "BARRIER", 26: "MUON_MUTEX", 9: "WAITPAGE",
}
PROCNTO_PID = 1


@dataclass
class Interval:
    start: int
    end: int | None
    state: int
    prio: int | None
    cpu: int
    waker: tuple[int, int] | None = None   # who ended this interval (blocked states)
    policy: int | None = None              # scheduling policy (1 FIFO, 2 round-robin, ...)

    @property
    def state_name(self) -> str:
        return STATE_NAMES.get(self.state, str(self.state))


@dataclass
class Timeline:
    key: tuple[int, int]
    intervals: list[Interval] = field(default_factory=list)
    _starts: list[int] = field(default_factory=list)

    def finish(self, t_end: int) -> None:
        if self.intervals and self.intervals[-1].end is None:
            self.intervals[-1].end = t_end
        self._starts = [iv.start for iv in self.intervals]

    def index_at(self, t: int) -> int:
        """Index of the interval containing time t (or -1 if before the first)."""
        return bisect.bisect_right(self._starts, t) - 1

    def slice(self, a: int, b: int):
        """Yield (interval, clipped_start, clipped_end) covering [a, b)."""
        i = max(self.index_at(a), 0)
        while i < len(self.intervals):
            iv = self.intervals[i]
            if iv.start >= b:
                break
            s, e = max(iv.start, a), min(iv.end, b)
            if e > s:
                yield iv, s, e
            i += 1

    def next_running_cpu(self, t: int) -> int | None:
        i = max(self.index_at(t), 0)
        for iv in self.intervals[i:]:
            if iv.state == RUNNING and iv.start >= t:
                return iv.cpu
        return None


@dataclass
class CpuSpan:
    start: int
    end: int
    key: tuple[int, int]
    prio: int | None
    policy: int | None = None


@dataclass
class Model:
    trace: Trace
    threads: dict[tuple[int, int], Timeline]
    cpus: dict[int, list[CpuSpan]]
    t_end: int

    def cpu_slice(self, cpu: int, a: int, b: int):
        spans = self.cpus.get(cpu, [])
        starts = [s.start for s in spans]
        i = max(bisect.bisect_right(starts, a) - 1, 0)
        while i < len(spans):
            sp = spans[i]
            if sp.start >= b:
                break
            s, e = max(sp.start, a), min(sp.end, b)
            if e > s:
                yield sp, s, e
            i += 1

    def prio_at(self, key, t) -> int | None:
        tl = self.threads.get(key)
        if not tl:
            return None
        i = tl.index_at(t)
        return tl.intervals[i].prio if i >= 0 else None

    def is_idle(self, key) -> bool:
        return key[0] == PROCNTO_PID and self.trace.tname(key).startswith("idle")


def is_clock(trace: Trace, key) -> bool:
    """procnto's per-CPU clock thread, which ends waits that time out."""
    return key[0] == PROCNTO_PID and trace.tname(key).startswith("clock_cpu")


def build(trace: Trace) -> Model:
    threads: dict[tuple[int, int], Timeline] = {}
    cpus: dict[int, list[CpuSpan]] = {}
    on_cpu: dict[int, tuple] = {}  # cpu -> (key, prio, since, policy)
    t_end = trace.thread_events[-1].t if trace.thread_events else trace.t0

    for ev in trace.thread_events:
        key = (ev.pid, ev.tid)
        tl = threads.get(key)
        if tl is None:
            tl = threads[key] = Timeline(key)
        prev = tl.intervals[-1] if tl.intervals else None
        prio = ev.prio if ev.prio is not None else (prev.prio if prev else None)
        policy = ev.policy if ev.policy is not None else (prev.policy if prev else None)

        if prev is not None:
            if prev.state == ev.state and prev.prio == prio and prev.cpu == ev.cpu:
                continue                       # duplicate, nothing changed
            prev.end = ev.t
            if prev.state in DEPENDENCY_STATES and ev.state != prev.state:
                running = on_cpu.get(ev.cpu)
                if running and running[0] != key and not is_clock(trace, running[0]):
                    prev.waker = running[0]
        tl.intervals.append(Interval(ev.t, None, ev.state, prio, ev.cpu, policy=policy))

        if ev.state == RUNNING:
            cur = on_cpu.get(ev.cpu)
            if cur is not None:
                cpus.setdefault(ev.cpu, []).append(CpuSpan(cur[2], ev.t, cur[0], cur[1], cur[3]))
            on_cpu[ev.cpu] = (key, prio, ev.t, policy)
        elif ev.state != READY and prev is not None and prev.state == RUNNING:
            pass  # the CPU's next RUNNING event will close its span

    for cpu, (key, prio, since, policy) in on_cpu.items():
        cpus.setdefault(cpu, []).append(CpuSpan(since, t_end, key, prio, policy))
    for tl in threads.values():
        tl.finish(t_end)
    return Model(trace, threads, cpus, t_end)
