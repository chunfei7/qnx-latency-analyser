/*
 * heldout.c - six extra scenarios the analyser was NOT developed against.
 *
 * The five w* workloads were written together with the analyser, so passing
 * them only shows the analyser handles the cases its author thought of.
 * These scenarios were written afterwards, to look for cases where its
 * rules give the wrong answer. Three contain a real problem it should find;
 * three are healthy and it should stay quiet.
 *
 * One binary; the scenario is chosen by the program name (see Makefile).
 *
 *   h1_timeout    healthy: a wait that ends by TIMEOUT, not by another thread
 *   h2_condvar    a high-priority thread waits (condvar) for data from a
 *                 low-priority producer that gets preempted
 *   h3_mutex_none real inversion through a mutex with inheritance turned off
 *   h4_smp        real semaphore inversion with threads free to use both CPUs
 *   h5_rr         healthy: two equal threads sharing the CPU round-robin
 *   h6_mixed      real inversion through a message AND a semaphore in a row
 *
 * SPDX-License-Identifier: MIT
 */
#include "common.h"

#include <errno.h>
#include <libgen.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/neutrino.h>

#define ROUNDS 5

static uint64_t base_ns;

struct st { void *(*fn)(void *); void *arg; char name[32]; int pin; };

static void *tramp(void *p)
{
    struct st s = *(struct st *)p;
    free(p);
    if (s.pin) pin_cpu0();
    pthread_setname_np(pthread_self(), s.name);
    return s.fn(s.arg);
}

static pthread_t spawn_ex(void *(*fn)(void *), void *arg, const char *name,
                          int prio, int policy, int pin)
{
    pthread_attr_t at;
    struct sched_param sp = { .sched_priority = prio };
    pthread_t t;
    struct st *s = malloc(sizeof *s);
    s->fn = fn; s->arg = arg; s->pin = pin;
    snprintf(s->name, sizeof s->name, "%s", name);
    pthread_attr_init(&at);
    pthread_attr_setinheritsched(&at, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&at, policy);
    pthread_attr_setschedparam(&at, &sp);
    int rc = pthread_create(&t, &at, tramp, s);
    if (rc != 0) { fprintf(stderr, "pthread_create(%s): %s\n", name, strerror(rc)); exit(1); }
    pthread_attr_destroy(&at);
    return t;
}

/* "L really holds the lock" handshake, as in scenarios.c */
static volatile int taken = -1;
static volatile uint64_t t_lock;

static void wait_taken(int r, uint64_t offset)
{
    while (taken < r)
        sleep_until_ns(now_ns() + 200000);
    sleep_until_ns(t_lock + offset);
}

/* ---------------------------------------------------------------------
 * h1_timeout (healthy)
 *   V_waiter  prio 30  waits 8 ms on a semaphore nobody ever posts; the wait
 *                      ends by timeout. That is V's own choice, nobody's fault.
 *   B_worker  prio 10  background work the whole time
 *   M_task    prio 20  4 ms of work in the middle of each wait
 * Nobody V depends on is delayed, so there is nothing to report.
 * --------------------------------------------------------------------- */
static sem_t never;
static volatile int stop;

static void *h1_victim(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100));
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 8000000;
        if (ts.tv_nsec >= 1000000000) { ts.tv_nsec -= 1000000000; ts.tv_sec++; }
        uev(UEV_WAIT_BEGIN, r, WAIT_SEM);
        uint64_t t0 = now_ns();
        sem_timedwait(&never, &ts);
        uev(UEV_WAIT_END, r, (int)((now_ns() - t0) / 1000));
    }
    stop = 1;
    return NULL;
}

static void *bg_worker(void *arg)
{
    (void)arg;
    while (!stop) burn_us(1000);
    return NULL;
}

static void *h1_mid(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100) + MS(2));
        burn_us(4000);
    }
    return NULL;
}

static void run_timeout(void)
{
    sem_init(&never, 0, 0);
    stop = 0;
    base_ns = now_ns() + MS(20);
    pthread_t t[3];
    t[0] = spawn_ex(h1_victim, NULL, "V_waiter", 30, SCHED_FIFO, 1);
    t[1] = spawn_ex(bg_worker, NULL, "B_worker", 10, SCHED_FIFO, 1);
    t[2] = spawn_ex(h1_mid,    NULL, "M_task",   20, SCHED_FIFO, 1);
    for (int i = 0; i < 3; i++) pthread_join(t[i], NULL);
}

/* ---------------------------------------------------------------------
 * h2_condvar
 *   H_consumer  prio 30  waits on a condition variable for the next result
 *   L_producer  prio 10  6 ms of work, then signals
 *   M_hog       prio 20  wakes 2 ms in and burns 15 ms
 * H really is held up by M through L, but no lock is misused: the design
 * itself puts a high-priority thread behind a low-priority producer. The
 * fix is to raise the producer, not to change the lock type.
 * --------------------------------------------------------------------- */
static pthread_mutex_t cv_m = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv_c = PTHREAD_COND_INITIALIZER;
static int cv_ready;

static void *h2_consumer(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100));
        uev(UEV_WAIT_BEGIN, r, WAIT_MUTEX);
        uint64_t t0 = now_ns();
        pthread_mutex_lock(&cv_m);
        while (!cv_ready) pthread_cond_wait(&cv_c, &cv_m);
        cv_ready = 0;
        pthread_mutex_unlock(&cv_m);
        uev(UEV_WAIT_END, r, (int)((now_ns() - t0) / 1000));
    }
    return NULL;
}

static void *h2_producer(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100));
        burn_us(6000);
        pthread_mutex_lock(&cv_m);
        cv_ready = 1;
        pthread_cond_signal(&cv_c);
        pthread_mutex_unlock(&cv_m);
    }
    return NULL;
}

static void *hog_at_2ms(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100) + MS(2));
        uev(UEV_INJECT, r, 0);
        burn_us(15000);
    }
    return NULL;
}

static void run_condvar(void)
{
    base_ns = now_ns() + MS(20);
    pthread_t t[3];
    t[0] = spawn_ex(h2_consumer, NULL, "H_consumer", 30, SCHED_FIFO, 1);
    t[1] = spawn_ex(h2_producer, NULL, "L_producer", 10, SCHED_FIFO, 1);
    t[2] = spawn_ex(hog_at_2ms,  NULL, "M_hog",      20, SCHED_FIFO, 1);
    for (int i = 0; i < 3; i++) pthread_join(t[i], NULL);
}

/* ---------------------------------------------------------------------
 * h3_mutex_none / h4_smp: the classic L-H-M inversion again, but
 *   h3: through a pthread mutex created with PTHREAD_PRIO_NONE
 *       (priority inheritance switched off), all on CPU 0
 *   h4: through a semaphore, threads NOT pinned, and one hog per CPU so
 *       that L cannot escape to the other processor
 * --------------------------------------------------------------------- */
static pthread_mutex_t lk_mutex;
static sem_t lk_sem;
static int lk_is_sem;

static void lk_lock(void)   { if (lk_is_sem) sem_wait(&lk_sem); else pthread_mutex_lock(&lk_mutex); }
static void lk_unlock(void) { if (lk_is_sem) sem_post(&lk_sem); else pthread_mutex_unlock(&lk_mutex); }

static void *lk_low(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100));
        lk_lock();
        t_lock = now_ns();
        taken = r;
        burn_us(6000);
        lk_unlock();
    }
    return NULL;
}

static void *lk_high(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100) + MS(2));
        wait_taken(r, MS(2));
        uev(UEV_WAIT_BEGIN, r, lk_is_sem ? WAIT_SEM : WAIT_MUTEX);
        uint64_t t0 = now_ns();
        lk_lock();
        uev(UEV_WAIT_END, r, (int)((now_ns() - t0) / 1000));
        burn_us(200);
        lk_unlock();
    }
    return NULL;
}

static void *lk_hog(void *arg)
{
    int first = (arg == NULL);
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100) + MS(4));
        wait_taken(r, MS(4));
        if (first) uev(UEV_INJECT, r, 0);
        burn_us(15000);
    }
    return NULL;
}

static void run_lock(int smp)
{
    pthread_mutexattr_t ma;
    pthread_mutexattr_init(&ma);
    int rc = pthread_mutexattr_setprotocol(&ma, PTHREAD_PRIO_NONE);
    if (rc != 0) { fprintf(stderr, "setprotocol(PRIO_NONE): %s\n", strerror(rc)); exit(1); }
    pthread_mutex_init(&lk_mutex, &ma);
    sem_init(&lk_sem, 0, 1);
    lk_is_sem = smp;
    taken = -1;
    base_ns = now_ns() + MS(20);
    pthread_t t[4];
    int n = 0, pin = !smp;
    t[n++] = spawn_ex(lk_low,  NULL, "L_logger",  10, SCHED_FIFO, pin);
    t[n++] = spawn_ex(lk_high, NULL, "H_control", 30, SCHED_FIFO, pin);
    t[n++] = spawn_ex(lk_hog,  NULL, "M_hog",     20, SCHED_FIFO, pin);
    if (smp)
        t[n++] = spawn_ex(lk_hog, (void *)1, "M_hog2", 20, SCHED_FIFO, pin);
    for (int i = 0; i < n; i++) pthread_join(t[i], NULL);
}

/* ---------------------------------------------------------------------
 * h5_rr (healthy)
 *   rr_a, rr_b  prio 20, SCHED_RR, each needs 40 ms of CPU at the same time
 * Round-robin shares the CPU between equal threads in time slices. Each one
 * waits a slice at a time, by design. Nothing is starved.
 * --------------------------------------------------------------------- */
static void *rr_worker(void *arg)
{
    (void)arg;
    for (int r = 0; r < 3; r++) {
        sleep_until_ns(base_ns + r * MS(150));
        burn_us(40000);
    }
    return NULL;
}

static void run_rr(void)
{
    base_ns = now_ns() + MS(20);
    pthread_t t[2];
    t[0] = spawn_ex(rr_worker, NULL, "rr_a", 20, SCHED_RR, 1);
    t[1] = spawn_ex(rr_worker, NULL, "rr_b", 20, SCHED_RR, 1);
    for (int i = 0; i < 2; i++) pthread_join(t[i], NULL);
}

/* ---------------------------------------------------------------------
 * h6_mixed
 *   H_client  prio 30  MsgSend -> server
 *   server    prio 10  floats to 30 (normal channel), then needs a lock
 *   L_logger  prio 10  already holds that lock (a semaphore), 6 ms of work
 *   M_hog     prio 20  wakes 4 ms in and burns 15 ms
 * Chain: H waits for the server's reply, the server waits for the
 * semaphore, L holds it and is kept off the CPU by M.
 * --------------------------------------------------------------------- */
static int mx_ch;

static void *mx_server(void *arg)
{
    (void)arg;
    for (;;) {
        int msg;
        rcvid_t rcvid = MsgReceive(mx_ch, &msg, sizeof msg, NULL);
        if (rcvid <= 0) continue;
        if (msg >= 0) {
            sem_wait(&lk_sem);
            burn_us(200);
            sem_post(&lk_sem);
        }
        MsgReply(rcvid, 0, NULL, 0);
        if (msg < 0) break;
    }
    return NULL;
}

static void *mx_client(void *arg)
{
    (void)arg;
    int coid = ConnectAttach(0, 0, mx_ch, _NTO_SIDE_CHANNEL, 0);
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100) + MS(2));
        wait_taken(r, MS(2));
        int msg = r;
        uev(UEV_WAIT_BEGIN, r, WAIT_MSG);
        uint64_t t0 = now_ns();
        MsgSend(coid, &msg, sizeof msg, NULL, 0);
        uev(UEV_WAIT_END, r, (int)((now_ns() - t0) / 1000));
    }
    int quit = -1;
    MsgSend(coid, &quit, sizeof quit, NULL, 0);
    ConnectDetach(coid);
    return NULL;
}

static void run_mixed(void)
{
    mx_ch = ChannelCreate(0);
    if (mx_ch == -1) { perror("ChannelCreate"); exit(1); }
    sem_init(&lk_sem, 0, 1);
    lk_is_sem = 1;
    taken = -1;
    base_ns = now_ns() + MS(20);
    pthread_t t[4];
    t[0] = spawn_ex(mx_server, NULL, "server",   10, SCHED_FIFO, 1);
    t[1] = spawn_ex(lk_low,    NULL, "L_logger", 10, SCHED_FIFO, 1);
    t[2] = spawn_ex(mx_client, NULL, "H_client", 30, SCHED_FIFO, 1);
    t[3] = spawn_ex(lk_hog,    NULL, "M_hog",    20, SCHED_FIFO, 1);
    for (int i = 0; i < 4; i++) pthread_join(t[i], NULL);
    ChannelDestroy(mx_ch);
}

int main(int argc, char **argv)
{
    (void)argc;
    const char *n = basename(argv[0]);
    scenario_init("main", 100);
    if      (!strcmp(n, "h1_timeout"))    run_timeout();
    else if (!strcmp(n, "h2_condvar"))    run_condvar();
    else if (!strcmp(n, "h3_mutex_none")) run_lock(0);
    else if (!strcmp(n, "h4_smp"))        run_lock(1);
    else if (!strcmp(n, "h5_rr"))         run_rr();
    else if (!strcmp(n, "h6_mixed"))      run_mixed();
    else { fprintf(stderr, "unknown scenario %s\n", n); return 2; }
    scenario_done(100);
    return 0;
}
