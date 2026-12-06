/*
 * common.h - shared helpers for the planted-bug workloads.
 *
 * Every workload pins its threads to CPU 0, so that "who runs next" is
 * decided by priority alone. That makes each planted bug happen the same
 * way on every run, which is what lets us check the analyser's answers.
 *
 * SPDX-License-Identifier: MIT
 */
#ifndef QLA_COMMON_H
#define QLA_COMMON_H

#include <stdint.h>
#include <pthread.h>

/*
 * User trace events (class _NTO_TRACE_USER), written with TraceEvent().
 * Each carries two 32-bit integers (a, b). These are the "ground truth"
 * markers: the analyser uses JOB_* to know when a job should have finished,
 * and we use WAIT_* and INJECT to check the analyser's answers.
 */
enum {
    UEV_SCENARIO_BEGIN = 1,  /* a = scenario id, b = 0                         */
    UEV_SCENARIO_END   = 2,  /* a = scenario id, b = 0                         */
    UEV_TASK_INFO      = 5,  /* a = period_us, b = deadline_us (per thread)    */
    UEV_JOB_BEGIN      = 10, /* a = job number, b = release lateness in us     */
    UEV_JOB_END        = 11, /* a = job number, b = response time in us
                                (measured from the job's planned release)      */
    UEV_WAIT_BEGIN     = 20, /* a = round, b = wait kind (see WAIT_*)          */
    UEV_WAIT_END       = 21, /* a = round, b = measured wait in us             */
    UEV_INJECT         = 30, /* a = round, b = bug id: "the bug fires now"     */
};

enum { WAIT_SEM = 1, WAIT_MUTEX = 2, WAIT_MSG = 3 };

enum {
    SCEN_SEM_INVERSION = 1,
    SCEN_MSG_CHAIN     = 2,
    SCEN_SAME_PRIO_HOG = 3,
    SCEN_DEADLINE_MISS = 4,
    SCEN_CONTROL       = 5,
};

/* Write one user trace event. */
void uev(int code, int a, int b);

/* Nanoseconds on CLOCK_MONOTONIC. */
uint64_t now_ns(void);

/* Sleep until an absolute CLOCK_MONOTONIC time in ns. */
void sleep_until_ns(uint64_t t);

/* Read the cycle-counter rate so burn_us() can measure CPU time. */
void calibrate_burn(void);

/*
 * Do `us` microseconds' worth of CPU work. If the thread is preempted
 * part-way, the work still has to be finished later, just like real code.
 */
void burn_us(unsigned us);

/* Pin the calling thread to CPU 0. */
void pin_cpu0(void);

/* Start a SCHED_FIFO thread at a fixed priority, pinned to CPU 0, with a name. */
pthread_t spawn(void *(*fn)(void *), void *arg, const char *name, int prio);

/* Give the calling thread a name and a SCHED_FIFO priority. */
void set_self(const char *name, int prio);

/*
 * "Lucky" runs. A program whose name ends in _lucky is the buggy program with
 * one change: the thread that triggers the bug (the hog) does its work 40 ms
 * later in every round, when nobody is waiting. The bug is still in the code,
 * it just does not happen. hog_shift_ns is 40 ms in a lucky run, 0 otherwise.
 * These runs are the input of the near-miss detector (analyser/qla/nearmiss.py).
 */
extern uint64_t hog_shift_ns;

/* Start-of-run helper: pin main, set its priority, calibrate. */
void scenario_init(const char *name, int scenario);
void scenario_done(int scenario);

#define MS(x) ((uint64_t)(x) * 1000000ull)
#define US(x) ((uint64_t)(x) * 1000ull)

#endif
