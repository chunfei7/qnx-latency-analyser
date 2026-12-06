/*
 * demo_drone - the bug of w1_sem_inversion, told as a device.
 *
 * Picture the computer of a small drone. It has three jobs:
 *
 *   motor_control    priority 30  keeps the drone level. Each round it adds
 *                                 one line to the flight recorder's buffer,
 *                                 so it needs the buffer's lock for a moment.
 *                                 Then it works out the next motor command:
 *                                 3 ms of work. The whole round must be done
 *                                 within 10 ms (its deadline).
 *   video_encoder    priority 20  compresses a camera frame: 15 ms of work.
 *   flight_recorder  priority 10  takes the buffer's lock and copies the
 *                                 buffer out: 6 ms of work.
 *
 * The lock is a semaphore. While flight_recorder holds it, video_encoder
 * starts and pushes flight_recorder off the CPU, because 20 beats 10. Now
 * motor_control, the most important job, is waiting for the least important
 * one, which is waiting for a video frame. That is priority inversion.
 *
 * Run as demo_drone_fixed, the lock is a mutex. QNX then lends
 * flight_recorder the priority of motor_control while it holds the lock,
 * and video_encoder has to wait instead.
 *
 * Run as demo_drone_lucky, the semaphore is still there, but video_encoder
 * happens to do its work 40 ms later, when nobody is waiting. Nothing is late
 * and an ordinary tool has nothing to report. The bug is one unlucky moment
 * away. This is the recording the near-miss detector is shown on.
 *
 * This is not a real drone. The threads only use up CPU time. It is the same
 * code as w1_sem_inversion (scenarios.c), with the threads renamed, so that
 * the report reads like a real device.
 *
 * SPDX-License-Identifier: MIT
 */
#include <libgen.h>
#include <string.h>

#include "common.h"
#include "scenarios.h"

int main(int argc, char **argv)
{
    (void)argc;
    int fixed = strcmp(basename(argv[0]), "demo_drone_fixed") == 0;
    scenario_init("main", fixed ? SCEN_CONTROL : SCEN_SEM_INVERSION);
    name_sem_inversion("flight_recorder", "motor_control", "video_encoder");
    deadline_sem_inversion(10000);
    run_sem_inversion(fixed);
    scenario_done(fixed ? SCEN_CONTROL : SCEN_SEM_INVERSION);
    return 0;
}
