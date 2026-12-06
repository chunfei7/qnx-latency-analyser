"""Independent cross-check using QNX's own `traceprinter`.

This file deliberately shares no code with the analyser. It reads the text
that QNX's traceprinter prints for the same .kev file (a different decoder
from our kevdump), and checks two things:

  A. Decoding: every thread state event the analyser saw (via
     libtraceparser + kevdump) appears in traceprinter's output with the
     same time, CPU, thread, state and priority, and vice versa.

  B. Numbers: a second, deliberately naive method recomputes the key
     durations: "how long was the victim blocked" and "how long did the
     culprit hold the CPU while the victim was blocked", by simply
     overlapping intervals. No waker logic, no chain following. If the
     analyser's answers match this, they are not artefacts of its own
     algorithm.

  C. Completeness: when the kernel's trace buffers are full it cannot
     record events, and once it can again it writes a DROPPED event saying
     how many it threw away. Missing events would silently break any
     analysis, so we count the DROPPED events traceprinter shows and check
     that the analyser saw the same number.

What this does NOT check is the analyser's reasoning about who is to blame
(wakers, chains, categories). That is tested by the planted bugs, the
held-out scenarios and the unit tests.

Usage: python3 -m qla.crosscheck [--md docs/CROSSCHECK.md] traces/*.kev   (needs traceprinter in PATH)
"""
from __future__ import annotations

import gzip
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict

THREAD_RE = re.compile(r"^t:0x([0-9a-f]+) CPU:(\d+) THREAD\s+:TH(\w+)\s+pid:(\d+) tid:(\d+)(?: priority:(\d+) policy:(\d+))?")
USER_RE = re.compile(r"^t:0x([0-9a-f]+) CPU:(\d+) USREVENT\s+:EVENT:(\d+).*d0:0x([0-9a-f]+) d1:0x([0-9a-f]+)")
NAME_HDR_RE = re.compile(r"^t:0x[0-9a-f]+ CPU:\d+ PROCESS\s+:PROCTHREAD_NAME")
CPS_RE = re.compile(r"TRACE_CYCLES_PER_SEC:: (\d+)")
BUFFER_RE = re.compile(r"^t:0x[0-9a-f]+ CPU:(\d+) CONTROL\s+:BUFFER\s+sequence = (\d+), num_events = \d+")
DROPPED_RE = re.compile(r"^t:0x[0-9a-f]+ CPU:(\d+) CONTROL\s+:DROPPED\s+dropped_events = (\d+)")

STATE_NUM = {"DEAD": 0, "RUNNING": 1, "READY": 2, "STOPPED": 3, "SEND": 4, "RECEIVE": 5,
             "REPLY": 6, "MQ_SEND": 7, "MQ_RECEIVE": 8, "WAITPAGE": 9, "SIGSUSPEND": 10,
             "SIGWAITINFO": 11, "NANOSLEEP": 12, "MUTEX": 13, "CONDVAR": 14, "JOIN": 15,
             "INTR": 16, "SEM": 17, "WAITCTX": 18, "RWLOCK_READ": 19, "RWLOCK_WRITE": 20,
             "BARRIER": 21, "PIPE": 22, "CREATE": 24, "DESTROY": 25, "MUON_MUTEX": 26,
             "TRACEBUFFER": 27, "INTR_ATTACH_EV": 28, "TIMER_DELEGATE": 29, "SEND_NOTIFY": 30}


def read_traceprinter(kev: str):
    txt = subprocess.run(["traceprinter", "-f", kev], capture_output=True, text=True).stdout
    lines = txt.splitlines()
    cps = float(CPS_RE.search(txt).group(1))
    th, us, names = [], [], {}
    buffers, dropped = 0, 0
    for ln in lines:
        if BUFFER_RE.match(ln):
            buffers += 1
        else:
            md = DROPPED_RE.match(ln)
            if md:
                dropped += int(md.group(2))
    i = 0
    while i < len(lines):
        ln = lines[i]
        mt = THREAD_RE.match(ln)
        if mt:
            t, cpu, st, pid, tid, prio, pol = mt.groups()
            th.append((int(t, 16), int(cpu), STATE_NUM.get(st, st), int(pid), int(tid),
                       int(prio) if prio else None))
        else:
            mu = USER_RE.match(ln)
            if mu:
                t, cpu, code, d0, d1 = mu.groups()
                us.append((int(t, 16), int(cpu), int(code), int(d0, 16), int(d1, 16)))
            elif NAME_HDR_RE.match(ln) and i + 3 < len(lines):
                pid = int(lines[i + 1].split(":")[1]); tid = int(lines[i + 2].split(":")[1])
                names[(pid, tid)] = lines[i + 3].split("name:", 1)[1].strip()
                i += 3
        i += 1
    # traceprinter prints in file (buffer) order; sort by time like any consumer
    th.sort(key=lambda r: r[0])
    return cps, th, us, names, (buffers, dropped)


def read_kevdump(jsonl_gz: str):
    """Thread events, and the number of events the kernel says it dropped
    (None if the file comes from an old kevdump that did not record that)."""
    th, dropped, known = [], 0, False
    with gzip.open(jsonl_gz, "rt") as f:
        for line in f:
            o = json.loads(line)
            if o.get("hdr"):
                known = bool(o.get("control"))
            elif o.get("c") == 10:
                d = o["d"]
                th.append((o["t"], o["cpu"], o["e"], d[0], d[1], d[2] if len(d) > 2 else None))
            elif o.get("c") == 1 and o.get("e") == 8:
                dropped += o["d"][0]
    return th, (dropped if known else None)


def intervals(th, key, states):
    """Naive: [enter, leave) intervals where thread `key` is in one of `states`."""
    out, cur = [], None
    for t, cpu, st, pid, tid, prio in th:
        if (pid, tid) != key:
            continue
        if cur is not None and st != cur[1]:
            out.append((cur[0], t))
            cur = None
        if st in states and cur is None:
            cur = (t, st)
    return out


def running_on(th, key, cpu_filter=None):
    """Naive: intervals where `key` is the last thread to enter RUNNING on a CPU."""
    out, last = [], {}
    for t, cpu, st, pid, tid, prio in th:
        if st != 1:
            continue
        prev = last.get(cpu)
        if prev and prev[0] == key:
            out.append((prev[1], t))
        last[cpu] = ((pid, tid), t)
    return out


def overlap(a, bs):
    s = 0
    for b0, b1 in bs:
        lo, hi = max(a[0], b0), min(a[1], b1)
        if hi > lo:
            s += hi - lo
    return s


def find(names, short):
    return [k for k, v in names.items() if v == short][0]


def check(kev: str) -> dict:
    cps, th, us, names, (buffers, dropped) = read_traceprinter(kev)
    kd, kd_dropped = read_kevdump(kev[:-4] + ".jsonl.gz")
    A = Counter(th)
    B = Counter(kd)
    res = {"trace": kev, "traceprinter_thread_events": len(th), "kevdump_thread_events": len(kd),
           "only_in_traceprinter": sum((A - B).values()), "only_in_kevdump": sum((B - A).values()),
           "buffers": buffers, "dropped_events": dropped,
           "analyser_dropped_events": kd_dropped}
    usec = lambda c: c * 1e6 / cps
    wl = kev.rsplit("/", 1)[-1][:-4]
    nums = {}
    if wl in ("w1_sem_inversion", "w2_msg_chain"):
        victim = find(names, "H_control" if wl.startswith("w1") else "H_client")
        culprit = find(names, "M_hog")
        waits = intervals(th, victim, {17} if wl.startswith("w1") else {4, 6})
        waits = [w for w in waits if usec(w[1] - w[0]) > 1000]
        cul = running_on(th, culprit)
        nums = {"blocked_us": [round(usec(w[1] - w[0])) for w in waits],
                "culprit_ran_during_block_us": [round(usec(overlap(w, cul))) for w in waits]}
    elif wl == "w3_same_prio_hog":
        victim, culprit = find(names, "sensor"), find(names, "batch")
        ready = [w for w in intervals(th, victim, {2}) if usec(w[1] - w[0]) > 1000]
        cul = running_on(th, culprit)
        nums = {"ready_us": [round(usec(w[1] - w[0])) for w in ready],
                "culprit_ran_during_ready_us": [round(usec(overlap(w, cul))) for w in ready]}
    elif wl == "w4_deadline_miss":
        victim = find(names, "ctrl_loop")
        own = running_on(th, victim)
        # job windows from user events written on CPU 0 by ctrl_loop: 10=begin(job, lateness) 11=end
        begins = {d0: t - d1 * cps / 1e6 for t, cpu, code, d0, d1 in us if code == 10}
        ends = {d0: t for t, cpu, code, d0, d1 in us if code == 11}
        late = [(j, begins[j], ends[j]) for j in ends if j in begins and usec(ends[j] - begins[j]) > 10000]
        nums = {"missed_jobs": [j for j, _, _ in late],
                "own_running_us": [round(usec(overlap((b, e), own))) for _, b, e in late]}
    res["naive_numbers"] = nums
    return res


def analyser_numbers(kev: str) -> dict:
    """The analyser's answers to the same questions (imported only here, for the table)."""
    from . import analyse, model, report, trace
    tr = trace.load(kev[:-4] + ".jsonl.gz")
    m = model.build(tr)
    causes = [report.describe(m, g) for g in report.group(analyse.analyse(m))]
    wl = kev.rsplit("/", 1)[-1][:-4]
    mine = [c for c in causes if c["victim"].split("/")[0] == wl]
    out = {"findings": len(mine)}
    for c in mine:
        if c["kind"] == "priority_inversion":
            out["blocked_us"] = [round(o["waited_us"]) for o in c["occurrences"]]
            out["culprit_us"] = [round(o["main_culprit_us"]) for o in c["occurrences"]]
        elif c["kind"] == "same_priority_starvation":
            out["ready_us"] = [round(o["ready_us"]) for o in c["occurrences"]]
            out["culprit_us"] = [round(o["main_culprit_us"]) for o in c["occurrences"]]
        elif c["kind"] == "deadline_miss" and c["cause"] == "own_execution":
            out["missed_jobs"] = [o["job"] for o in c["occurrences"]]
    return out


def markdown(rows) -> str:
    out = ["# Cross-check: analyser vs. QNX traceprinter", "",
           "Generated by `python3 -m qla.crosscheck --md docs/CROSSCHECK.md traces/*.kev`.", "",
           "**A. Decoding.** Every thread state event read through libtraceparser (our kevdump) "
           "is compared with the text QNX's own `traceprinter` prints for the same `.kev` file: "
           "time, CPU, pid, tid, state and priority. The last columns count the events the "
           "kernel says it dropped (its DROPPED markers), as traceprinter shows them and as "
           "the analyser read them.", "",
           "This checks that the trace is read correctly and completely. It does not check the "
           "analyser's reasoning about blame; the planted and held-out bugs do that.", "",
           "| Trace | traceprinter events | kevdump events | only in traceprinter | only in kevdump | buffers | dropped events (traceprinter) | dropped events (analyser) |",
           "|---|---|---|---|---|---|---|---|"]
    for r, _ in rows:
        out.append("| %s | %d | %d | %d | %d | %d | %d | %s |" % (r["trace"].rsplit("/", 1)[-1],
                   r["traceprinter_thread_events"], r["kevdump_thread_events"],
                   r["only_in_traceprinter"], r["only_in_kevdump"],
                   r["buffers"], r["dropped_events"],
                   "?" if r["analyser_dropped_events"] is None else r["analyser_dropped_events"]))
    out += ["", "Total: %d thread events compared, %d differences, %d events dropped by the kernel." % (
        sum(r["traceprinter_thread_events"] for r, _ in rows),
        sum(r["only_in_traceprinter"] + r["only_in_kevdump"] for r, _ in rows),
        sum(r["dropped_events"] for r, _ in rows))]
    out += ["", "**B. Numbers.** A deliberately naive method (no waker tracking, no blocking "
            "chain, just overlapping intervals from traceprinter's text) recomputes how long the "
            "victim waited and how long the culprit held the CPU meanwhile. Values in microseconds.", "",
            "| Trace | Quantity | Naive (traceprinter) | Analyser | Max difference |",
            "|---|---|---|---|---|"]
    pairs = [("blocked_us", "blocked_us", "victim blocked"),
             ("culprit_ran_during_block_us", "culprit_us", "culprit ran while victim blocked"),
             ("ready_us", "ready_us", "victim ready but not running"),
             ("culprit_ran_during_ready_us", "culprit_us", "culprit ran while victim ready"),
             ("missed_jobs", "missed_jobs", "jobs that missed the deadline")]
    for r, a in rows:
        n = r["naive_numbers"]
        name = r["trace"].rsplit("/", 1)[-1]
        if not n:
            out.append("| %s | findings in the workload | - | %d | - |" % (name, a["findings"]))
        for nk, ak, label in pairs:
            if nk in n and ak in a:
                if len(n[nk]) == len(a[ak]):
                    d = max(abs(x - y) for x, y in zip(n[nk], a[ak]))
                else:
                    d = "count differs"
                out.append("| %s | %s | %s | %s | %s |" % (name, label, n[nk], a[ak], d))
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    argv = list(argv or sys.argv[1:])
    md = None
    if argv[:1] == ["--md"]:
        md, argv = argv[1], argv[2:]
    out = [check(k) for k in argv]
    print(json.dumps(out, indent=1))
    if md:
        open(md, "w").write(markdown([(r, analyser_numbers(r["trace"])) for r in out]))
    return 0 if all(r["only_in_traceprinter"] == 0 and r["only_in_kevdump"] == 0
                    and r["dropped_events"] == r["analyser_dropped_events"] for r in out) else 1


if __name__ == "__main__":
    sys.exit(main())
