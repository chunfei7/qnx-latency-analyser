/*
 * qla_provoke - make a near miss happen on purpose.
 *
 * The near-miss detector (analyser/qla/nearmiss.py) reads a recording in which
 * nothing went wrong and says, for example:
 *
 *     "motor_control (priority 30) waits for flight_recorder, which runs at
 *      priority 10. Any thread with a priority from 11 to 29 that gets busy
 *      for 5 ms at that moment makes motor_control wait 5 ms longer."
 *
 * This program is that thread. It starts the program under test, watches the
 * threads the detector named, and each time the important thread is waiting
 * while the low one is working, it burns CPU for the given time at the given
 * priority. Record that run and the analyser shows how long the important
 * thread really waited. The prediction was made before this program ran.
 *
 *   qla_provoke -w TID:STATE [-w TID:STATE ...] -l TID -p PRIO -b MICROSECONDS
 *               [-c CPU[,CPU...]] -- program [args]
 *
 *   -w  a thread that must be blocked in this state (17 = on a semaphore,
 *       13 = on a mutex, 14 = on a condition variable, 6 = waiting for a
 *       reply, 8 = in mq_receive). Give one -w for each link of the chain.
 *   -l  the low-priority thread at the end of the chain. It must be ready or
 *       running: that is the moment a busy thread hurts.
 *   -p  the priority to be busy at        -b  for how long each time
 *   -c  the CPUs to be busy on (default 0): every CPU the low thread may use
 *
 * It is busy once per wait, then waits for the watched thread to move on.
 * It reads thread states with the /proc devctl DCMD_PROC_TIDSTATUS, once per
 * clock tick, so it needs a wait that lasts longer than about 2 ms.
 *
 * SPDX-License-Identifier: MIT
 */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <semaphore.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <devctl.h>
#include <sys/neutrino.h>
#include <sys/procfs.h>
#include <sys/states.h>
#include <sys/syspage.h>
#include <sys/trace.h>
#include <sys/wait.h>

#define MAX_WATCH 8
#define MAX_CPUS  8
#define UEV_PROVOKED 40           /* user trace event: a = how many so far, b = burst in us */

static struct { int tid, state; } watch[MAX_WATCH];
static int n_watch, low_tid = -1, prio = -1, n_cpus;
static unsigned burst_us;
static int cpus[MAX_CPUS];
static sem_t go[MAX_CPUS], done[MAX_CPUS];
static uint64_t cycles_per_sec;

/* The same "use this much CPU time" loop as workloads/common.c. */
static void burn_us(unsigned us)
{
    const uint64_t need = (uint64_t)us * cycles_per_sec / 1000000ull;
    const uint64_t gap = 20ull * cycles_per_sec / 1000000ull;
    uint64_t did = 0, last = ClockCycles();
    while (did < need) {
        uint64_t now = ClockCycles(), d = now - last;
        last = now;
        if (d < gap) did += d;
    }
}

static void pin(int cpu)
{
    if (ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)(1u << cpu)) == -1)
        perror("ThreadCtl(RUNMASK)");
}

/* One extra busy thread for every CPU after the first. */
static void *helper(void *arg)
{
    int i = (int)(intptr_t)arg;
    char name[32];
    snprintf(name, sizeof name, "busy_cpu%d", cpus[i]);
    pthread_setname_np(pthread_self(), name);
    pin(cpus[i]);
    for (;;) {
        sem_wait(&go[i]);
        burn_us(burst_us);
        sem_post(&done[i]);
    }
    return NULL;
}

static int state_of(int fd, int tid)
{
    procfs_status st;
    memset(&st, 0, sizeof st);
    st.tid = tid;
    if (devctl(fd, DCMD_PROC_TIDSTATUS, &st, sizeof st, NULL) != EOK || st.tid != tid)
        return -1;
    return st.state;
}

/* Is the window open? Every watched thread blocked as named, the low one runnable. */
static int window_open(int fd)
{
    for (int i = 0; i < n_watch; i++)
        if (state_of(fd, watch[i].tid) != watch[i].state)
            return 0;
    int s = state_of(fd, low_tid);
    return s == STATE_READY || s == STATE_RUNNING;
}

static void usage(void)
{
    fprintf(stderr, "usage: qla_provoke -w TID:STATE [-w ...] -l TID -p PRIO -b US [-c CPU,...] -- program [args]\n");
    exit(2);
}

int main(int argc, char **argv)
{
    int opt;
    while ((opt = getopt(argc, argv, "w:l:p:b:c:")) != -1) {
        switch (opt) {
        case 'w':
            if (n_watch == MAX_WATCH || sscanf(optarg, "%d:%d", &watch[n_watch].tid, &watch[n_watch].state) != 2)
                usage();
            n_watch++;
            break;
        case 'l': low_tid = atoi(optarg); break;
        case 'p': prio = atoi(optarg); break;
        case 'b': burst_us = (unsigned)atoi(optarg); break;
        case 'c':
            for (char *t = strtok(optarg, ","); t && n_cpus < MAX_CPUS; t = strtok(NULL, ","))
                cpus[n_cpus++] = atoi(t);
            break;
        default: usage();
        }
    }
    if (!n_watch || low_tid < 0 || prio < 1 || !burst_us || optind >= argc)
        usage();
    if (!n_cpus)
        cpus[n_cpus++] = 0;
    cycles_per_sec = SYSPAGE_ENTRY(qtime)->cycles_per_sec;

    /* Become the busy thread: the given priority, FIFO, on the first CPU. */
    struct sched_param sp = { .sched_priority = prio };
    pthread_setname_np(pthread_self(), "busy");
    pin(cpus[0]);
    if (pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp) != 0) {
        fprintf(stderr, "qla_provoke: cannot run at priority %d\n", prio);
        return 1;
    }
    for (int i = 1; i < n_cpus; i++) {
        pthread_attr_t at;
        pthread_t t;
        sem_init(&go[i], 0, 0);
        sem_init(&done[i], 0, 0);
        pthread_attr_init(&at);
        pthread_attr_setinheritsched(&at, PTHREAD_EXPLICIT_SCHED);
        pthread_attr_setschedpolicy(&at, SCHED_FIFO);
        pthread_attr_setschedparam(&at, &sp);
        if (pthread_create(&t, &at, helper, (void *)(intptr_t)i) != 0) {
            fprintf(stderr, "qla_provoke: cannot start a thread for CPU %d\n", cpus[i]);
            return 1;
        }
    }

    /* Start the program under test. It keeps its own priorities. */
    pid_t pid;
    extern char **environ;
    int rc = posix_spawnp(&pid, argv[optind], NULL, NULL, &argv[optind], environ);
    if (rc != 0) {
        fprintf(stderr, "qla_provoke: cannot start %s: %s\n", argv[optind], strerror(rc));
        return 1;
    }
    char path[64];
    snprintf(path, sizeof path, "/proc/%d/ctl", (int)pid);
    int fd = open(path, O_RDONLY);
    if (fd == -1) {
        snprintf(path, sizeof path, "/proc/%d/as", (int)pid);
        fd = open(path, O_RDONLY);
    }
    if (fd == -1) {
        fprintf(stderr, "qla_provoke: cannot open /proc/%d: %s\n", (int)pid, strerror(errno));
        return 1;
    }

    const struct timespec tick = { 0, 500000 };       /* wakes on the next clock tick */
    /* After being busy, keep still for a while: looking at the thread states
     * costs a little CPU each time, and at our priority that would also hold
     * up the low thread and make the wait longer than the time asked for. */
    const struct timespec rest = { 0, 20000000 };
    int fired = 0, armed = 1, status;
    while (waitpid(pid, &status, WNOHANG) == 0) {
        int open_now = window_open(fd);
        if (open_now && armed) {
            fired++;
            armed = 0;
            TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, UEV_PROVOKED, fired, (int)burst_us);
            for (int i = 1; i < n_cpus; i++) sem_post(&go[i]);
            burn_us(burst_us);
            for (int i = 1; i < n_cpus; i++) sem_wait(&done[i]);
            nanosleep(&rest, NULL);
        } else if (!open_now) {
            armed = 1;                                 /* that wait is over: ready for the next */
        }
        nanosleep(&tick, NULL);
    }
    fprintf(stderr, "qla_provoke: was busy for %u us at priority %d, %d time%s\n",
            burst_us, prio, fired, fired == 1 ? "" : "s");
    return 0;
}
