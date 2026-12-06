"""Unit tests on small hand-made traces, plus invariants on the real ones.

The synthetic traces use 1 cycle = 1 microsecond, so every number below can
be checked by hand. Run from analyser/:  python3 -m unittest -v
"""
from __future__ import annotations

import glob
import os
import unittest

from qla import analyse, model, nearmiss, noreturn, report, risk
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


class RulesThatKeepHealthyProgramsQuiet(unittest.TestCase):
    """A raised thread, a short turn and a sliver of inversion are not root causes."""

    def test_thread_raised_by_a_priority_ceiling_is_not_equal_priority_starvation(self):
        # L (own priority 10) runs at 30 inside a ceiling mutex while H (30) is ready.
        m = make([(0, IDLE, RUN, 0), (10, L, RUN, 10), (100, L, RUN, 30),
                  (200, H, READY, 30), (6200, L, RUN, 10), (6200, L, READY, 10), (6200, H, RUN, 30),
                  (6300, H, NANOSLEEP, 30), (6300, L, RUN, 10), (6400, L, NANOSLEEP, 10),
                  (6400, IDLE, RUN, 0)])
        self.assertEqual(m.base_prio(L), 10)
        self.assertEqual(analyse.find_same_prio(m, analyse.Options()), [])
        pieces = analyse.explain(m, H, 200, 6200)
        analyse.classify(m, pieces, 30)
        self.assertEqual(analyse.totals(pieces), {"boosted": 6000})

    def test_turns_shorter_than_a_round_robin_timeslice_are_not_starvation(self):
        # L waits 6000 us behind M then M2 (3000 us each): under SCHED_RR it would
        # have waited just as long, so FIFO is not to blame.
        ev = [(0, IDLE, RUN, 0), (10, L, RUN, 20), (20, L, READY, 20), (20, M, RUN, 20),
              (3020, M, NANOSLEEP, 20), (3020, M2, RUN, 20), (6020, M2, NANOSLEEP, 20),
              (6020, L, RUN, 20), (7000, L, NANOSLEEP, 20), (7000, IDLE, RUN, 0)]
        self.assertEqual(analyse.find_same_prio(make(ev), analyse.Options()), [])
        # ... but one thread holding the CPU for 6000 us in one go is
        ev2 = [e for e in ev if e[1] != M2 and e[:2] != (3020, M)] + [(6020, M, NANOSLEEP, 20)]
        f, = analyse.find_same_prio(make(sorted(ev2)), analyse.Options())
        self.assertEqual(f.detail["longest_turn_cycles"], 6000)

    def test_a_sliver_of_inversion_in_a_long_wait_is_not_a_root_cause(self):
        # H waits 100 ms on L; L sleeps for 98 ms of it and M runs for 1 ms while L is ready.
        ev = [(0, IDLE, RUN, 0), (5, L, RUN, 10), (100, L, READY, 10), (100, H, RUN, 30),
              (110, H, SEM, 30), (110, L, RUN, 10), (150, L, NANOSLEEP, 10), (150, IDLE, RUN, 0),
              (98150, L, READY, 10), (98150, M, RUN, 20), (99150, M, NANOSLEEP, 20), (99150, L, RUN, 10),
              (100110, H, READY, 30), (100111, L, READY, 10), (100111, H, RUN, 30),
              (100200, H, NANOSLEEP, 30), (100200, L, RUN, 10), (100300, L, NANOSLEEP, 10),
              (100300, IDLE, RUN, 0)]
        m = make(ev)
        self.assertEqual(analyse.find_inversions(m, analyse.Options()), [])
        f, = analyse.find_inversions(m, analyse.Options(min_inversion_share=0.0))
        self.assertEqual(f.detail["culprits"], {M: 1000})


class RecorderAndGate(unittest.TestCase):
    REC = (20, 1)                 # a thread of the trace recorder

    def starved(self, pname):
        # the recorder's thread is ready for 4000 us behind L, FIFO, same priority
        m = make([(0, IDLE, RUN, 0), (10, self.REC, RUN, 10), (20, self.REC, READY, 10),
                  (20, L, RUN, 10), (4020, L, NANOSLEEP, 10), (4020, self.REC, RUN, 10),
                  (5000, self.REC, NANOSLEEP, 10), (5000, IDLE, RUN, 0)])
        m.trace.process_names[20] = pname
        return m

    def test_recorder_is_not_reported_as_a_victim(self):
        m = self.starved("tracelogger")
        self.assertEqual(analyse.analyse(m, analyse.Options()), [])
        shown = analyse.analyse(m, analyse.Options(include_recorder=True))
        self.assertEqual([f.victim for f in shown], [self.REC])

    def test_any_other_process_in_the_same_spot_is_reported(self):
        self.assertEqual([f.victim for f in analyse.analyse(self.starved("logger"), analyse.Options())],
                         [self.REC])

    def test_recorder_is_still_named_as_a_culprit(self):
        m2 = make([(t, (20, 9) if k == M else k, s, p) for t, k, s, p in SEM_INVERSION])
        m2.trace.process_names[20] = "tracelogger"
        f, = analyse.find_inversions(m2, analyse.Options())
        self.assertEqual(list(f.detail["culprits"]), [(20, 9)])

    def test_exit_codes(self):
        from qla.__main__ import verdict
        m = make(SEM_INVERSION)
        causes = [report.describe(m, g) for g in report.group(analyse.analyse(m, analyse.Options()))]
        code, lines = verdict(causes)
        self.assertEqual(code, 1)
        self.assertIn("app/H by app/M", lines[0])
        self.assertEqual(verdict(causes, max_delay_us=5000.0), (0, []))    # the wait was 1090 us
        self.assertEqual(verdict([]), (0, []))

    def test_lost_data_is_not_a_clean_pass(self):
        from qla.__main__ import verdict
        m = LostData.with_gap(600, 700)
        causes = [report.describe(m, g) for g in report.group(analyse.analyse(m, analyse.Options()))]
        self.assertEqual(verdict(causes)[0], 3)


# The semaphore wait of SEM_INVERSION without M: H waits 1090 us for L, which
# works at priority 10 the whole time. Nothing is late. Nothing protects it.
QUIET_SEM = [e for e in SEM_INVERSION if e[0] not in (150, 1150)]


class NearMiss(unittest.TestCase):
    def test_unprotected_wait_is_a_near_miss_with_the_band_between_the_two_priorities(self):
        m = make(QUIET_SEM)
        self.assertEqual(analyse.find_inversions(m, analyse.Options()), [])
        d, = nearmiss.near_misses(m)
        self.assertEqual((d["victim_key"], d["low_key"], d["band"], d["mechanism"]),
                         ([APP, 3], [APP, 1], [11, 29], "semaphore"))
        self.assertEqual((d["wait_us"], d["candidates"]), (1090, []))
        self.assertEqual(d["provoke"]["predicted_wait_us"], 1090 + nearmiss.DEFAULT_BURST_US)

    def test_a_thread_in_the_band_is_named_and_its_longest_work_is_added_to_the_wait(self):
        later = [(2000, M, RUN, 20), (3000, M, NANOSLEEP, 20), (3000, IDLE, RUN, 0)]
        d, = nearmiss.near_misses(make(QUIET_SEM + later))
        c, = d["candidates"]
        self.assertEqual((c["name"], c["prio"], c["burst_us"], c["would_wait_us"]), ("M", 20, 1000, 2090))
        self.assertEqual((c["closest_us"], c["closest_is_after"]), (800, True))

    def test_a_thread_outside_the_band_is_not_named(self):
        later = [(2000, M, RUN, 40), (3000, M, NANOSLEEP, 40), (3000, IDLE, RUN, 0)]
        d, = nearmiss.near_misses(make(QUIET_SEM + later))
        self.assertEqual(d["candidates"], [])

    def test_a_low_thread_raised_to_the_waiters_priority_is_protected(self):
        # as with priority inheritance: L works at 30 while H waits for it
        raised = [(t, k, s, 30 if (k == L and 110 <= t < 1201 and s == RUN) else p)
                  for t, k, s, p in QUIET_SEM]
        self.assertEqual(nearmiss.near_misses(make(raised)), [])

    def test_one_priority_level_apart_leaves_no_room_in_between(self):
        close = [(t, k, s, 29 if k == L else p) for t, k, s, p in QUIET_SEM]
        self.assertEqual(nearmiss.near_misses(make(close)), [])

    def test_a_wait_that_really_was_inverted_is_a_root_cause_not_a_near_miss(self):
        # L works 640 us of the wait at its own priority, and M takes 1000 us in the middle
        m = make([(0, IDLE, RUN, 0), (5, L, RUN, 10), (100, L, READY, 10), (100, H, RUN, 30),
                  (110, H, SEM, 30), (110, L, RUN, 10), (700, L, READY, 10), (700, M, RUN, 20),
                  (1700, M, NANOSLEEP, 20), (1700, L, RUN, 10), (1750, H, READY, 30),
                  (1751, L, READY, 10), (1751, H, RUN, 30), (1800, H, NANOSLEEP, 30),
                  (1800, L, RUN, 10), (1900, L, NANOSLEEP, 10), (1900, IDLE, RUN, 0)])
        self.assertEqual(len(analyse.find_inversions(m, analyse.Options())), 1)
        self.assertEqual(nearmiss.near_misses(m), [])
        d, = nearmiss.near_misses(m, include_struck=True)
        self.assertEqual((d["kind"], d["struck"]), ("exposed_and_struck", 1))


def late_job(pieces, deadline_us, begin=0):
    """A late job of H made by hand: pieces are (start, end, category, culprit)."""
    ps = [analyse.Piece(s, e, "running" if c == "own_execution" else "preempted", H, 0, 30, "",
                        (), culprit=who, culprit_prio=20 if who else None, category=c)
          for s, e, c, who in pieces]
    return analyse.Finding("deadline_miss", H, pieces[0][0], pieces[-1][1], 30,
                           detail={"deadline_us": deadline_us, "begin": begin}, pieces=ps)


class PointOfNoReturn(unittest.TestCase):
    def setUp(self):
        self.m = make(SEM_INVERSION)

    def test_lost_when_the_spare_time_runs_out_not_when_the_deadline_passes(self):
        # 2000 us of own work, 10000 us deadline: 8000 us to spare. M is in the way from 1000.
        f = late_job([(0, 1000, "own_execution", None), (1000, 11000, "same_priority", M),
                      (11000, 12000, "own_execution", None)], 10000)
        r = noreturn.point_of_no_return(self.m, f)
        self.assertEqual((r["lost_after_us"], r["before_deadline_us"], r["work_us"]), (9000, 1000, 2000))
        self.assertEqual((r["reason"], r["who_name"], r["held_us"], r["from_the_start"]),
                         ("same_priority", "M", 8000, False))
        self.assertIn("already lost at 9.0 ms", r["sentence"])

    def test_the_thread_in_the_way_at_that_moment_is_named_not_the_one_that_took_longest(self):
        # A takes 7000 us early, M only 2000 us. The deadline is lost during M's turn.
        f = late_job([(0, 7000, "higher_priority", A), (7000, 9000, "same_priority", M),
                      (9000, 11000, "own_execution", None)], 10000)
        r = noreturn.point_of_no_return(self.m, f)
        self.assertEqual((r["lost_after_us"], r["who_name"]), (8000, "M"))

    def test_an_earlier_delay_that_used_up_the_spare_time_is_named_too(self):
        # M takes 7000 us early. The deadline is then lost while H waits for ordinary work.
        f = late_job([(0, 7000, "priority_inversion", M), (7000, 9500, "dependency_work", None),
                      (9500, 11500, "own_execution", None)], 10000)
        r = noreturn.point_of_no_return(self.m, f)
        self.assertEqual((r["lost_after_us"], r["reason"], r["who"]), (8000, "dependency_work", None))
        self.assertEqual((r["before"]["who_name"], r["before"]["us"]), ("M", 7000))
        self.assertIn("Before that, M (priority 20), a less important thread, had already taken 7.0 ms",
                      r["sentence"])

    def test_a_job_with_more_work_than_its_deadline_was_lost_from_the_start(self):
        f = late_job([(0, 14000, "own_execution", None)], 10000)
        r = noreturn.point_of_no_return(self.m, f)
        self.assertTrue(r["from_the_start"])
        self.assertEqual(r["lost_after_us"], 0)
        self.assertIn("before the job began", r["sentence"])

    def test_time_spent_finishing_an_earlier_job_counts_as_waiting(self):
        # released at 0, but the thread works on the previous job until 3000
        f = late_job([(0, 5000, "own_execution", None)], 4000, begin=3000)
        r = noreturn.point_of_no_return(self.m, f)
        self.assertEqual((r["work_us"], r["lost_after_us"], r["reason"]), (2000, 2000, "backlog"))

    def test_the_spare_time_line_starts_at_the_spare_time_and_ends_below_zero(self):
        f = late_job([(0, 1000, "own_execution", None), (1000, 11000, "same_priority", M),
                      (11000, 12000, "own_execution", None)], 10000)
        s = noreturn.point_of_no_return(self.m, f)["series_ms"]
        self.assertEqual((s[0], s[-1]), ((0.0, 8.0), (12.0, -2.0)))
        self.assertIn((9.0, 0.0), s)


class RiskTable(unittest.TestCase):
    def rows(self, events):
        m = make(events)
        causes = [report.describe(m, g) for g in report.group(analyse.analyse(m, analyse.Options()))]
        return risk.rows(m, causes, nearmiss.near_misses(m), [])

    def test_levels(self):
        self.assertEqual([risk._level(v, 3.0, 1.5) for v in (1.0, 1.5, 2.9, 3.0)], [1, 2, 2, 3])

    def test_a_real_inversion_is_listed_as_happening_and_is_not_hidden(self):
        r, = self.rows(SEM_INVERSION)
        self.assertEqual((r["status"], r["hidden"], r["bad"]), ("happening", 1, 3))   # 1090 us where 90 is needed
        self.assertEqual(r["score"], r["bad"] * r["often"] * r["hidden"])

    def test_a_near_miss_is_listed_as_waiting_and_is_as_hidden_as_it_gets(self):
        r, = self.rows(QUIET_SEM)
        self.assertEqual((r["status"], r["hidden"]), ("waiting", 3))
        self.assertEqual(r["colour"], "red" if r["score"] >= 12 else "amber" if r["score"] >= 6 else "yellow")

    def test_a_healthy_trace_has_an_empty_table(self):
        raised = [(t, k, s, 30 if (k == L and 110 <= t < 1201 and s == RUN) else p)
                  for t, k, s, p in QUIET_SEM]
        self.assertEqual(self.rows(raised), [])
        self.assertIn("No timing weakness", risk.text([]))


@unittest.skipUnless(glob.glob(os.path.join(TRACES, "*.jsonl.gz")), "no captured traces")
class RealTraces(unittest.TestCase):
    """Invariants that must hold on every captured trace."""

    def test_quiet_recordings_of_buggy_programs_pass_and_still_show_the_near_miss(self):
        from qla import trace
        paths = sorted(glob.glob(os.path.join(TRACES, "lucky", "*.jsonl.gz")))
        self.assertGreater(len(paths), 0)
        for path in paths:
            m = model.build(trace.load(path))
            self.assertEqual(analyse.analyse(m, analyse.Options()), [], path)
            self.assertEqual(len(nearmiss.near_misses(m)), 1, path)

    def test_programs_protected_by_inheritance_have_no_near_miss(self):
        from qla import trace
        for name in ("w1_sem_inversion_fixed", "w2_msg_chain_fixed", "h3_mutex_none_fixed", "w5_control"):
            m = model.build(trace.load(os.path.join(TRACES, name + ".jsonl.gz")))
            self.assertEqual(nearmiss.near_misses(m), [], name)

    def test_late_jobs_of_real_traces_have_a_point_of_no_return_inside_the_job(self):
        from qla import trace
        for name, start in (("w4_deadline_miss", True), ("w3_same_prio_hog", False)):
            m = model.build(trace.load(os.path.join(TRACES, name + ".jsonl.gz")))
            late = [f for f in analyse.analyse(m, analyse.Options()) if f.kind == "deadline_miss"]
            self.assertGreater(len(late), 0, name)
            for f in late:
                r = noreturn.point_of_no_return(m, f)
                self.assertEqual(r["from_the_start"], start, name)
                self.assertTrue(f.start <= r["lost_at"] <= f.end, name)
                self.assertLessEqual(r["lost_after_us"], f.detail["deadline_us"], name)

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
