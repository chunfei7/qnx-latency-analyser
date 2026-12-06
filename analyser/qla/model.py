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
    19: "RWLOCK_READ", 20: "RWLOCK_WRITE", 7: "MQ_SEND", 8: "MQ_RECEIVE",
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
    lossy: bool = False                    # the kernel dropped events during this interval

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
    lossy: bool = False


@dataclass
class Model:
    trace: Trace
    threads: dict[tuple[int, int], Timeline]
    cpus: dict[int, list[CpuSpan]]
    t_end: int
    gaps: list[tuple[int, int]] = field(default_factory=list)   # merged, sorted (start, end)

    def lost(self, a: int, b: int) -> bool:
        """Did the kernel drop events at any point in [a, b]?"""
        i = bisect.bisect_right([g[0] for g in self.gaps], b) - 1
        return i >= 0 and self.gaps[i][1] >= a

    def cpus_avoided(self, key) -> set:
        """CPUs this thread evidently may not run on.

        The scheduler does not leave a ready thread waiting next to an idle
        CPU it is allowed to use (in our traces a free thread is picked up
        within 0.2 ms). So if a thread once sat READY for more than 0.5 ms in
        one stretch while some CPU had nothing to do, it must be pinned away
        from that CPU. The trace does not record CPU affinity, so this is how
        we find out; a pinned thread that never shows this is taken as free.
        Stretches that touch lost trace data prove nothing and are skipped.
        """
        cache = self.__dict__.setdefault("_avoided", {})
        if key not in cache:
            out = set()
            tl = self.threads.get(key)
            for iv in (tl.intervals if tl else []):
                if iv.state != READY or iv.lossy or self.trace.us(iv.end - iv.start) <= 500.0:
                    continue
                for cpu in self.cpus:
                    if cpu in out:
                        continue
                    run = 0                      # longest unbroken idle stretch on this CPU
                    last_end = None
                    for sp, s, e in self.cpu_slice(cpu, iv.start, iv.end):
                        if self.is_idle(sp.key) and not sp.lossy:
                            run = run + e - s if last_end == s else e - s
                            last_end = e
                            if self.trace.us(run) > 500.0:
                                out.add(cpu)
                                break
                        else:
                            run, last_end = 0, None
            cache[key] = out
        return cache[key]

    def cpu_slice(self, cpu: int, a: int, b: int):
        spans = self.cpus.get(cpu, [])
        cache = self.__dict__.setdefault("_cpu_starts", {})
        starts = cache.get(cpu)
        if starts is None:
            starts = cache[cpu] = [s.start for s in spans]
        i = max(bisect.bisect_right(starts, a) - 1, 0)
        while i < len(spans):
            sp = spans[i]
            if sp.start >= b:
                break
            s, e = max(sp.start, a), min(sp.end, b)
            if e > s:
                yield sp, s, e
            i += 1

    def base_prio(self, key) -> int | None:
        """The thread's own priority: the lowest it is ever seen at.

        A thread seen above this was raised for a while by something else: a
        mutex with priority inheritance or a priority ceiling, or a client
        whose message it is serving (QNX servers run at the client's priority).
        """
        cache = self.__dict__.setdefault("_base_prio", {})
        if key not in cache:
            tl = self.threads.get(key)
            prios = [iv.prio for iv in (tl.intervals if tl else []) if iv.prio is not None]
            cache[key] = min(prios) if prios else None
        return cache[key]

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
    m = Model(trace, threads, cpus, t_end)
    # Lost data. While the kernel was dropping events on ANY cpu, a state change
    # of ANY thread may have gone unrecorded, so every interval that touches a
    # gap is marked: what it says about that stretch cannot be trusted.
    merged: list[list[int]] = []
    for s, e in sorted((g[0], g[1]) for g in trace.gaps):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    m.gaps = [(s, e) for s, e in merged]
    if m.gaps:
        for tl in threads.values():
            for iv in tl.intervals:
                iv.lossy = m.lost(iv.start, iv.end)
        for spans in cpus.values():
            for sp in spans:
                sp.lossy = m.lost(sp.start, sp.end)
    return m
