/*
 * common.c - shared helpers for the planted-bug workloads.
 * SPDX-License-Identifier: MIT
 */
#include "common.h"

#include <errno.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/neutrino.h>
#include <sys/trace.h>
#include <sys/syspage.h>
#include <sys/procmgr.h>

static uint64_t cycles_per_sec;
uint64_t hog_shift_ns;
extern char *__progname;

void uev(int code, int a, int b)
{
    TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, code, a, b);
}

uint64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

void sleep_until_ns(uint64_t t)
{
    struct timespec ts = { .tv_sec = (time_t)(t / 1000000000ull),
                           .tv_nsec = (long)(t % 1000000000ull) };
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR) {
    }
}

void calibrate_burn(void)
{
    cycles_per_sec = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
}

/*
 * Spin until this thread has had `us` microseconds of CPU time.
 * We read the cycle counter in a tight loop; a jump bigger than 20 us
 * means another thread ran in between (we were preempted), so that gap
 * is not counted as our own work. This keeps "4 ms of work" meaning
 * 4 ms of CPU time, however often the thread is interrupted.
 */
void burn_us(unsigned us)
{
    const uint64_t need = (uint64_t)us * cycles_per_sec / 1000000ull;
    const uint64_t gap = 20ull * cycles_per_sec / 1000000ull;
    uint64_t done = 0, last = ClockCycles();
    while (done < need) {
        uint64_t now = ClockCycles();
        uint64_t d = now - last;
        last = now;
        if (d < gap) {
            done += d;
        }
    }
}

void pin_cpu0(void)
{
    if (ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)0x1) == -1) {
        perror("ThreadCtl(RUNMASK)");
        exit(1);
    }
}

void set_self(const char *name, int prio)
{
    struct sched_param sp = { .sched_priority = prio };
    int rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    if (rc != 0) {
        fprintf(stderr, "pthread_setschedparam(%d): %s\n", prio, strerror(rc));
        exit(1);
    }
    pthread_setname_np(pthread_self(), name);
}

struct start {
    void *(*fn)(void *);
    void *arg;
    char name[32];
};

static void *trampoline(void *p)
{
    struct start s = *(struct start *)p;
    free(p);
    pin_cpu0();
    pthread_setname_np(pthread_self(), s.name);
    return s.fn(s.arg);
}

pthread_t spawn(void *(*fn)(void *), void *arg, const char *name, int prio)
{
    pthread_attr_t at;
    struct sched_param sp = { .sched_priority = prio };
    pthread_t t;
    struct start *s = malloc(sizeof *s);

    s->fn = fn;
    s->arg = arg;
    snprintf(s->name, sizeof s->name, "%s", name);

    pthread_attr_init(&at);
    pthread_attr_setinheritsched(&at, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&at, SCHED_FIFO);
    pthread_attr_setschedparam(&at, &sp);
    int rc = pthread_create(&t, &at, trampoline, s);
    if (rc != 0) {
        fprintf(stderr, "pthread_create(%s): %s\n", name, strerror(rc));
        exit(1);
    }
    pthread_attr_destroy(&at);
    return t;
}

void scenario_init(const char *name, int scenario)
{
    /* QNX can let timers fire a little late (timer "tolerance") to save
     * power. Our scenarios need threads to wake in a known order, so make
     * sure the tolerance is zero: every sleep ends on the first tick. */
    uint64_t zero = 0, old = 0;
    size_t len = strlen(__progname);
    if (len > 6 && strcmp(__progname + len - 6, "_lucky") == 0)
        hog_shift_ns = MS(40);
    procmgr_timer_tolerance(0, NULL, &old);
    if (procmgr_timer_tolerance(0, &zero, NULL) == -1) perror("procmgr_timer_tolerance");
    struct _clockperiod cp;
    ClockPeriod(CLOCK_REALTIME, NULL, &cp, 0);
    fprintf(stderr, "%s: tick %lu ns, default timer tolerance was %llu ns\n",
            name, (unsigned long)cp.nsec, (unsigned long long)old);
    pin_cpu0();
    set_self(name, 60);
    calibrate_burn();
    uev(UEV_SCENARIO_BEGIN, scenario, 0);
}

void scenario_done(int scenario)
{
    uev(UEV_SCENARIO_END, scenario, 0);
}
