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
 * A name ending in _fixed runs the same scenario with the problem corrected
 * (its "fixed twin"), which must be reported clean and is used to check the
 * analyser's what-if predictions.
 *
 *   h1_timeout    healthy: a wait that ends by TIMEOUT, not by another thread
 *   h2_condvar    a high-priority thread waits (condvar) for data from a
 *                 low-priority producer that gets preempted
 *   h3_mutex_none real inversion through a mutex with inheritance turned off
 *   h4_smp        real semaphore inversion with threads free to use both CPUs
 *   h5_rr         healthy: two equal threads sharing the CPU round-robin
 *   h6_mixed      real inversion through a message AND a semaphore in a row
 *   h7_mq         a high-priority thread waits on a POSIX message queue for
 *                 a low-priority producer that gets preempted
 *
 * SPDX-License-Identifier: MIT
 */
#include "common.h"

#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <mqueue.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/neutrino.h>

#define ROUNDS 5

static uint64_t base_ns;
static int fixed;          /* 1 = run the corrected version of the scenario */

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
 * Fixed twin: L_producer runs at 25, above M_hog.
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
        sleep_until_ns(base_ns + r * MS(100) + MS(2) + hog_shift_ns);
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
    t[1] = spawn_ex(h2_producer, NULL, "L_producer", fixed ? 25 : 10, SCHED_FIFO, 1);
    t[2] = spawn_ex(hog_at_2ms,  NULL, "M_hog",      20, SCHED_FIFO, 1);
    for (int i = 0; i < 3; i++) pthread_join(t[i], NULL);
}

/* ---------------------------------------------------------------------
 * h7_mq
 *   H_consumer  prio 30  mq_receive(): waits for the next message
 *   L_producer  prio 10  6 ms of work, then mq_send()
 *   M_hog       prio 20  wakes 2 ms in and burns 15 ms
 * The same design problem as h2, through a POSIX message queue. On QNX 8
 * the queue lives in the mqueue server, so H is blocked on the SERVER, and
 * the server only answers once L's message arrives.
 * Fixed twin: L_producer runs at 25, above M_hog.
 * --------------------------------------------------------------------- */
static mqd_t mq_q;

static void *mq_consumer(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100));
        int msg = -1;
        uev(UEV_WAIT_BEGIN, r, WAIT_MSG);
        uint64_t t0 = now_ns();
        mq_receive(mq_q, (char *)&msg, sizeof msg, NULL);
        uev(UEV_WAIT_END, r, (int)((now_ns() - t0) / 1000));
    }
    return NULL;
}

static void *mq_producer(void *arg)
{
    (void)arg;
    for (int r = 0; r < ROUNDS; r++) {
        sleep_until_ns(base_ns + r * MS(100));
        burn_us(6000);
        mq_send(mq_q, (const char *)&r, sizeof r, 0);
    }
    return NULL;
}

static void run_mq(void)
{
    struct mq_attr at = { .mq_maxmsg = 4, .mq_msgsize = sizeof(int) };
    mq_unlink("/qla_mq");
    mq_q = mq_open("/qla_mq", O_CREAT | O_RDWR, 0600, &at);
    if (mq_q == (mqd_t)-1) { perror("mq_open"); exit(1); }
    base_ns = now_ns() + MS(20);
    pthread_t t[3];
    t[0] = spawn_ex(mq_consumer, NULL, "H_consumer", 30, SCHED_FIFO, 1);
    t[1] = spawn_ex(mq_producer, NULL, "L_producer", fixed ? 25 : 10, SCHED_FIFO, 1);
    t[2] = spawn_ex(hog_at_2ms,  NULL, "M_hog",      20, SCHED_FIFO, 1);
    for (int i = 0; i < 3; i++) pthread_join(t[i], NULL);
    mq_close(mq_q);
    mq_unlink("/qla_mq");
}

/* ---------------------------------------------------------------------
 * h3_mutex_none / h4_smp: the classic L-H-M inversion again, but
 *   h3: through a pthread mutex created with PTHREAD_PRIO_NONE
 *       (priority inheritance switched off), all on CPU 0
 *   h4: through a semaphore, threads NOT pinned, and one hog per CPU so
 *       that L cannot escape to the other processor
 * Fixed twins: both use a normal mutex (priority inheritance on).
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
        sleep_until_ns(base_ns + r * MS(100) + MS(4) + hog_shift_ns);
        wait_taken(r, MS(4) + hog_shift_ns);
        if (first) uev(UEV_INJECT, r, 0);
        burn_us(15000);
    }
    return NULL;
}

/* The lock every L-H-M scenario shares: a semaphore, or a mutex with the
 * given protocol (PTHREAD_PRIO_NONE = inheritance off, _INHERIT = on). */
static void lk_init(int use_sem, int protocol)
{
    pthread_mutexattr_t ma;
    pthread_mutexattr_init(&ma);
    int rc = pthread_mutexattr_setprotocol(&ma, protocol);
    if (rc != 0) { fprintf(stderr, "setprotocol: %s\n", strerror(rc)); exit(1); }
    pthread_mutex_init(&lk_mutex, &ma);
    sem_init(&lk_sem, 0, 1);
    lk_is_sem = use_sem;
    taken = -1;
}

static void run_lock(int smp)
{
    if (fixed)    lk_init(0, PTHREAD_PRIO_INHERIT);
    else if (smp) lk_init(1, PTHREAD_PRIO_NONE);
    else          lk_init(0, PTHREAD_PRIO_NONE);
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
 * Fixed twin: the lock is a normal mutex, so L inherits the server's 30.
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
            lk_lock();
            burn_us(200);
            lk_unlock();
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
    if (fixed) lk_init(0, PTHREAD_PRIO_INHERIT);
    else       lk_init(1, PTHREAD_PRIO_NONE);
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
    char n[64];
    snprintf(n, sizeof n, "%s", basename(argv[0]));
    char *suffix = strstr(n, "_fixed");
    if (suffix && suffix[6] == '\0') { *suffix = '\0'; fixed = 1; }
    suffix = strstr(n, "_lucky");          /* the bug is there but does not fire */
    if (suffix && suffix[6] == '\0') *suffix = '\0';
    scenario_init("main", 100);
    if      (!strcmp(n, "h1_timeout"))    run_timeout();
    else if (!strcmp(n, "h2_condvar"))    run_condvar();
    else if (!strcmp(n, "h3_mutex_none")) run_lock(0);
    else if (!strcmp(n, "h4_smp"))        run_lock(1);
    else if (!strcmp(n, "h5_rr"))         run_rr();
    else if (!strcmp(n, "h6_mixed"))      run_mixed();
    else if (!strcmp(n, "h7_mq"))         run_mq();
    else { fprintf(stderr, "unknown scenario %s\n", n); return 2; }
    scenario_done(100);
    return 0;
}
