/*
 * wfixed.c - the "fixed twin" of each planted bug w1..w4.
 *
 * The same threads doing the same work as the buggy program, with only the
 * bug corrected. One binary; the program name picks the scenario. A correct
 * analyser reports nothing for a twin, and the twin's own stopwatch is what
 * the analyser's what-if predictions are checked against.
 *
 * SPDX-License-Identifier: MIT
 */
#include <libgen.h>
#include <stdio.h>
#include <string.h>

#include "common.h"
#include "scenarios.h"

int main(int argc, char **argv)
{
    (void)argc;
    const char *n = basename(argv[0]);
    scenario_init("main", SCEN_CONTROL);
    if      (!strcmp(n, "w1_sem_inversion_fixed")) run_sem_inversion(1);
    else if (!strcmp(n, "w2_msg_chain_fixed"))     run_msg_chain(1);
    else if (!strcmp(n, "w3_same_prio_hog_fixed")) run_same_prio_hog(1);
    else if (!strcmp(n, "w4_deadline_miss_fixed")) run_deadline_miss(1);
    else { fprintf(stderr, "unknown scenario %s\n", n); return 2; }
    scenario_done(SCEN_CONTROL);
    return 0;
}
