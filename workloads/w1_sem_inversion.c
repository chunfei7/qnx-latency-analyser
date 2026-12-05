/*
 * w1_sem_inversion - semaphore priority inversion (planted bug)
 * SPDX-License-Identifier: MIT
 */
#include "common.h"
#include "scenarios.h"

int main(void)
{
    scenario_init("main", SCEN_SEM_INVERSION);
    run_sem_inversion(0);
    scenario_done(SCEN_SEM_INVERSION);
    return 0;
}
