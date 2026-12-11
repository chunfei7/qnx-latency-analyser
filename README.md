# Why was my thread late?

**A tool for QNX 8.0. It reads a recording of what the operating system did
and tells you, in one sentence, what made a task late, who caused it, and
how to fix it. It also finds the delays that have not happened yet, and
proves them.**

![The timeline for the drone demo: the wait of motor_control, with the part that should not be there in red](docs/img/timeline.png)

> **Demo video:** the link will be added here before submission.

On a real-time system (a car, a robot, a medical device) a task that finishes
late is a bug, even when its answer is right. QNX can record every step the
system takes, but a few seconds of recording is tens of thousands of lines.
Finding the lines that explain one delay takes an expert and a lot of
patience. This tool does that search for you.

## What you get

The examples below come from a small demo: the computer of a toy drone with
three tasks. `motor_control` is the most important one. Each round it must
finish within 10 ms.

### 1. Why it was late, in a sentence

```
[1] PRIORITY INVERSION THROUGH A SEMAPHORE - 5 times, 76.59 ms lost
    Victim:  demo_drone/motor_control (priority 30)
    Culprit: demo_drone/video_encoder (priority 20)
    Example: motor_control (priority 30) waited 19.1 ms for a semaphore held by
             flight_recorder. The work it was waiting for took only 3.7 ms. For
             15.3 ms of the wait, video_encoder (priority 20), which is less
             important than motor_control, kept flight_recorder off the CPU.
    Fix:     Protect the shared data with a pthread mutex (priority inheritance
             is the QNX default) instead of a semaphore.
    What-if: With this fix motor_control would have waited about 3.8 ms each
             time (worst 4.1 ms) instead of 19.1 ms (worst 19.4 ms).
```

In plain words: the motor task needed something the flight recorder was
holding. The flight recorder could not finish, because the video task kept
taking the processor away from it. So the most important task was stuck
behind the least important one. This kind of bug is called **priority
inversion**.

The "What-if" number is a prediction, and we checked it. We applied each fix
for real and ran the program again: 644 of 655 predictions were within 1 ms
of what the fixed program measured.

### 2. The moment the deadline was lost

```
[2] MISSED DEADLINES (PRIORITY INVERSION) - 5 times, 63.20 ms lost
    Lost at: Job 4: The deadline passed 10.0 ms after the job's release, but it
             was already lost at 6.7 ms: with 3.3 ms of work still to do, it
             could not have finished in time even with the CPU to itself. At
             that moment video_encoder (priority 20), a less important thread,
             was holding up work the job was waiting for.
```

Think of a train you see leaving at 10:00. You had already missed it at
9:53, when you were still too far away. The tool finds that earlier moment
for every late job and says what was going on right then.

![The page for one late job. The red line marks the moment it was already lost, 3.3 ms before the dashed deadline line](docs/img/lost.png)

### 3. The delay that has not happened yet

`demo_drone_lucky` is the same program with the same bug. The only change:
the video task happens to do its work 40 ms later, when nobody is waiting.
Nothing is late. A test of this run passes. The tool still says:

```
No latency problems found.

NEAR MISS [1] - NOT LATE IN THIS RECORDING, BUT NOT PROTECTED
    Who:      demo_drone_lucky/motor_control (priority 30) waits for
              flight_recorder (priority 10) through a semaphore, 5 times
    Risk:     Any thread with a priority from 11 to 29 that is busy at that
              moment takes the CPU from flight_recorder. motor_control then
              waits that much longer.
    Could be: demo_drone_lucky/video_encoder (priority 20) works for up to
              15.8 ms at a time. Here the closest it came was 38.2 ms after a
              wait. If it lands in one, motor_control waits about 19.6 ms. Its
              jobs had as little as 2.8 ms to spare, so that job would finish
              about 13.0 ms after its 10.0 ms deadline.
    Prove it: scripts/provoke.sh demo_drone_lucky -w 3:17 -l 2 -p 19 -b 5000 -c 0,1
              is busy for 5.0 ms at priority 19 during each wait. Predicted:
              motor_control waits about 8.7 ms, and misses its 10.0 ms deadline.
```

(The three blocks above are shortened. The commands below print them in
full.)

![The quiet run of the drone: the unprotected work is striped, and the video task's work is 38 ms later](docs/img/nearmiss.png)

A warning is only worth something if it comes true. So we made it happen on
QNX, with the command the tool printed:

| | Predicted from the quiet run | Measured when we made it happen |
|---|---|---|
| The wait, with a helper thread that is busy for 5 ms | 8.7 ms | 8.4 to 9.6 ms, in 30 waits |
| The wait, when `video_encoder` itself lands in it | 19.6 ms | 18.8 to 19.4 ms, in the original buggy program |
| The 10 ms deadline | missed | missed in 30 of 30 jobs |

![The same program with the near miss made to happen: the helper thread "busy" is in the way, and the wait is now red](docs/img/provoked.png)

This is how the bug on the Mars Pathfinder lander went in 1997. A priority
inversion kept restarting the lander on Mars. One or two such restarts had
been seen in testing before launch, and nobody could repeat them.

### 4. One table for every weakness

`qla --risk` puts everything it found into one table and gives each row three
scores from 1 to 3. This is the table for the quiet run above:

![The risk table of the quiet run: one red row with a score of 18](docs/img/risk.png)

Score = how bad x how often x how hidden. Red is 12 or more, amber is 6 to
11, yellow is below 6. A weakness that hides scores higher than one any test
would catch, because the hidden one is the one that gets shipped.

`qla --risk-md risk.md` writes the same table as a file you can paste into
a report.

**This table is a starting point for an engineer. It is not a safety
analysis and it certifies nothing.** It only knows what one recording shows.

### What makes it different from a trace viewer

1. **It answers in a sentence**, one for every single delay.
2. **It proves its answers.** The gain of each fix was measured on the fixed
   program. Each near miss was made to happen on QNX.
3. **It finds bugs that did not happen** in the recording it was given.
4. **It says "cannot tell" instead of guessing.** A recording can lose
   data. When a delay touches a hole in the recording, the tool says so. In
   1,234 recordings we damaged on purpose, it gave 0 wrong answers.

## Try it in 30 seconds

You do not need QNX for this. You need Python 3.9 or newer and nothing
else. No packages are downloaded, and the example recordings are in this
repository. Tested on Linux and on Windows.

```sh
git clone https://github.com/chunfei7/qnx-latency-analyser
cd qnx-latency-analyser/analyser

python3 -m qla ../traces/demo/demo_drone.jsonl.gz                          # 1 and 2 above: what was late, and when it was lost
python3 -m qla.timeline ../traces/demo/demo_drone.jsonl.gz -o drone.html   # the pictures above: open drone.html in a browser
python3 -m qla ../traces/demo/demo_drone_fixed.jsonl.gz                    # the drone with the fix: nothing to report
python3 -m qla ../traces/lucky/demo_drone_lucky.jsonl.gz --risk            # 3 and 4 above: the near miss and the risk table
python3 -m qla ../traces/provoked/demo_drone_lucky.jsonl.gz                # the near miss, made to happen
```

On Windows, type `python` in place of `python3`.

`drone.html` is one file that works without the internet. Click a red bar,
or a time in the list on the left, to see why that delay happened.

The rest of this page writes `qla` for short. To get that command, run
`pip install .` in the top folder. It also gives you `qla-timeline`. Without
it, `python3 -m qla` in the `analyser` folder does the same.

More recordings to try:

| Recording | What is in it |
|---|---|
| `traces/w2_msg_chain.jsonl.gz` | the same kind of bug, passed along through messages between two servers |
| `traces/w3_same_prio_hog.jsonl.gz` | two equally important tasks, and one never gives the processor back |
| `traces/w4_deadline_miss.jsonl.gz` | a task that is late through its own work, where no one else is to blame |
| `traces/w5_control.jsonl.gz` | a healthy program: nothing is reported |
| `traces/lossy/w1_sem_inversion_k1.jsonl.gz` | a recording that lost data: see how the tool says "cannot tell" |
| `traces/h2_condvar_fixed.jsonl.gz` | a program we had listed as fixed, where the tool still finds a near miss |

## Words used on this page

| Word | What it means |
|---|---|
| Thread | One task inside a program. A system runs many of them at once. |
| Priority | A number that says how important a thread is. When two threads want the processor, QNX gives it to the one with the higher number. |
| CPU | The processor. A thread is either running on one or waiting for one. |
| Lock | A way for threads to take turns with shared data. One thread holds the lock, the others wait. A **mutex** and a **semaphore** are two kinds of lock. |
| Priority inversion | An important thread is stuck waiting behind a less important one. |
| Deadline | The time by which a piece of work must be finished. |
| Job | One round of a thread's repeating work, from the moment it is due to start until it is done. |
| Near miss | A wait that was on time in this recording, with nothing to stop it from getting longer. |
| Kernel | The core of the operating system. It decides which thread runs. |
| Trace, or `.kev` file | A recording of everything the kernel did, made with QNX's `tracelogger`. |

## What it finds

| Problem | In plain words |
|---|---|
| Priority inversion | An important thread waits for a less important thread, which cannot finish because a third thread keeps the processor. Found through a mutex, a semaphore, a condition variable, a message queue or QNX messages, also across several programs. |
| Starved by an equal thread | Two threads are equally important and one never gives the processor back. |
| Missed deadline, with the reason | A piece of work finished late. The tool says whether one of the two problems above caused it, or whether the work itself simply takes too long. It also says at which moment the deadline was lost. |
| Near miss | An important thread waits for a less important one, and nothing lends that thread the waiter's priority. It went well in the recording. The tool says which threads could make it go wrong and how long the wait would be. |
| Close call | A piece of work that met its deadline with less than a quarter of it to spare. |

For each delay it names the thread that suffered, the thread that caused it,
how much time each cause cost, the fix, and the time the fix will save.

## How it works

1. **Record.** QNX's `tracelogger` records what the kernel did while your
   program runs.
2. **Decode.** Our small C program `kevdump` reads the recording with QNX's
   own library (`libtraceparser`) and writes one line of text per event.
3. **Rebuild.** The analyser replays the events. For every instant it then
   knows what each thread was doing: running, ready but waiting for a
   processor, or waiting for another thread.
4. **Explain.** For each delay it asks "who was this thread waiting for?"
   and then asks the same about that thread, until it reaches whoever was
   really using the processor. Every microsecond of the delay ends up with
   a cause.
5. **Look ahead.** For each wait that went well it asks one more question:
   "was the thread I waited for protected while it worked?" If not, that is
   a near miss.

The full walkthrough is in [docs/EXPLAINER.md](docs/EXPLAINER.md).

## Use it on your own QNX program

```sh
# On QNX (with the instrumented kernel). -w also records each thread's priority.
tracelogger -w -n0 -s 5 -f /dev/shmem/my.kev &    # record for 5 seconds
./my_program
./kevdump -k /dev/shmem/my.kev > my.jsonl         # decode (kevdump is built from kevdump/)

# On your PC
qla my.jsonl
```

Already have `.kev` files on your PC? With the QNX virtual machine of this
repository running, `scripts/convert-kev.sh file.kev ...` decodes them.

To make a near miss happen on your own program, start it through
`qla_provoke` on QNX with the arguments from the "Prove it" line:

```sh
./qla_provoke -w 3:17 -l 2 -p 19 -b 5000 -c 0,1 -- ./my_program
```

## Use it as a pass/fail check

```
$ qla traces/demo/demo_drone.jsonl.gz --check
FOUND  Priority inversion through a semaphore: demo_drone/motor_control by demo_drone/video_encoder, 5 times, worst 19.4 ms
FOUND  Missed deadlines (priority inversion): demo_drone/motor_control by demo_drone/video_encoder, 5 times, worst 23.4 ms
FAIL: 2 root causes

$ qla traces/lucky/demo_drone_lucky.jsonl.gz --check
RISK   Near miss: demo_drone_lucky/motor_control waits for flight_recorder with no protection, 5 times. demo_drone_lucky/video_encoder could make each wait about 19.6 ms instead of 3.7 ms, enough to miss its 10.0 ms deadline
PASS: no latency problem found, but 1 near miss (see RISK above; --strict makes this a failure)
```

The exit code lets a build script stop when a timing bug appears:

| Exit code | Meaning |
|---|---|
| 0 | nothing found (near misses are printed, and do not fail the check) |
| 1 | at least one root cause found, or a near miss with `--strict` |
| 3 | nothing found, but the recording lost data, so this is not a clean pass |

`--max-delay-ms 5` fails only on delays longer than 5 ms. `--process NAME`
looks at one program only.

## How we know the answers are right

| Question | How we checked | Result |
|---|---|---|
| Does it find bugs we planted? | 21 small programs: 9 with a known bug, the same 9 with the bug fixed, and 3 healthy ones ([results](docs/RESULTS.md)) | Every bug found each time it happened, with the right culprit. Waits measured to within 0.1 ms of the program's own stopwatch. The 12 healthy programs report nothing. |
| Does it find bugs it was not built around? | 7 of those programs were written after the analyser, to test it on cases it had not seen ([explainer, section 8](docs/EXPLAINER.md)) | 3 were handled correctly as they were. The other 4 each added a rule to the analyser, with a test. |
| Is the answer the same every time? | Every program recorded 10 more times: 231 recordings ([repeats](docs/REPEATS.md)) | All 695 planted delays found. No false alarm in the 132 recordings of healthy programs. |
| Is the "with the fix" number true? | We applied each fix and ran the program again ([what-if](docs/WHATIF.md)) | 644 of 655 predictions within 1 ms of the real fixed run. |
| Do the near misses come true? | Each one was made to happen on QNX, 6 runs for each of 10 recordings ([near misses](docs/NEARMISS.md)) | 291 of 300 predicted waits within 1 ms of the measured wait. With the program's own thread: 361 of 385. No near miss reported in 111 recordings of protected programs. |
| What if the recording is incomplete? | 1,234 recordings damaged on purpose ([lost data](docs/LOSS.md)) | 0 wrong answers and 693 times "cannot tell". With that check switched off: 95 wrong answers. |
| Is the recording read correctly? | Compared with QNX's own `traceprinter` ([cross-check](docs/CROSSCHECK.md)) | All 313,058 thread events identical. |
| Is "who woke whom" worked out correctly? | Compared with kernel events the analyser never reads ([wake-ups](docs/WAKERS.md)) | 1,247 of 1,247 confirmed. |
| Does each rule work on its own? | 51 unit tests on tiny hand-made recordings (`analyser/tests`) | All pass. |

## What it does not do

* **It does not find deadlocks** (two threads waiting for each other for
  ever).
* **It does not call it a bug when a more important thread uses the
  processor.** To QNX that is correct behaviour. Whether the programmer
  meant it cannot be read from a recording. The tool reports it only when
  the program marks its own deadlines (see `workloads/common.h`).
* **It needs a "wide" recording** (`tracelogger -w`) from QNX's instrumented
  kernel.
* **The "with the fix" number and the near-miss number are estimates.** They
  add or remove the time in question and keep the rest as it happened.
* **A near miss is only found in a wait that is in the recording.** A lock
  that nobody waited for while recording stays unseen.
* **With a semaphore the tool cannot tell a lock from a hand-over of data.**
  It only says that the timing of one thread depends on the other, which is
  true in both cases.
* **Tested on QNX 8.0 in an emulator with 2 processors.** Not yet on real
  hardware.

The complete list is in [explainer, section 10](docs/EXPLAINER.md).

## Built on QNX

Everything was built and recorded with **QNX SDP 8.0**. The target is QNX 8.0
for x86_64, running in QEMU. The image is built with `mkqnximage` and the C
code is compiled with `qcc`.

| File | The QNX part it uses |
|---|---|
| `kevdump/kevdump.c` | `libtraceparser`, to read the binary `.kev` recording |
| `scripts/capture.sh` | `tracelogger` in wide mode, on the instrumented kernel `procnto-smp-instr` |
| `workloads/common.c` | `TraceEvent()` for the programs' own markers, `ThreadCtl()` to pin threads to a processor, `ClockPeriod()`, `procmgr_timer_tolerance()` |
| `workloads/scenarios.c`, `workloads/heldout.c` | QNX messages (`ChannelCreate`, `MsgSend`, `MsgReceive`, `MsgReply`), `_NTO_CHF_FIXED_PRIORITY`, mutexes, semaphores, condition variables, message queues |
| `workloads/qla_provoke.c` | `devctl(DCMD_PROC_TIDSTATUS)` on `/proc/<pid>` to watch the state of each thread, `ThreadCtl()`, `TraceEvent()` |
| `scripts/vm-build.sh`, `scripts/vm-start.sh` | `mkqnximage` and QEMU |
| `analyser/qla/crosscheck.py` | `traceprinter`, as an independent check |

## What is in this repository

| Folder | What it is |
|---|---|
| `analyser/qla/` | The analyser. Python 3, standard library only. |
| `kevdump/` | Runs on QNX: turns a `.kev` recording into lines of text. |
| `workloads/` | Small C programs for QNX. Each has one known timing bug, or is the fixed or healthy version of one. `demo_drone.c` is the demo above. `qla_provoke.c` makes a near miss happen. |
| `traces/` | The recordings (`.kev`) and their decoded text (`.jsonl.gz`). `traces/demo/` is the drone, `traces/lucky/` has runs in which a bug did not fire, `traces/provoked/` has the same runs with the near miss made to happen, `traces/lossy/` has recordings that lost data. |
| `expected/` | What was planted in each program. The grading uses it. |
| `scripts/` | Build and start the QNX virtual machine, record programs, provoke near misses. |
| `docs/` | The explainer and one scorecard for each check in the table above. |

## Rebuild everything yourself

This part needs QNX SDP 8.0 on Linux.

```sh
source ~/qnx800/qnxsdp-env.sh
scripts/vm-build.sh           # build the QNX 8.0 image for QEMU (once)
scripts/vm-start.sh           # start it
scripts/capture-all.sh        # compile every program, run and record each one
scripts/capture-repeat.sh 10  # ten more recordings of each
scripts/provoke-all.sh        # make every near miss happen, and record it
scripts/provoke-all.sh 5      # five more runs of each

cd analyser
python3 -m unittest                                                 # unit tests
python3 -m qla.evaluate ../traces ../expected                       # grade against the planted bugs
python3 -m qla.repeats ../traces/runs ../expected                   # grade the repeat recordings
python3 -m qla.whatif ../traces ../expected --runs ../traces/runs   # predictions against the fixed programs
python3 -m qla.provoked ../traces                                   # near misses: predicted against measured
python3 -m qla.lossdemo sweep ../traces ../expected                 # damage recordings on purpose
python3 -m qla.wakercheck ../traces/*.jsonl.gz                      # check "who woke whom"
python3 -m qla.crosscheck ../traces/*.kev                           # compare with traceprinter
python3 -m qla.timeline ../traces/*.jsonl.gz --expected ../expected --site site/   # timeline of every recording
```

## Licence

MIT, see [LICENSE](LICENSE). Built for the QNX Global Hackathon (Developer
Tooling and Host Tools).

## About the numbers on this page

Every time on this page is the time of one of our own small demo programs.
Each of them has a timing bug that we put there on purpose, and it ran in an
emulator (QEMU) on a laptop. None of these numbers measures QNX itself. They
are not a benchmark of QNX and must not be used to compare QNX with any
other system.

QNX SDP 8.0 is used here under its free non-commercial licence. That licence
does not allow anyone to publish the results of a performance evaluation of
the QNX software without written approval from BlackBerry. This project does
not contain one. If you use this tool on your own system, the same rule
applies to what you publish.

No QNX software is in this repository. To rebuild the programs you need
your own copy of QNX SDP 8.0, which is free for non-commercial use.
