"""Load a kevdump JSON Lines trace and decode the raw events.

kevdump (running on QNX, using libtraceparser) writes one line per kernel
event: {"t", "cpu", "c" (class), "e" (event), "d" (list of 32-bit words)}.
This module turns those words into named, typed records. All the knowledge
of the event layouts lives here; it comes from the "Current Trace Events
and Data" appendix of the QNX System Analysis Toolkit guide.
"""
from __future__ import annotations

import gzip
import json
import struct
from dataclasses import dataclass, field

# Public class numbers (<sys/trace.h>, enum after _NTO_TRACE_EMPTY)
C_CONTROL, C_KERCALLENTER, C_KERCALLEXIT = 1, 3, 4
C_PROCESS, C_THREAD, C_USER, C_COMM = 9, 10, 12, 14

# Control-class events (bit flags). When the kernel's trace buffers are full
# it cannot record events; once it can again it writes DROPPED with the
# number of events it had to throw away on that CPU.
CTL_TIME, CTL_BUFFER, CTL_BUFFEREND, CTL_DROPPED = 1, 2, 4, 8

# Process-class events (bit flags)
PROCCREATE_NAME, PROCDESTROY, PROCTHREAD_NAME = 1 << 2, 1 << 1, 1 << 4

# Thread states (<sys/states.h>); a thread-class event means "entered this state"
# QNX 8.0 numbering, from <sys/states.h>
STATE_NAMES = {
    0: "DEAD", 1: "RUNNING", 2: "READY", 3: "STOPPED", 4: "SEND", 5: "RECEIVE",
    6: "REPLY", 7: "MQ_SEND", 8: "MQ_RECEIVE", 9: "WAITPAGE", 10: "SIGSUSPEND",
    11: "SIGWAITINFO", 12: "NANOSLEEP", 13: "MUTEX", 14: "CONDVAR", 15: "JOIN",
    16: "INTR", 17: "SEM", 18: "WAITCTX", 19: "RWLOCK_READ", 20: "RWLOCK_WRITE",
    21: "BARRIER", 22: "PIPE", 24: "CREATE", 25: "DESTROY", 26: "MUON_MUTEX",
    27: "TRACEBUFFER", 28: "INTR_ATTACH_EV", 29: "TIMER_DELEGATE", 30: "SEND_NOTIFY",
}
RUNNING, READY = 1, 2

# User-event codes written by the workloads (workloads/common.h)
UEV_SCENARIO_BEGIN, UEV_SCENARIO_END, UEV_TASK_INFO = 1, 2, 5
UEV_JOB_BEGIN, UEV_JOB_END = 10, 11
UEV_WAIT_BEGIN, UEV_WAIT_END, UEV_INJECT = 20, 21, 30


def _cstr(words: list[int]) -> str:
    raw = struct.pack("<%dI" % len(words), *words)
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


@dataclass
class ThreadEvent:
    t: int          # clock cycles
    cpu: int
    pid: int
    tid: int
    state: int
    prio: int | None
    policy: int | None


@dataclass
class UserEvent:
    t: int
    cpu: int
    code: int
    a: int
    b: int


@dataclass
class Trace:
    path: str
    cycles_per_sec: float
    cpu_num: int
    t0: int
    thread_events: list[ThreadEvent] = field(default_factory=list)
    user_events: list[UserEvent] = field(default_factory=list)
    comm_events: list[dict] = field(default_factory=list)
    kercall_events: list[dict] = field(default_factory=list)
    process_names: dict[int, str] = field(default_factory=dict)
    thread_names: dict[tuple[int, int], str] = field(default_factory=dict)
    header: dict = field(default_factory=dict)
    n_raw: int = 0
    # Stretches where the kernel dropped events: (start, end, cpu, events dropped).
    # Nothing that happened on that CPU between start and end was recorded.
    gaps: list[tuple[int, int, int, int]] = field(default_factory=list)
    # False if the trace was converted by an old kevdump that did not pass the
    # DROPPED events through: then we cannot know whether data was lost.
    loss_known: bool = True

    # --- time helpers -------------------------------------------------
    def us(self, cycles: int) -> float:
        """Duration in cycles -> microseconds."""
        return cycles * 1e6 / self.cycles_per_sec

    def rel_ms(self, t: int) -> float:
        """Absolute clock -> milliseconds since the start of the trace."""
        return (t - self.t0) * 1e3 / self.cycles_per_sec

    # --- naming -------------------------------------------------------
    def pname(self, pid: int) -> str:
        n = self.process_names.get(pid, str(pid))
        return n.rsplit("/", 1)[-1]

    def tname(self, key: tuple[int, int]) -> str:
        return self.thread_names.get(key, "tid%d" % key[1])

    def label(self, key: tuple[int, int]) -> str:
        return "%s/%s" % (self.pname(key[0]), self.tname(key))


def read_rows(path: str) -> tuple[list[dict], dict]:
    """The raw events of a kevdump file, and its header line."""
    opener = gzip.open if path.endswith(".gz") else open
    rows, header = [], {}
    with opener(path, "rt") as f:
        for line in f:
            o = json.loads(line)
            if o.get("hdr"):
                header = o
            else:
                rows.append(o)
    if not header:
        raise ValueError("%s: no header line (was kevdump interrupted?)" % path)
    return rows, header


def load(path: str) -> Trace:
    rows, header = read_rows(path)
    return from_rows(rows, header, path)


def from_rows(rows: list[dict], header: dict, path: str = "") -> Trace:
    # libtraceparser hands events over per buffer; order by time (stable, so
    # events with equal timestamps keep the kernel's order).
    rows.sort(key=lambda o: o["t"])
    tr = Trace(path=path, cycles_per_sec=float(header["cycles_per_sec"]),
               cpu_num=int(header.get("cpu_num") or 1),
               t0=rows[0]["t"] if rows else 0, header=header, n_raw=len(rows))

    tr.loss_known = bool(header.get("control"))
    last_on_cpu: dict[int, int] = {}
    for o in rows:
        c, e, d, t, cpu = o["c"], o["e"], o["d"], o["t"], o["cpu"]
        if c == C_CONTROL:
            if e == CTL_DROPPED:
                tr.gaps.append((last_on_cpu.get(cpu, tr.t0), t, cpu, d[0] if d else 0))
            if e != CTL_BUFFEREND:      # TIME, BUFFER and DROPPED are written when logging resumes
                continue
        last_on_cpu[cpu] = t
        if c == C_THREAD:
            # wide mode: pid, tid, priority, policy
            tr.thread_events.append(ThreadEvent(
                t, cpu, d[0], d[1], e,
                d[2] if len(d) > 2 else None, d[3] if len(d) > 3 else None))
        elif c == C_PROCESS:
            if e == PROCCREATE_NAME and len(d) >= 3:      # ppid, pid, name
                tr.process_names[d[1]] = _cstr(d[2:])
            elif e == PROCTHREAD_NAME and len(d) >= 3:    # pid, tid, name
                tr.thread_names[(d[0], d[1])] = _cstr(d[2:])
        elif c == C_USER and len(d) >= 2:
            tr.user_events.append(UserEvent(t, cpu, e, _s32(d[0]), _s32(d[1])))
        elif c == C_COMM:
            tr.comm_events.append({"t": t, "cpu": cpu, "e": e, "d": d})
        elif c in (C_KERCALLENTER, C_KERCALLEXIT):
            tr.kercall_events.append({"t": t, "cpu": cpu, "c": c, "e": e, "d": d})
    return tr


def _s32(v: int) -> int:
    return v - (1 << 32) if v >= (1 << 31) else v
