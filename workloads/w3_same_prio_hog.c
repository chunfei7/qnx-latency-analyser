/*
 * w3_same_prio_hog - same-priority CPU hog (planted bug)
 * SPDX-License-Identifier: MIT
 */
#include "common.h"
#include "scenarios.h"

int main(void)
{
    scenario_init("main", SCEN_SAME_PRIO_HOG);
    run_same_prio_hog(0);
    scenario_done(SCEN_SAME_PRIO_HOG);
    return 0;
}
