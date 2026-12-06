/*
 * kevdump - turn a binary QNX .kev trace into JSON Lines using libtraceparser.
 *
 * This runs on the QNX target (libtraceparser is a QNX library). It does no
 * interpretation: every event libtraceparser hands us is written out as
 *
 *   {"t":<64-bit clock>,"cpu":N,"c":<class>,"e":<event>,"d":[u32, ...]}
 *
 * where class and event are the public _NTO_TRACE_* numbers. The first line
 * is a header with the clock rate and CPU count ("control":1 says that the
 * kernel's BUFFER and DROPPED control events are included, which is how the
 * analyser knows whether the trace lost data). All the meaning (thread
 * states, priorities, names) is decoded later by the analyser, so the
 * decoding is in one place and can be tested.
 *
 * libtraceparser reassembles "combine" events that span several 16-byte
 * buffer slots, so each line here is one whole kernel event.
 *
 * Usage: kevdump [-k] trace.kev > trace.jsonl
 *   -k  also dump kernel-call entry/exit events (large)
 *
 * SPDX-License-Identifier: MIT
 */
#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/trace.h>
#include <sys/traceparser.h>

struct ctx {
    unsigned cls;          /* public class number for this callback */
    int ev;                /* public event number, or -1 to take it from the header */
};

static uint64_t n_events;
static uint64_t msb;           /* upper 32 bits of the clock */
static uint32_t last_lsb;
static int have_last;

/*
 * Rebuild the 64-bit time. Each event carries only the low 32 bits; the
 * kernel emits a CONTROL/TIME event carrying the high 32 bits whenever they
 * change. As a safety net we also bump the high half if the low half wraps
 * between two events we see.
 */
static uint64_t full_time(unsigned lsb)
{
    if (have_last && lsb < last_lsb && (last_lsb - lsb) > 0x80000000u) {
        msb++;
    }
    last_lsb = lsb;
    have_last = 1;
    return (msb << 32) | lsb;
}

static int on_event(struct traceparser_state *tps, void *user, unsigned header,
                    unsigned time, unsigned *buf, unsigned len)
{
    (void)tps;
    struct ctx *c = user;
    /* The header holds a compact internal event code. For most classes it
     * equals the public number, but not for the process class, so those
     * events are registered one by one and carry their public number. */
    unsigned ev = c->ev >= 0 ? (unsigned)c->ev : _NTO_TRACE_GETEVENT(header);
    unsigned cpu = _NTO_TRACE_GETCPU(header);

    if (c->cls == _NTO_TRACE_CONTROL && ev == _NTO_TRACE_CONTROLTIME && len >= 1) {
        /* data[0] = high 32 bits of the clock at this point */
        msb = buf[0];
        last_lsb = time;
        have_last = 1;
    }
    uint64_t t = full_time(time);

    printf("{\"t\":%" PRIu64 ",\"cpu\":%u,\"c\":%u,\"e\":%u,\"d\":[", t, cpu, c->cls, ev);
    for (unsigned i = 0; i < len; i++) {
        printf(i ? ",%u" : "%u", buf[i]);
    }
    fputs("]}\n", stdout);
    n_events++;
    return 0;
}

static const char *info_str(struct traceparser_state *tps, info_modes_t m)
{
    unsigned len = 0;
    const void *p = traceparser_get_info(tps, m, &len);
    return p ? (const char *)p : "";
}

static unsigned info_uint(struct traceparser_state *tps, info_modes_t m)
{
    unsigned len = 0;
    const void *p = traceparser_get_info(tps, m, &len);
    return p ? *(const unsigned *)p : 0;
}

static void reg_range(struct traceparser_state *tps, struct ctx *c, unsigned lo, unsigned hi)
{
    if (traceparser_cs_range(tps, c, on_event, c->cls, lo, hi) == -1) {
        fprintf(stderr, "kevdump: traceparser_cs_range(class %u, %u..%u) failed\n", c->cls, lo, hi);
    }
}

int main(int argc, char **argv)
{
    int kercalls = 0;
    int opt;
    while ((opt = getopt(argc, argv, "k")) != -1) {
        if (opt == 'k') kercalls = 1;
        else { fprintf(stderr, "usage: %s [-k] trace.kev\n", argv[0]); return 2; }
    }
    if (optind >= argc) { fprintf(stderr, "usage: %s [-k] trace.kev\n", argv[0]); return 2; }
    const char *path = argv[optind];

    struct traceparser_state *tps = traceparser_init(NULL);
    if (!tps) { perror("traceparser_init"); return 1; }
    traceparser_debug(tps, stderr, _TRACEPARSER_DEBUG_ERRORS);

    static struct ctx cc = { _NTO_TRACE_CONTROL, -1 },
                      cpc = { _NTO_TRACE_PROCESS, _NTO_TRACE_PROCCREATE_NAME },
                      cpd = { _NTO_TRACE_PROCESS, _NTO_TRACE_PROCDESTROY },
                      cpt = { _NTO_TRACE_PROCESS, _NTO_TRACE_PROCTHREAD_NAME },
                      ct = { _NTO_TRACE_THREAD, -1 }, cu = { _NTO_TRACE_USER, -1 },
                      cm = { _NTO_TRACE_COMM, -1 }, ke = { _NTO_TRACE_KERCALLENTER, -1 },
                      kx = { _NTO_TRACE_KERCALLEXIT, -1 };

    /* TIME carries the high half of the clock. BUFFER marks the start of each
     * kernel trace buffer with a per-CPU sequence number: a jump in that
     * number means the kernel dropped a buffer, so the analyser can tell when
     * the trace is incomplete. BUFFEREND and DROPPED are passed through too. */
    reg_range(tps, &cc, _NTO_TRACE_CONTROLTIME, _NTO_TRACE_CONTROLDROPPED);
    reg_range(tps, &cpc, _NTO_TRACE_PROCCREATE_NAME, _NTO_TRACE_PROCCREATE_NAME);
    reg_range(tps, &cpd, _NTO_TRACE_PROCDESTROY, _NTO_TRACE_PROCDESTROY);
    reg_range(tps, &cpt, _NTO_TRACE_PROCTHREAD_NAME, _NTO_TRACE_PROCTHREAD_NAME);
    reg_range(tps, &ct, _NTO_TRACE_THFIRST, _NTO_TRACE_THLAST);
    reg_range(tps, &cu, _NTO_TRACE_USERFIRST, _NTO_TRACE_USERLAST);
    reg_range(tps, &cm, _NTO_TRACE_COMM_SMSG, _NTO_TRACE_COMM_LAST);
    if (kercalls) {
        reg_range(tps, &ke, 0, _TRACE_MAX_KER_CALL_NUM - 1);
        reg_range(tps, &ke, _NTO_TRACE_KERCALL64, _NTO_TRACE_KERCALL64 | (_TRACE_MAX_KER_CALL_NUM - 1));
        reg_range(tps, &kx, 0, _TRACE_MAX_KER_CALL_NUM - 1);
        reg_range(tps, &kx, _NTO_TRACE_KERCALL64, _NTO_TRACE_KERCALL64 | (_TRACE_MAX_KER_CALL_NUM - 1));
    }

    /* The file header is only known after parsing, so it is written as the
     * LAST line, marked with "hdr":1. */
    if (traceparser(tps, NULL, path) == -1) {
        fprintf(stderr, "kevdump: traceparser(%s) failed: %s\n", path,
                info_str(tps, _TRACEPARSER_INFO_ERROR_STR));
        traceparser_destroy(&tps);
        return 1;
    }

    printf("{\"hdr\":1,\"control\":1,\"cycles_per_sec\":\"%s\",\"cpu_num\":\"%s\",\"sysname\":\"%s\","
           "\"release\":\"%s\",\"machine\":\"%s\",\"date\":\"%s\",\"events\":%" PRIu64 ","
           "\"parser_error\":%u}\n",
           info_str(tps, _TRACEPARSER_INFO_CYCLES_PER_SEC), info_str(tps, _TRACEPARSER_INFO_CPU_NUM),
           info_str(tps, _TRACEPARSER_INFO_SYSNAME), info_str(tps, _TRACEPARSER_INFO_SYS_RELEASE),
           info_str(tps, _TRACEPARSER_INFO_MACHINE), info_str(tps, _TRACEPARSER_INFO_DATE),
           n_events, info_uint(tps, _TRACEPARSER_INFO_ERROR));

    traceparser_destroy(&tps);
    return 0;
}
