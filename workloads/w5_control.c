/*
 * w5_control - the same four scenarios with every bug fixed.
 * A correct analyser must report zero problems for this run.
 * SPDX-License-Identifier: MIT
 */
#include "common.h"
#include "scenarios.h"

int main(void)
{
    scenario_init("main", SCEN_CONTROL);
    run_sem_inversion(1);
    run_msg_chain(1);
    run_same_prio_hog(1);
    run_deadline_miss(1);
    scenario_done(SCEN_CONTROL);
    return 0;
}
