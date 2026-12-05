/*
 * w2_msg_chain - MsgSend chain with priority float disabled (planted bug)
 * SPDX-License-Identifier: MIT
 */
#include "common.h"
#include "scenarios.h"

int main(void)
{
    scenario_init("main", SCEN_MSG_CHAIN);
    run_msg_chain(0);
    scenario_done(SCEN_MSG_CHAIN);
    return 0;
}
