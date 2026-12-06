/*
 * scenarios.c - four timing scenarios, each with one planted bug.
 *
 * Each scenario takes a `fixed` flag. With fixed = 0 the planted bug is
 * active; with fixed = 1 the same threads do the same work, but the bug is
 * corrected. The control run (w5_control) runs all four with fixed = 1, so
 * a correct analyser must report nothing for it.
 *
 * All threads are pinned to CPU 0 and use SCHED_FIFO, so the order of events
 * is decided by priority alone and is the same on every run.
 *
 * SPDX-License-Identifier: MIT
 */
#include "scenarios.h"
#include "common.h"

#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/neutrino.h>

#define ROUNDS 5

static uint64_t base_ns;  /* time zero of the current scenario */

/* ======================================================================
 * 1. Semaphore priority inversion
 *
 *   L_logger   prio 10  takes a lock, works 6 ms, releases it
 *   H_control  prio 30  wants the same lock 2 ms later -> must wait for L
 *   M_hog      prio 20  wakes 4 ms in and burns 15 ms of CPU
 *
 * Bug: the lock is a POSIX semaphore. A semaphore has no owner, so the
 * kernel cannot lend L the priority of H. M (20) outranks L (10), so M runs
 * and L sits READY holding the lock; H (30), the most important thread,
 * waits for M, a less important one. That is priority inversion.
 *
 * Fix: use a pthread mutex. QNX mutexes use priority inheritance by
 * default, so while H waits, L runs at 30 and M cannot preempt it.
 * ====================================================================== */
static sem_t inv_sem;
static pthread_mutex_t inv_mutex = PTHREAD_MUTEX_INITIALIZER;
static int inv_fixed;
static const char *inv_names[3] = { "L_logger", "H_control", "M_hog" };

/* Same scenario under other thread names (used by demo_drone.c). */
void name_sem_inversion(const char *low, const char *high, const char *medium)
{
    inv_names[0] = low; inv_names[1] = high; inv_names[2] = medium;
}

static unsigned inv_deadline_us;        /* 0: the high thread does not mark jobs */
void deadline_sem_inversion(unsigned us) { inv_deadline_us = us; }

static void inv_lock(void)   { if (inv_fixed) pthread_mutex_lock(&inv_mutex);   else sem_wait(&inv_sem); }
static void inv_unlock(void) { if (inv_fixed) pthread_mutex_unlock(&inv_mutex); else sem_post(&inv_sem); }

/* H and M time themselves from the moment L really holds the lock, not from
 * the clock alone. In a VM a timer can fire a few ms late; if L's and H's
 * timers fired together, H (higher priority) would take the lock first and
 * the round would not show the bug. Polling with short sleeps keeps this
 * handshake out of the picture: nobody blocks on anybody for it. */
static volatile int inv_taken = -1;     /* last round in which L took the lock */
static volatile uint64_t inv_t_lock;    /* when it did */

static void inv_wait_for_lock_taken(int r, uint64_t offset)
{
    while (inv_taken < r)
        sleep_until_ns(now_ns() + 200000);
    sleep_until_ns(inv_t_lock + offset);
}

static void *inv_low(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100));
        inv_lock();
        inv_t_lock = now_ns();
        inv_taken = r;
        burn_us(6000);                 /* critical section: 6 ms of work */
        inv_unlock();
    }
    return NULL;
}

static void *inv_high(void *arg)
{
    (void)arg;
    if (inv_deadline_us) uev(UEV_TASK_INFO, 100000, (int)inv_deadline_us);
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100) + MS(2));
        inv_wait_for_lock_taken(r, MS(2));
        if (inv_deadline_us) uev(UEV_JOB_BEGIN, r, 0);      /* the job is released now */
        uev(UEV_WAIT_BEGIN, r, inv_fixed ? WAIT_MUTEX : WAIT_SEM);
        uint64_t t0 = now_ns();
        inv_lock();
        uint64_t waited = now_ns() - t0;
        uev(UEV_WAIT_END, r, (int)(waited / 1000));
        burn_us(200);
        inv_unlock();
        if (inv_deadline_us) {
            burn_us(3000);                                  /* the job's own work */
            uev(UEV_JOB_END, r, (int)((now_ns() - t0) / 1000));
        }
    }
    return NULL;
}

static void *inv_medium(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100) + MS(4) + hog_shift_ns);
        inv_wait_for_lock_taken(r, MS(4) + hog_shift_ns);
        uev(UEV_INJECT, r, SCEN_SEM_INVERSION);
        burn_us(15000);                /* 15 ms of unrelated CPU work */
    }
    return NULL;
}

void run_sem_inversion(int fixed)
{
    inv_fixed = fixed;
    sem_init(&inv_sem, 0, 1);
    inv_taken = -1;
    base_ns = now_ns() + MS(20);
    pthread_t t[3];
    t[0] = spawn(inv_low,    NULL, inv_names[0], 10);
    t[1] = spawn(inv_high,   NULL, inv_names[1], 30);
    t[2] = spawn(inv_medium, NULL, inv_names[2], 20);
    for (int i = 0; i < 3; i++) pthread_join(t[i], NULL);
    sem_destroy(&inv_sem);
}

/* ======================================================================
 * 2. MsgSend chain with priority float disabled
 *
 *   H_client  prio 30  MsgSend -> srvA
 *   srvA      prio 10  receives (floats up to 30), forwards with MsgSend -> srvB
 *   srvB      prio 10  receives, does 4 ms of work, replies
 *   M_hog     prio 20  wakes 2 ms in and burns 15 ms
 *
 * Normally a QNX server thread "floats" to the priority of the client whose
 * message it is handling, so srvB would run at 30 and M could not touch it.
 *
 * Bug: srvB's channel is created with _NTO_CHF_FIXED_PRIORITY, which turns
 * priority float off. srvB keeps running at 10 while serving a request that
 * a priority-30 client is waiting on, so M (20) preempts it. H waits on
 * srvA, which waits on srvB, which waits for the CPU that M is using.
 *
 * Fix: create srvB's channel without _NTO_CHF_FIXED_PRIORITY.
 * ====================================================================== */
static int chA, chB;

static void *srv_b(void *arg)
{
    (void)arg;
    for (;;) {
        int msg;
        rcvid_t rcvid = MsgReceive(chB, &msg, sizeof msg, NULL);
        if (rcvid <= 0) continue;
        if (msg >= 0) burn_us(4000);   /* the actual service: 4 ms */
        MsgReply(rcvid, 0, NULL, 0);
        if (msg < 0) break;
    }
    return NULL;
}

static void *srv_a(void *arg)
{
    (void)arg;
    int coidB = ConnectAttach(0, 0, chB, _NTO_SIDE_CHANNEL, 0);
    for (;;) {
        int msg;
        rcvid_t rcvid = MsgReceive(chA, &msg, sizeof msg, NULL);
        if (rcvid <= 0) continue;
        burn_us(100);                  /* a little parsing */
        MsgSend(coidB, &msg, sizeof msg, NULL, 0);
        MsgReply(rcvid, 0, NULL, 0);
        if (msg < 0) break;
    }
    ConnectDetach(coidB);
    return NULL;
}

static void *chain_client(void *arg)
{
    (void)arg;
    int coidA = ConnectAttach(0, 0, chA, _NTO_SIDE_CHANNEL, 0);
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100));
        int msg = r;
        uev(UEV_WAIT_BEGIN, r, WAIT_MSG);
        uint64_t t0 = now_ns();
        MsgSend(coidA, &msg, sizeof msg, NULL, 0);
        uev(UEV_WAIT_END, r, (int)((now_ns() - t0) / 1000));
    }
    int quit = -1;
    MsgSend(coidA, &quit, sizeof quit, NULL, 0);
    ConnectDetach(coidA);
    return NULL;
}

static void *chain_hog(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100) + MS(2) + hog_shift_ns);
        uev(UEV_INJECT, r, SCEN_MSG_CHAIN);
        burn_us(15000);
    }
    return NULL;
}

void run_msg_chain(int fixed)
{
    chA = ChannelCreate(0);
    chB = ChannelCreate(fixed ? 0 : _NTO_CHF_FIXED_PRIORITY);  /* PLANTED BUG when !fixed */
    if (chA == -1 || chB == -1) { perror("ChannelCreate"); exit(1); }
    base_ns = now_ns() + MS(20);
    pthread_t t[4];
    t[0] = spawn(srv_b,        NULL, "srvB",     10);
    t[1] = spawn(srv_a,        NULL, "srvA",     10);
    t[2] = spawn(chain_client, NULL, "H_client", 30);
    t[3] = spawn(chain_hog,    NULL, "M_hog",    20);
    for (int i = 0; i < 4; i++) pthread_join(t[i], NULL);
    ChannelDestroy(chA);
    ChannelDestroy(chB);
}

/* ======================================================================
 * 3. Same-priority CPU hog
 *
 *   sensor   prio 20  every 5 ms: 0.5 ms of work, deadline 5 ms
 *   batch    prio 20  every 400 ms: 25 ms of work without blocking
 *
 * Bug: both threads are SCHED_FIFO at the same priority. Under FIFO a
 * running thread keeps the CPU until it blocks, and an equal-priority
 * thread cannot preempt it. During each 25 ms burst the sensor just sits
 * READY and misses about five deadlines.
 *
 * Fix: run the batch job at a lower priority (15) than the sensor.
 * ====================================================================== */
#define SENSOR_PERIOD_US 5000
#define SENSOR_JOBS      400

static void *sensor(void *arg)
{
    (void)arg;
    uev(UEV_TASK_INFO, SENSOR_PERIOD_US, SENSOR_PERIOD_US);
    for (int j = 0; j < SENSOR_JOBS; j++) {
        uint64_t rel = base_ns + (uint64_t)j * US(SENSOR_PERIOD_US);
        sleep_until_ns(rel);
        uev(UEV_JOB_BEGIN, j, (int)((now_ns() - rel) / 1000));
        burn_us(500);
        uev(UEV_JOB_END, j, (int)((now_ns() - rel) / 1000));
    }
    return NULL;
}

static void *batch(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(400) + US(2500));
        uev(UEV_INJECT, r, SCEN_SAME_PRIO_HOG);
        burn_us(25000);
    }
    return NULL;
}

void run_same_prio_hog(int fixed)
{
    base_ns = now_ns() + MS(20);
    pthread_t t[2];
    t[0] = spawn(sensor, NULL, "sensor", 20);
    t[1] = spawn(batch,  NULL, "batch",  fixed ? 15 : 20);  /* PLANTED BUG when !fixed */
    for (int i = 0; i < 2; i++) pthread_join(t[i], NULL);
}

/* ======================================================================
 * 4. Missed periodic deadline (the task overruns on its own)
 *
 *   ctrl_loop  prio 25  every 10 ms, deadline 10 ms, normally 2 ms of work
 *   bg_stats   prio 8   background work whenever the CPU is free
 *
 * Bug: every 40th job hits a slow path that takes 14 ms, longer than the
 * period. Nothing else is to blame: ctrl_loop is the highest-priority
 * thread on the CPU and is never preempted or blocked. A good analyser must
 * say "the job itself ran too long" and must NOT blame bg_stats.
 *
 * Fix: the slow path is removed (every job does 2 ms).
 * ====================================================================== */
#define CTRL_PERIOD_US 10000
#define CTRL_JOBS      200

static volatile int bg_stop;

static void *ctrl_loop(void *arg)
{
    int fixed = *(int *)arg;
    uev(UEV_TASK_INFO, CTRL_PERIOD_US, CTRL_PERIOD_US);
    for (int j = 0; j < CTRL_JOBS; j++) {
        uint64_t rel = base_ns + (uint64_t)j * US(CTRL_PERIOD_US);
        sleep_until_ns(rel);
        uev(UEV_JOB_BEGIN, j, (int)((now_ns() - rel) / 1000));
        int slow = !fixed && (j % 40 == 39);       /* PLANTED BUG */
        if (slow) uev(UEV_INJECT, j, SCEN_DEADLINE_MISS);
        burn_us(slow ? 14000 : 2000);
        uev(UEV_JOB_END, j, (int)((now_ns() - rel) / 1000));
    }
    bg_stop = 1;
    return NULL;
}

static void *bg_stats(void *arg)
{
    (void)arg;
    while (!bg_stop) burn_us(1000);
    return NULL;
}

void run_deadline_miss(int fixed)
{
    static int f;
    f = fixed;
    bg_stop = 0;
    base_ns = now_ns() + MS(20);
    pthread_t t[2];
    t[0] = spawn(ctrl_loop, &f,   "ctrl_loop", 25);
    t[1] = spawn(bg_stats,  NULL, "bg_stats",  8);
    for (int i = 0; i < 2; i++) pthread_join(t[i], NULL);
}
