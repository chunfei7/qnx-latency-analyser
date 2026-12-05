/*
 * w4_deadline_miss - periodic task overruns its own deadline (planted bug)
 * SPDX-License-Identifier: MIT
 */
#include "common.h"
#include "scenarios.h"

int main(void)
{
    scenario_init("main", SCEN_DEADLINE_MISS);
    run_deadline_miss(0);
    scenario_done(SCEN_DEADLINE_MISS);
    return 0;
}
