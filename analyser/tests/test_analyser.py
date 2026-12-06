"""Unit tests on small hand-made traces, plus invariants on the real ones.

The synthetic traces use 1 cycle = 1 microsecond, so every number below can
be checked by hand. Run from analyser/:  python3 -m unittest -v
"""
from __future__ import annotations

import glob
import os
import unittest

from qla import analyse, model, report
from qla.trace import ThreadEvent, Trace

RUN, READY, REPLY, SEND, NANOSLEEP, SEM, JOIN, RECEIVE = 1, 2, 6, 4, 12, 17, 15, 5
APP = 10                      # pid of the made-up application
IDLE = (1, 1)                 # procnto's idle thread
L, M, H, A, B = (APP, 1), (APP, 2), (APP, 3), (APP, 4), (APP, 5)
M2 = (APP, 6)
IDLE1 = (1, 3)                # the idle thread of a second CPU
CLOCK = (1, 2)                # procnto's per-CPU clock thread: it ends waits that time out
FIFO, RR = 1, 2               # scheduling policies, as in <sched.h>
NAMES = {L: "L", M: "M", H: "H", A: "srvA", B: "srvB", IDLE: "idle", M2: "M2",
         CLOCK: "clock_cpu_0", IDLE1: "idle_1"}
TRACES = os.path.join(os.path.dirname(__file__), "..", "..", "traces")


def make(events) -> model.Model:
    """events: (t, thread, state, prio[, cpu[, policy]]) in time order."""
    tr = Trace(path="synthetic", cycles_per_sec=1e6, cpu_num=1, t0=0)
    for e in events:
        t, key, state, prio = e[:4]
        cpu = e[4] if len(e) > 4 else 0
        pol = e[5] if len(e) > 5 else FIFO
        tr.thread_events.append(ThreadEvent(t, cpu, key[0], key[1], state, prio, pol))
    tr.process_names = {1: "procnto-smp-instr", APP: "app"}
    tr.thread_names = dict(NAMES)
    tr.n_raw = len(events)
    return model.build(tr)


# L takes a semaphore, H blocks on it, M (between them) runs for 1000 us
# while L is ready: a textbook unbounded priority inversion.
SEM_INVERSION = [
    (0, IDLE, RUN, 0),
    (5, L, RUN, 10),
    (100, L, READY, 10), (100, H, RUN, 30),       # H wakes and preempts L
    (110, H, SEM, 30), (110, L, RUN, 10),         # H blocks on the semaphore L holds
    (150, L, READY, 10), (150, M, RUN, 20),       # M wakes and preempts L
    (1150, M, NANOSLEEP, 20), (1150, L, RUN, 10),
    (1200, H, READY, 30),                         # L posts: H becomes ready on L's CPU
    (1201, L, READY, 10), (1201, H, RUN, 30),
    (1300, H, NANOSLEEP, 30), (1300, L, RUN, 10),
    (1400, L, NANOSLEEP, 10), (1400, IDLE, RUN, 0),
]


class StateMachine(unittest.TestCase):
    def test_intervals_cover_time_without_gaps(self):
        m = make(SEM_INVERSION)
        for tl in m.threads.values():
            for a, b in zip(tl.intervals, tl.intervals[1:]):
                self.assertEqual(a.end, b.start)

    def test_waker_is_the_thread_running_when_the_victim_became_ready(self):
        m = make(SEM_INVERSION)
        sem = [iv for iv in m.threads[H].intervals if iv.state == SEM][0]
        self.assertEqual((sem.start, sem.end, sem.waker), (110, 1200, L))

    def test_duplicate_events_are_ignored(self):
        m = make([(0, L, RUN, 10), (5, L, RUN, 10), (9, L, NANOSLEEP, 10), (20, IDLE, RUN, 0)])
        self.assertEqual([iv.state for iv in m.threads[L].intervals], [RUN, NANOSLEEP])


class Explain(unittest.TestCase):
    def test_pieces_add_up_to_the_window(self):
        m = make(SEM_INVERSION)
        pieces = analyse.explain(m, H, 110, 1200)
        self.assertEqual(sum(p.dur for p in pieces), 1090)

    def test_semaphore_inversion_breakdown(self):
        m = make(SEM_INVERSION)
        pieces = analyse.explain(m, H, 110, 1200)
        analyse.classify(m, pieces, 30)
        self.assertEqual(analyse.totals(pieces),
                         {"dependency_work": 90, "priority_inversion": 1000})
        self.assertEqual(analyse.culprits(pieces, "priority_inversion"), {M: 1000})

    def test_ready_right_after_wakeup_is_scheduling_not_blame(self):
        m = make(SEM_INVERSION)
        pieces = analyse.explain(m, H, 110, 1201)    # include the 1 us handoff
        analyse.classify(m, pieces, 30)
        last = pieces[-1]
        self.assertEqual((last.culprit, last.category, last.dur), (L, "scheduling", 1))


class Findings(unittest.TestCase):
    def test_semaphore_inversion_found_once(self):
        m = make(SEM_INVERSION)
        fs = analyse.find_inversions(m, analyse.Options())
        self.assertEqual(len(fs), 1)
        f = fs[0]
        self.assertEqual((f.victim, f.detail["holder"], f.detail["via"]), (H, L, ["SEM"]))
        d = report.describe(m, report.group(fs)[0])
        self.assertEqual(d["title"], "Priority inversion through a semaphore")
        self.assertEqual(d["occurrences"][0]["main_culprit_us"], 1000)

    def test_higher_priority_preemption_is_not_an_inversion(self):
        # same trace, but M is more important than H: plain preemption
        m = make([(t, k, s, 40 if k == M else p) for t, k, s, p in SEM_INVERSION])
        self.assertEqual(analyse.find_inversions(m, analyse.Options()), [])
        pieces = analyse.explain(m, H, 110, 1200)
        analyse.classify(m, pieces, 30)
        self.assertEqual(analyse.totals(pieces).get("higher_priority"), 1000)

    def test_short_inversion_below_threshold_is_ignored(self):
        m = make(SEM_INVERSION)
        self.assertEqual(analyse.find_inversions(m, analyse.Options(min_inversion_us=2000)), [])

    def test_join_is_not_followed(self):
        # main waits in pthread_join for L; M preempting L must not be blamed
        main = (APP, 9)
        ev = [(0, IDLE, RUN, 0), (1, main, RUN, 30), (2, main, JOIN, 30), (2, L, RUN, 10),
              (10, L, READY, 10), (10, M, RUN, 20), (2000, M, NANOSLEEP, 20), (2000, L, RUN, 10),
              (2100, main, READY, 30), (2101, L, 0, 10), (2101, main, RUN, 30)]
        m = make(ev)
        self.assertEqual(analyse.find_inversions(m, analyse.Options()), [])

    def test_message_chain_is_followed_through_two_servers(self):
        # H sends to srvA, srvA forwards to srvB (fixed priority 10), M preempts srvB.
        ev = [(0, IDLE, RUN, 0),
              (1, A, RECEIVE, 10), (1, B, RECEIVE, 10),
              (10, H, RUN, 30), (20, H, REPLY, 30), (20, A, RUN, 30),
              (30, A, REPLY, 30), (30, B, RUN, 10),
              (40, B, READY, 10), (40, M, RUN, 20),
              (1040, M, NANOSLEEP, 20), (1040, B, RUN, 10),
              (1100, A, READY, 30), (1101, B, RECEIVE, 10), (1101, A, RUN, 30),
              (1110, H, READY, 30), (1111, A, RECEIVE, 30), (1111, H, RUN, 30),
              (1200, H, NANOSLEEP, 30), (1200, IDLE, RUN, 0)]
        m = make(ev)
        fs = analyse.find_inversions(m, analyse.Options())
        self.assertEqual(len(fs), 1, [(f.victim, f.detail["chain"]) for f in fs])
        self.assertEqual(fs[0].victim, H)
        self.assertEqual(fs[0].detail["chain"], [H, A, B])
        self.assertEqual(fs[0].detail["via"], ["REPLY", "REPLY"])
        d = report.describe(m, report.group(fs)[0])
        self.assertIn("_NTO_CHF_FIXED_PRIORITY", d["why"])


class HeldOut(unittest.TestCase):
    """Rules added after the held-out scenarios (workloads/heldout.c) found mistakes."""

    @staticmethod
    def sharing(policy):
        # L and M have the same priority; M has the CPU for 4000 us while L is ready
        return make([(0, IDLE, RUN, 0), (10, L, RUN, 20, 0, policy), (20, L, READY, 20, 0, policy),
                     (20, M, RUN, 20, 0, policy), (4020, M, READY, 20, 0, policy),
                     (4020, L, RUN, 20, 0, policy), (5000, L, NANOSLEEP, 20, 0, policy),
                     (5000, M, RUN, 20, 0, policy), (5100, M, NANOSLEEP, 20, 0, policy),
                     (5100, IDLE, RUN, 0)])

    def test_fifo_thread_holding_the_cpu_is_starvation(self):
        fs = analyse.find_same_prio(self.sharing(FIFO), analyse.Options())
        self.assertEqual([(f.victim, f.detail["culprits"]) for f in fs], [(L, {M: 4000})])

    def test_round_robin_sharing_is_not_starvation(self):
        m = self.sharing(RR)
        self.assertEqual(analyse.find_same_prio(m, analyse.Options()), [])
        pieces = analyse.explain(m, L, 20, 4020)
        analyse.classify(m, pieces, 20)
        self.assertEqual(analyse.totals(pieces), {"round_robin": 4000})

    def test_waker_that_keeps_the_cpu_is_not_forgiven(self):
        # H waits for L. L waits for something M releases at 300, but M (priority 20,
        # below H) then keeps the CPU for 1000 us more while L is ready. That is an
        # inversion, not "M finishing its kernel call".
        ev = [(0, IDLE, RUN, 0), (5, L, RUN, 10),
              (100, L, READY, 10), (100, H, RUN, 30),
              (110, H, SEM, 30), (110, L, RUN, 10),
              (150, L, SEM, 10), (150, M, RUN, 20),
              (300, L, READY, 10),
              (1300, M, NANOSLEEP, 20), (1300, L, RUN, 10),
              (1350, H, READY, 30), (1351, L, READY, 10), (1351, H, RUN, 30),
              (1400, H, NANOSLEEP, 30), (1400, L, RUN, 10),
              (1500, L, NANOSLEEP, 10), (1500, IDLE, RUN, 0)]
        fs = analyse.find_inversions(make(ev), analyse.Options())
        self.assertEqual([(f.victim, f.detail["holder"], f.detail["culprits"]) for f in fs],
                         [(H, L, {M: 1000})])

    def test_wait_ended_by_timeout_has_no_waker(self):
        # H's semaphore wait times out: procnto's clock thread makes it ready.
        # H was not waiting FOR the clock thread, so there is no chain to follow.
        ev = [(0, IDLE, RUN, 0), (5, CLOCK, RECEIVE, 255), (10, H, RUN, 30),
              (20, H, SEM, 30), (20, L, RUN, 10),
              (8000, L, READY, 10), (8000, CLOCK, RUN, 255),
              (8001, H, READY, 30),
              (8002, CLOCK, RECEIVE, 255), (8002, H, RUN, 30),
              (8100, H, NANOSLEEP, 30), (8100, L, RUN, 10)]
        m = make(ev)
        sem = [iv for iv in m.threads[H].intervals if iv.state == SEM][0]
        self.assertIsNone(sem.waker)
        pieces = analyse.explain(m, H, sem.start, sem.end)
        analyse.classify(m, pieces, 30)
        self.assertEqual(analyse.totals(pieces), {"blocked": 7981})

    def test_every_big_culprit_is_named(self):
        # two rounds of the same inversion; M preempts L in the first, M2 in the second
        again = [(t + 2000, M2 if k == M else k, s, p) for t, k, s, p in SEM_INVERSION[1:]]
        m = make(SEM_INVERSION + again)
        d = report.describe(m, report.group(analyse.find_inversions(m, analyse.Options()))[0])
        self.assertEqual((d["count"], d["culprit"], d["also"]), (2, "app/M", ["app/M2"]))
        self.assertEqual([o["main_culprit_us"] for o in d["occurrences"]], [1000, 1000])
        self.assertEqual([o["other_culprits"] for o in d["occurrences"]], [{}, {}])


# Two CPUs. H (on CPU 0) waits on a semaphore held by L. L could run on either
# CPU, but hog M takes CPU 0 and hog M2 takes CPU 1, so L sits READY until M2
# is done. Both hogs kept L out, not only the one on the CPU L ended up on.
TWO_CPUS = [
    (0, IDLE, RUN, 0, 0), (0, IDLE1, RUN, 0, 1),
    (5, L, RUN, 10, 1),
    (100, H, RUN, 30, 0),
    (110, H, SEM, 30, 0), (110, IDLE, RUN, 0, 0),
    (150, M, RUN, 20, 0),
    (150, L, READY, 10, 1), (150, M2, RUN, 20, 1),
    (1150, M2, NANOSLEEP, 20, 1), (1150, L, RUN, 10, 1),
    (1160, M, NANOSLEEP, 20, 0), (1160, IDLE, RUN, 0, 0),
    (1200, H, READY, 30, 1),                       # L posts, on CPU 1
    (1201, H, RUN, 30, 0),
    (1300, H, NANOSLEEP, 30, 0), (1300, IDLE, RUN, 0, 0),
    (1400, L, NANOSLEEP, 10, 1), (1400, IDLE1, RUN, 0, 1),
]


class SeveralCpus(unittest.TestCase):
    def test_hogs_on_both_cpus_are_both_named(self):
        m = make(TWO_CPUS)
        fs = analyse.find_inversions(m, analyse.Options())
        d = report.describe(m, report.group(fs)[0])
        self.assertEqual((d["culprit"], d["also"], d["also_prio"]), ("app/M2", ["app/M"], [20]))
        self.assertEqual(d["occurrences"][0]["main_culprit_us"], 1000)    # time is not counted twice
        self.assertIn("M2 (priority 20) and M (priority 20)", d["occurrences"][0]["story"])

    def test_thread_pinned_to_one_cpu_does_not_blame_the_other_cpu(self):
        # Earlier in the trace L sat READY on CPU 1 for 2 ms behind A (priority 40)
        # while CPU 0 was idle: so L cannot use CPU 0, and M on CPU 0 is not in its way.
        before = [(0, IDLE, RUN, 0, 0), (0, IDLE1, RUN, 0, 1), (5, L, RUN, 10, 1),
                  (10, L, READY, 10, 1), (10, A, RUN, 40, 1),
                  (2010, A, NANOSLEEP, 40, 1), (2010, L, RUN, 10, 1)]
        later = [(t + 3000, k, s, p, c) for t, k, s, p, c in TWO_CPUS[3:]]
        m = make(before + later)
        self.assertEqual(m.cpus_avoided(L), {0})
        d = report.describe(m, report.group(analyse.find_inversions(m, analyse.Options()))[0])
        self.assertEqual((d["culprit"], d["also"]), ("app/M2", []))


class LostData(unittest.TestCase):
    """When the kernel dropped events, say "cannot tell" instead of guessing."""

    @staticmethod
    def with_gap(start, end):
        m0 = make(SEM_INVERSION)
        m0.trace.gaps = [(start, end, 0, 40)]      # 40 events dropped on CPU 0
        return model.build(m0.trace)

    def test_delay_that_touches_a_gap_is_not_explained(self):
        m = self.with_gap(600, 700)                # in the middle of H's wait (110..1200)
        fs = analyse.find_inversions(m, analyse.Options())
        self.assertEqual([f.uncertain for f in fs], [True])
        d = report.describe(m, report.group(fs)[0])
        self.assertEqual((d["kind"], d["culprit"], d["suspected"]),
                         ("cannot_tell", None, "priority_inversion"))
        self.assertEqual(d["occurrences"][0]["events_dropped"], 40)
        self.assertIn("WARNING: the trace is incomplete", report.text(m, [d]))

    def test_delay_away_from_the_gap_is_still_explained(self):
        m = self.with_gap(1320, 1330)              # after H's wait is over
        fs = analyse.find_inversions(m, analyse.Options())
        self.assertEqual([f.uncertain for f in fs], [False])
        self.assertEqual(report.describe(m, report.group(fs)[0])["kind"], "priority_inversion")

    def test_gap_on_a_thread_of_the_chain_counts_too(self):
        # the gap falls while H is already running again, but L's READY interval
        # that the explanation used (150..1150) started before it and spans it
        m = self.with_gap(140, 160)
        self.assertTrue(analyse.find_inversions(m, analyse.Options())[0].uncertain)

    def test_wait_that_looks_fine_but_touches_a_gap_is_not_cleared(self):
        # Found by fault injection: delete the one event "L runs again" and the
        # inversion disappears from the pieces. The wait must still be listed.
        evs = [e for e in SEM_INVERSION if e != (1150, L, RUN, 10)]
        self.assertEqual(len(evs), len(SEM_INVERSION) - 1)
        m0 = make(evs)
        blind = [f for f in analyse.find_inversions(m0, analyse.Options()) if f.victim == H]
        self.assertEqual(blind, [])               # without the marker: silently nothing
        m0.trace.gaps = [(1100, 1160, 0, 1)]
        m = model.build(m0.trace)
        fs = [f for f in analyse.find_inversions(m, analyse.Options()) if f.victim == H]
        self.assertEqual([(f.uncertain, f.unchecked) for f in fs], [(True, True)])
        d = [report.describe(m, g) for g in report.group(fs)]
        self.assertEqual((d[0]["kind"], d[0]["checked"]), ("cannot_tell", False))
        self.assertIn("COULD NOT BE CHECKED", report.text(m, d))

    def test_old_conversions_say_that_loss_is_unknown(self):
        m = make(SEM_INVERSION)
        m.trace.loss_known = False
        self.assertIn("not known", report.text(m, [])  )


@unittest.skipUnless(glob.glob(os.path.join(TRACES, "*.jsonl.gz")), "no captured traces")
class RealTraces(unittest.TestCase):
    """Invariants that must hold on every captured trace."""

    def test_every_explained_window_adds_up(self):
        from qla import trace
        for path in sorted(glob.glob(os.path.join(TRACES, "*.jsonl.gz"))):
            m = model.build(trace.load(path))
            checked = 0
            for key, tl in m.threads.items():
                for iv in tl.intervals:
                    if iv.state in model.DEPENDENCY_STATES and iv.end is not None:
                        pieces = analyse.explain(m, key, iv.start, iv.end)
                        self.assertEqual(sum(p.dur for p in pieces), iv.end - iv.start,
                                         "%s %s at %d" % (path, key, iv.start))
                        checked += 1
            self.assertGreater(checked, 0, path)


if __name__ == "__main__":
    unittest.main()
