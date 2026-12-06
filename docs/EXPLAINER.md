# How the analyser works, step by step

This is the plain-language walkthrough. Each step says what we did, why, and
how we know it is right. Words that may be new are explained in the glossary
at the end.

## 0. The problem

In a real-time system, being late is a bug. A control loop that must answer
within 10 ms is broken if it answers in 20 ms, even if the answer is right.

QNX can record everything the kernel does into a trace: every time a thread
starts running, stops, waits for a lock, or sends a message. A few seconds of
trace is tens of thousands of events. QNX's Momentics System Profiler shows
them on a timeline. Working out *why* something was late from that picture is
still a job for a person, and it takes experience and time.

**Our tool reads the raw trace and says, in words, why a thread was late, who
caused it, and how to fix it**, with every microsecond of the delay accounted
for. It also does three things a picture cannot: it finds delays that have
not happened yet and proves them (section 17), it marks the moment a deadline
was lost (section 18), and it sorts every weakness into one risk table
(section 19).

## 1. Plant bugs we know the answer to

You cannot test a detective without a crime you already solved. So we wrote
five small C programs that run on QNX 8.0 (in a QEMU virtual machine), each
causing one known latency problem on purpose:

| Program | What it does on purpose |
|---|---|
| `w1_sem_inversion` | **Priority inversion through a semaphore.** A low-priority logger (10) holds a semaphore. A high-priority control thread (30) waits for it. A medium-priority hog (20) burns 15 ms of CPU, so the logger cannot finish, so the important thread waits behind the *less* important one. Semaphores have no owner, so QNX cannot lend the waiter's priority to the holder. |
| `w2_msg_chain` | **Priority inversion through message passing.** A client at 30 sends to server A, which forwards to server B. B's channel was created with `_NTO_CHF_FIXED_PRIORITY`, which turns off QNX's normal "server runs at the client's priority" rule, so B works at 10 while the hog at 20 runs. |
| `w3_same_prio_hog` | **Equal-priority starvation.** A sensor thread (20) must run every 5 ms. A batch job at the *same* priority sometimes runs for 25 ms. Under `SCHED_FIFO` an equal-priority thread cannot take the CPU away, so the sensor misses five deadlines in a row. |
| `w4_deadline_miss` | **The thread's own fault.** Every 40th job of a 10 ms control loop takes 14 ms of its own work. Nobody else is to blame, and the tool must not invent a culprit. |
| `w5_control` | **Nothing wrong.** The same four scenarios, with every bug fixed (mutex instead of semaphore, priority float on, batch below sensor, no slow path). The tool must report nothing. |

Each program also writes **marker events** into the trace with `TraceEvent()`:
"job 39 started", "job 39 ended, took 14.1 ms", "I waited 19.5 ms for the
semaphore". These are the program's own stopwatch.

Later we added more: seven programs written after the analyser to try to
break it (section 8), and a **fixed twin** of every buggy program: the same
code with the recommended fix really applied (`w1_sem_inversion_fixed` uses a
mutex, and so on). A twin has two jobs. It must come out clean, which tests
for false alarms on code that looks almost the same as the bug. And it is
the real answer to "what if it were fixed?" (section 13). That makes 21
programs: 9 with a bug, 9 fixed twins and 3 that were healthy from the start.

One more program is for showing: `demo_drone` is the first bug again with the
threads named like a real device (`motor_control`, `flight_recorder`,
`video_encoder`), so that the report reads like a story. Its `motor_control`
also has a deadline: each round must be done within 10 ms. It is not a real
drone, and it is not part of the grading.

For the near-miss detector (section 17) eight of the buggy programs also
exist as a `_lucky` version. It is the same program with the same bug, but
the thread that sets the bug off does its work 40 ms later in each round,
when nobody is waiting. Nothing is late in those runs.

For inversions and starvation the analyser never reads the markers: it works
from the kernel's thread events alone, and the stopwatch is used only to
grade it. Deadline misses are the one exception. The kernel does not know
what a "job" or a "deadline" is, so the analyser has to read the job-start
and job-end markers to know when each job was due. *Why* the job was late is
still worked out from kernel events.

## 2. Record a real kernel trace

QNX ships an *instrumented kernel* (`procnto-smp-instr`) that logs events, and
`tracelogger`, which saves them to a binary `.kev` file. We run it in *wide
mode* (`-w`) so every thread event also carries the thread's priority.

We read the `.kev` file with **libtraceparser**, QNX's own library for this
format, not the text that `traceprinter` prints. Our small C program
`kevdump` uses libtraceparser on the target and writes one line per event.
This way the binary format is decoded by QNX's own code, and we never guess.

## 3. Turn events into a state machine

Every thread is always in exactly one state: `RUNNING` (on a CPU), `READY`
(wants a CPU but someone else has it), or waiting: `SEM` (on a semaphore),
`MUTEX`, `REPLY` (sent a message, waiting for the answer), `NANOSLEEP`, and
so on. Each kernel event says "thread T entered state S at time t".

Replaying the events in order gives every thread an unbroken timeline:
RUNNING from here to here, then READY, then SEM, ... At the same time we keep
a CPU timeline: who was running on each CPU at every moment.

## 4. Find out who woke you up

This is the key trick. When thread H stops waiting on a semaphore, the kernel
logs "H is READY" **inside the kernel call that woke it, on the CPU that made
that call**. So whoever was running on that CPU at that instant is the thread
that posted the semaphore, unlocked the mutex, or replied to the message: the
*waker*.

That gives us a link "H was waiting for L" even for semaphores, which have no
owner and which the kernel cannot tell us about directly.

One exception: a wait with a timeout that runs out is ended by the kernel's
own clock thread. H was not waiting *for* the clock thread, so there the
chain stops.

Is this trick really right? We checked it against something the analyser
never looks at: the kernel-call events in the same trace. If L truly woke H
from a semaphore wait, then at that instant L must be in the middle of the
`SyncSemPost` kernel call; for a mutex, `SyncMutexUnlock`; for a message,
`MsgReply`. Across all 21 recordings, all 1,247 wake-ups by ordinary threads
were inside exactly the matching call (`docs/WAKERS.md`).

## 5. Explain every microsecond

For a delay from time a to time b, the function `explain()` walks H's
timeline:

* **H was running?** That is H's own work.
* **H was READY?** Look at the CPU: whoever held it is to blame for that
  stretch.
* **H was waiting on another thread?** Ask the same question about the
  waker, over the same stretch, one level deeper. If L was preempted by M,
  then M delayed H *through* L. This recursion is the **blocking chain**.

The pieces always add up exactly to b - a (a unit test checks this on every
wait in every trace). Then each piece is labelled by comparing priorities with
the victim's:

* someone *more* important ran: **higher priority**, normal and fine
* someone *equally* important ran and is `SCHED_FIFO` (keeps the CPU until
  it blocks): **same priority**. It is reported as starvation when that
  thread kept the CPU for more than 4 ms in one go. 4 ms is one turn under
  round-robin, so anything shorter would have happened with round-robin too
* someone who is normally *less* important ran, but had been **raised** to
  the victim's priority for a while, by a lock it holds or by a client it is
  serving: that is QNX's protection against inversion doing its job, and it
  is not reported (section 15)
* someone *equally* important ran and is round-robin (takes turns in 4 ms
  slices): **round-robin sharing**, by design and not reported
* someone *less* important ran while a thread we were waiting on wanted the
  CPU: **priority inversion**, the classic bug

## 6. Turn findings into advice

Findings with the same victim, culprit and mechanism are grouped, so five
occurrences become one root cause with five examples. The report says what
happened, why QNX behaved that way, and the fix, in words. For example:

> H_client (priority 30) waited on srvB (priority 10). While srvB was ready to
> run, the CPU went to M_hog (priority 20)... Create the server channel
> without `_NTO_CHF_FIXED_PRIORITY` so the server thread floats to its
> client's priority.

## 7. Prove it is right

Each check answers a different question, and it matters not to claim more
than each one shows.

1. **Does it find bugs we planted?** (`docs/RESULTS.md`) Every planted bug is
   found, with the right victim, culprit, blocking chain and number of
   occurrences, and the healthy programs report nothing. The wait times the
   analyser computes from kernel timestamps agree with the programs' own
   stopwatch to within 100 µs on waits of about 20 ms. For deadline misses
   the analyser reads the job markers itself, so there the real test is the
   *cause* it names, not which jobs it lists.
2. **Does it find bugs it was not built around?** Section 8.
3. **Is the "who woke whom" rule true?** (`docs/WAKERS.md`) Checked against
   kernel-call events, which the analyser never reads: 1,247 of 1,247
   (semaphore posts, mutex unlocks, condition-variable signals, message-queue
   sends and message replies).
4. **Is the trace read correctly and completely?** (`docs/CROSSCHECK.md`)
   QNX's `traceprinter` decodes the same `.kev` files with different code.
   All 313,058 thread events of the 21 recordings match ours exactly, and
   none of them lost an event. A deliberately naive second method (no
   chains, just overlapping time intervals) gives the same durations. This
   shows our decoding and arithmetic are right. It does not test the
   reasoning about blame; checks 1 to 3 do that.
5. **Is it stable?** (`docs/REPEATS.md`) Each program was captured ten more
   times on fresh runs and graded the same way. Section 9.
6. **Is the "what if it were fixed" number true?** (`docs/WHATIF.md`) Each
   prediction is compared with the fixed twin, really run. Section 13.
7. **What does it do with a damaged trace?** (`docs/LOSS.md`) 1,234 copies
   of the recordings were damaged on purpose. Section 14.
8. **Do its warnings come true?** (`docs/NEARMISS.md`) Each near miss it
   reports was then made to happen on QNX, and the wait it predicted was
   compared with the wait that was measured. Section 17.

Unit tests (51) on tiny hand-made traces check each rule on its own: the
waker is found, a higher-priority thread is not called an inversion,
`pthread_join` is not followed, a two-server message chain is followed to the
end, round-robin sharing is not starvation, a timeout has no waker, hogs on
two CPUs are both named, a delay that touches lost data is not explained,
a thread raised by a lock is not blamed for starvation, the trace recorder
is not listed as a victim, lost data never gives a clean pass, a wait with no
protection is a near miss and a protected one is not, a deadline is lost
when the spare time runs out, and the risk scores multiply as stated.

A side-by-side comparison with Momentics System Profiler is not part of this
work. Checks 3 and 4 are the independent checks instead.

## 8. Try to break it

The five `w*` programs were written together with the analyser. Passing them
only shows it handles the cases its author thought of. So afterwards we
wrote six more (`workloads/heldout.c`), aimed at its weak spots, and ran
them before changing anything:

| Program | What it tests | First result |
|---|---|---|
| `h3_mutex_none` | the same inversion through a mutex with inheritance switched off | correct, 5 of 5 |
| `h6_mixed` | a chain through a message *and then* a semaphore | correct, 5 of 5, full chain |
| `h2_condvar` | a high-priority thread waiting on a condition variable for a slow low-priority producer | correct, 5 of 5, and the advice is about the producer's priority, not the lock |
| `h4_smp` | the inversion with threads free to use both CPUs and one hog per CPU | found 5 of 5, **but only one of the two hogs was named** |
| `h5_rr` | healthy: two equal round-robin threads taking turns | **64 false "starvation" reports**, with advice to "use SCHED_RR" |
| `h1_timeout` | healthy: a wait that ends by timeout | quiet, **but only by luck**: it treated the kernel's clock thread as something the victim depended on |

Reading the code with the same suspicion found one more: the rule that
forgives the instant after a wake-up (the waker is still finishing its
kernel call) had no time limit, so a waker that kept the CPU for a long time
was forgiven too. A hand-made trace with a 1 ms inversion was reported as
nothing.

All four were fixed, each with a unit test that failed first:

* the trace records each thread's scheduling policy; equal-priority sharing
  is only called starvation when the thread holding the CPU is `SCHED_FIFO`;
* a wake-up by the clock thread is a timeout, not a dependency;
* the wake-up forgiveness is limited to 0.5 ms (real ones are about 1 µs,
  the longest we measured was 0.33 ms);
* every thread with a real share of the blame is named.

The grader was tightened too: in a healthy program anything reported is a
false positive, with no exceptions.

Naming both hogs on two CPUs needed a second fix, which the repeat runs
exposed (section 9). A seventh program, `h7_mq`, was added later for POSIX
message queues (a high-priority reader waiting in `mq_receive` for a slow
low-priority sender). It needed one new line: "blocked in mq_receive" is a
wait on another thread. The wake-up rule worked unchanged.

The two-CPU program also corrected one of *our* assumptions. We expected the
inversion to last the full 15 ms each hog burns. In two of 25 rounds the
analyser said about 14.2 ms, and the test failed. The analyser was right:
on two CPUs the low-priority thread is only locked out while *both* hogs
are running, and when one was briefly interrupted it got that CPU. The
program's own stopwatch was shorter by the same amount.

## 9. What the repeat runs taught us

The first time we re-ran every workload five times, several runs "failed".
Looking at why turned out to be the most convincing test of the tool:

* **Our own measurement disturbed the system.** tracelogger was saving the
  trace to the VM's disk. That woke the disk driver (`devb-eide`, priority
  21), which is more important than our priority-20 and priority-10 threads,
  so it really did delay them. The analyser reported it, by name, and every
  delay it reported matched the program's own stopwatch. We fixed the
  *setup*, not the analyser: the trace now goes to RAM (`/dev/shmem`).
* **In a VM, timers can fire a few milliseconds late.** Twice, the low and
  high priority threads woke at the same instant, so the important thread
  got the semaphore first and the bug simply did not happen that round. The
  stopwatch showed a 3 µs wait, and the analyser correctly reported nothing.
  We made the workload start its rounds from "the lock is really taken"
  instead of from the clock alone.
* **So the grader counts what really happened.** "Expected" is no longer a
  fixed 5; it is the number of rounds in which the program's own stopwatch
  says the bug fired. Anything else the analyser reports must also be
  confirmed by the stopwatch, or it counts as a false positive.

Then we went from 5 repeats to 10, with all 21 programs: **231 recordings**
(21 main captures and 210 repeats). The larger number found three more
things that 66 recordings had not:

* **Two hogs, two CPUs, one name.** In 2 of the 10 repeats of `h4_smp` only
  one of the two hogs was named. The low-priority thread had been kept out
  by *both* (one per CPU), but the analyser only looked at the CPU that the
  thread ran on next, and that happened to be the same CPU every round. The
  rule now is: a thread that could not run was kept out by whoever was
  running on *every* CPU it is allowed to use. The trace does not say which
  CPUs a thread may use, so the analyser works it out: QNX never leaves a
  ready thread waiting next to an idle CPU it could use (the longest we saw
  was 0.19 ms), so a thread that once sat ready for more than 0.5 ms beside
  an idle CPU must be pinned away from that CPU.
* **A late job nobody planted.** One repeat of `w4_deadline_miss` had six
  late jobs, not five. The program's own stopwatch agrees that the sixth was
  late. From inside the VM all that can be seen is that the job's own work
  took 11 ms instead of 2, which is what the analyser said. Most likely the
  host paused the VM: we were running the analysis on the host at the same
  time. The grader accepts an extra finding only when the stopwatch confirms
  it, and lists it under "real but not planted".
* **One false alarm, and how it went away.** In one of the ten repeats of
  `h4_smp_fixed` the analyser reported that hog 1 waited 2 ms behind hog 2.
  It was true: with the fix, the low-priority thread borrows priority 30
  and takes one CPU, so for a moment the two equal-priority FIFO hogs have
  one CPU between them. But nobody planted it, the program is listed as
  healthy, and a hog waiting 2 ms is not a problem. By our strict rule that
  is a false positive, and the grader counted it as one.

  The rule was too eager, and we changed it: equal-priority starvation is
  now reported only when one thread holds the CPU for more than 4 ms in one
  go (section 15). A 2 ms wait no longer counts. This rule was changed
  after the false alarm was seen, so the clean score below shows a corrected
  rule. It is not a prediction that came true.

**Final score over 231 recordings:** every planted bug found every time it
fired (all 695 planted delays in the repeats), with the right culprit and chain.
All 132 recordings of healthy or fixed programs report nothing
(`docs/REPEATS.md`).

## 10. What it does not do

* It needs the instrumented kernel and a wide-mode trace (`tracelogger -w`).
* Deadlines are not in a kernel trace. To check deadlines the program has to
  mark its jobs with `TraceEvent()`, as our workloads do.
* With a semaphore or a condition variable it cannot tell "L holds a lock H
  needs" from "L will produce something H is waiting for". Both are reported
  as H being held up through L, which is true, but the right fix differs.
* On several CPUs, every less important thread that held a CPU the victim's
  helper could have used is named. The time is counted once, not once per
  CPU, and which CPUs a thread may use is inferred (section 9), not read
  from the trace.
* The what-if number is a first-order estimate: it removes the time that
  should not be there and keeps everything else as it happened. It does not
  re-run the scheduler, so it cannot see knock-on effects on other threads.
* If the trace lost the very event that begins a wait, that wait cannot be
  listed at all (section 14). The warning at the top of the report still
  says the trace is incomplete.
* It does not look for deadlocks (threads waiting for each other for ever).
* A more important thread using the CPU is never called a bug on its own.
  To the kernel that is correct. The tool reports it only as the reason for
  a missed deadline, and only when the program marks its deadlines.
* An inversion is reported when it cost at least 0.5 ms and at least a
  twentieth of the wait. Smaller ones are left out.
* Delays of the trace recorder itself (`tracelogger`) are not listed unless
  asked for (section 16).
* A near miss can only be found in a wait that is in the recording. A lock
  that was never waited for during the recording stays unseen.
* The prediction for a near miss adds the busy time of one thread to the
  wait. It does not replay the scheduler, and on two CPUs a thread on each is
  needed to hold the low thread up.
* The point of no return is worked out afterwards, from the work the job
  really did. It is an explanation of a recording, not a forecast.
* The risk table is a first draft from one recording. It is not a safety
  analysis and it certifies nothing.
* Tested on QNX 8.0 x86_64 in QEMU with 2 CPUs. Not yet on real hardware.

## 11. See it: the interactive timeline

`python3 -m qla.timeline trace.jsonl.gz -o timeline.html` writes one HTML
file with everything inside it (no server, no internet). Each thread is drawn
like a timing diagram in a chip datasheet:

* a solid bar when it is **running**,
* a hatched bar when it is **ready but has no CPU** (wanting, not having),
* a dark line along the bottom when it is **blocked on another thread**,
* a faint line when it is **sleeping**.

Click a problem on the left: the view jumps to that delay, keeps only the
threads involved, colours the "Why it was late" strip by cause, outlines who
held the CPU, and draws an arrow for each "who woke whom" link of the chain.
Drag to pan, Ctrl+scroll or W/S to zoom, hover anything for details.

Every delay the analyser explains is underlined on its thread's row. Click
one and the side panel answers in plain sentences: why this one was late
(section 12), how long it would have taken with the fix, and what the fixed
program really measured (section 13), with a link to the fixed recording.
Stretches where the trace lost data are greyed out (section 14).

Three more things are on the page:

* **Near misses** have their own cards, marked "not late, not protected".
  The work that nothing protected is drawn striped in red, and the thread
  that could have landed on it is kept on screen (section 17).
* **A late job** gets two lines on the timeline, "already lost here" and
  "deadline", and a small chart of its spare time running down to zero
  (section 18).
* **The risk table** opens from a button at the top (section 19).

## 12. "Why was I late?" in one sentence

The report groups delays by cause, which is right for fixing them. But the
question an engineer asks is about one job: *why was this one late?* So for
every single delay the analyser writes a sentence from the same numbers:

> H_control (priority 30) waited 19.3 ms for a semaphore held by L_logger.
> The work it was waiting for took only 3.9 ms. For 15.4 ms of the wait,
> M_hog (priority 20), which is less important than H_control, kept L_logger
> off the CPU.

Nothing in the sentence is new information. It is the breakdown from section
5 (how many microseconds each cause cost) read out in words: the biggest
cause that should not be there, who was behind it, and what was left.
`python3 -m qla trace.jsonl.gz --stories` prints one for every delay.

## 13. What if it were fixed?

Saying "use a mutex" is advice. Saying "use a mutex and this wait drops from
19.3 ms to 3.9 ms" is a claim that can be checked. The analyser makes that
claim for every delay, from the buggy recording alone:

* **Priority inversion:** take away the time the less important thread held
  the CPU. What is left is the work the victim really had to wait for.
* **Starved by an equal-priority thread:** take away the time that thread
  held the CPU.
* **A job that was late because of either:** the same, and also take away
  the time the thread spent finishing earlier late jobs, because with the
  fix those would not have been late either.
* **A job that was late through its own work:** no priority or lock change
  can help, and the analyser says so, with how much work must be cut.

Then we checked the claim directly: **we applied the fix and ran
the program again.** Every bug has a fixed twin that times itself, and each
prediction is compared with the twin's stopwatch for the same round or the
same job number, over 11 pairs of recordings.

**644 of 655 predictions are within 1 ms of the real fixed run.** The mean
error is 0.06 ms. On average the fix was predicted to save 15.0 ms per
delay, and it really saved 15.0 ms (`docs/WHATIF.md`).

Two things we learned doing it:

* The first version came within half a millisecond only 31 times in 60. A thread that is busy
  catching up on late jobs never goes back to sleep, so it skips the small
  lateness every timer wake-up has on this VM (about 0.8 ms). A healthy run
  has that lateness in every job. The prediction now adds it back, using
  the thread's own on-time jobs in the same recording.
* 1 ms is the right tolerance because it is one timer tick of the VM. A
  thread that wakes on a timer can start up to one tick earlier or later in
  two runs of the same program. Two runs of the twin itself differ by that
  much, and no prediction can be closer to the twin than the twin is to
  itself. The three bugs with no timer inside the wait (`h2_condvar`,
  `h7_mq`, `w2_msg_chain`) show the rule on its own: all 165 predictions
  within 0.7 ms. The 11 misses are rounds in which the two recordings
  really differed, for example the low-priority thread needing 7.9 ms for
  its critical section in one round instead of the usual 4.

## 14. When the trace itself is incomplete

The kernel writes trace events into a fixed number of buffers. If they fill
up faster than `tracelogger` empties them, the kernel throws events away.
An analyser that does not notice will join the events on either side of the
hole as if nothing happened in between, and blame the wrong thread with
full confidence.

The kernel leaves a note when this happens: a control event that says "I
dropped N events". Our `kevdump` keeps those notes, and the analyser turns
each into a **gap**: on that CPU, nothing is known between the last event
before the note and the note itself. Then:

* a delay with any piece inside a gap is reported as **"cannot tell: the
  trace lost data here"**, with how long it was and how many events are
  missing, and no culprit;
* a wait that touches a gap and looks fine is **not cleared**. It is listed
  as "could not be checked", because one lost event is enough to hide a
  real inversion (the test below shows how);
* a late job whose start marker is lost is rebuilt from its end marker,
  which carries the job's own stopwatch time;
* everything away from the gaps is reported as usual, and the report starts
  with a warning that says how much was lost and where.

**How we know it works.** Two ways (`docs/LOSS.md`):

1. *Real loss.* We recorded `w1_sem_inversion` with far too few kernel
   buffers (`traces/lossy/`). In one recording the kernel dropped 9,187
   events in 101 places, in the other 669. QNX's own `traceprinter` counts
   exactly the same numbers of dropped events for those files.
2. *Damage on purpose.* For every recording with a bug, we deleted every
   event in a 1 ms window, moved the window in 1 ms steps across every
   delay, and analysed each damaged copy twice: once with the kernel's
   "I dropped events" note (as a real trace would have), once without it
   (as an analyser that ignores loss would see it). 1,234 damaged copies.

| | With the check | Without it |
|---|---|---|
| Wrong answers (a cause is named and it is not the true one) | **0** | 95, in 40 copies |
| Honest "cannot tell" | 693 | 0 |
| Delays that vanished with no warning | 0 | 193 |
| Delays not listed because the event that starts them was deleted | 38 | (counted above) |

Being careful has a price: 230 of the 693 "cannot tell"s would have come
out right anyway. We think that is the right trade for a tool whose answers
people act on.

This test also found two bugs in our own first version of the check. A
deleted "L runs again" event made the hog look like the thread that woke
the victim, so the wait looked healthy and vanished from the report. That
is why a wait that touches a gap is never cleared. And on two CPUs, a
thread's stale state after a gap made it look pinned to one CPU, so only
one hog was named. Stretches that touch a gap are no longer used as
evidence for pinning.

## 15. Three rules that keep healthy programs quiet

A tool that raises false alarms gets switched off. Three rules exist only to
keep the report empty when nothing is wrong. Each has a unit test.

1. **A thread raised by a lock is doing its job.** One way to prevent
   inversion is a "priority ceiling": while a thread holds the lock, it runs
   at the priority of the most important thread that uses that lock. Seen
   from outside, a thread at the victim's priority is holding the CPU. That
   looks like equal-priority starvation, and it is the opposite: it is the
   protection working. A thread that is above its own usual priority is not
   blamed for that.
2. **Short turns are not starvation.** Equal-priority threads often wait a
   millisecond or two behind each other. Starvation is reported only when
   one thread holds the CPU for more than 4 ms in one go. That is one turn
   under round-robin on QNX, so anything shorter would have happened under
   round-robin too.
3. **A sliver is not the cause.** A thread can be stuck for 1,500 ms for
   some other reason, with one millisecond of priority inversion somewhere
   in the middle. Calling that "priority inversion" would send the reader
   the wrong way. An inversion must be at least a twentieth of the wait to
   be named as its cause.

## 16. A yes or no for a build, and the recorder itself

Two small things make the tool usable outside a demo.

**Pass or fail.** `qla recording.jsonl.gz --check` prints one line per
problem and ends with an exit code a build script can test: 0 means nothing
found, 1 means a root cause was found, 3 means nothing was found but the
recording lost data, so it is not a clean pass. A tool that said "pass" on a
recording with holes in it would be worse than no tool.

**The recorder is not the patient.** `tracelogger`, the program that makes
the recording, runs at low priority so that it does not disturb the system.
That means it often waits behind the programs it is recording. In 7 of our
21 programs the report listed "tracelogger was starved". True, and useless:
that delay exists only because we were measuring. The recorder's own delays
are now left out of the report, with one line saying how many
(`--include-recorder` shows them). If the recorder ever delays *your*
threads, it is still named as the culprit.

## 17. The delay that has not happened yet

In 1997 the Mars Pathfinder lander kept restarting itself on Mars. The cause
was a priority inversion. The engineers later said that one or two such
restarts had happened in the months of testing before launch. They could not
be repeated or explained, so the team moved on. The bug was in the program
the whole time. It only needed three threads to line up in one unlucky way.

Every check so far is about a delay that is in the recording. This part is
about that other kind: the bug that is in the program and did not fire while
we were recording.

**The rule.** An important thread H waits for another thread L. While H
waits, L is doing the work H is waiting for. Look at the priority L has
during that work:

* L runs at H's priority. QNX lent it H's priority (a mutex with priority
  inheritance, or a server working for its client). Nothing can get in
  between. Safe.
* L still runs at its own, lower priority. Nothing protects it. Any thread
  with a priority between the two that becomes busy at that moment takes the
  CPU from L, and H waits that much longer. H was on time only because no
  such thread happened to be busy just then. That is a **near miss**.

For the drone, in a run where nothing was late, the report says:

> motor_control (priority 30) waits for flight_recorder (priority 10) through
> a semaphore. Any thread with a priority from 11 to 29 that is busy at that
> moment takes the CPU from flight_recorder. video_encoder (priority 20)
> works for up to 15.8 ms at a time. Here the closest it came was 38 ms after
> a wait. If it lands in one, motor_control waits about 19.6 ms. Its jobs had
> as little as 2.8 ms to spare, so that job would finish about 13 ms after
> its 10 ms deadline.

**What it predicts.** A thread in that band that is busy for B ms during the
wait makes the wait B ms longer. So the new wait is the wait seen in the
quiet recording plus B. The detector takes B from the threads that are
already in the recording: the longest stretch of work each one did.

**A warning is only worth something if it comes true. So we made it happen**
(`docs/NEARMISS.md`), in two ways.

1. *With a thread that was not there.* `qla_provoke` is a small program for
   QNX (`workloads/qla_provoke.c`). It starts the program under test and
   watches its threads. Each time the important thread is waiting for the
   low one, it is busy for 5 ms at a priority inside the band. The detector
   prints the arguments for it, so nothing is typed in by hand. Ten quiet
   recordings, six provoked runs each: **291 of 300 predicted waits were
   within 1 ms of the wait that was then measured.** For the drone the
   prediction was 8.7 ms and the provoked runs measured 8.4 to
   9.6 ms.
2. *With the program's own thread.* The detector names the thread that could
   land in the wait and takes its longest stretch of work. The original
   buggy program is exactly that case, and we already had its recordings.
   **361 of 385 predictions were within 1 ms.**

The drone gives one more check. Its `motor_control` has a 10 ms deadline, and
in the quiet run its jobs had 2.8 ms to spare. Five more milliseconds of
waiting is more than that, so the detector predicted a missed deadline.
In the provoked runs **30 of 30 jobs missed it.**

**False alarms.** In the 111 recordings of our healthy programs that are
protected (a mutex with priority inheritance, or a server that takes on its
client's priority) the detector reported nothing.

**It also flagged two programs we had listed as fixed.** `h2_condvar_fixed`
and `h7_mq_fixed` run the low thread at priority 25, above the one busy
thread in the program (priority 20). The important thread is at 30. The
detector reported, in all 22 recordings of the two, that priorities 26 to 29
can still get in between. We provoked that too, and it happened as
predicted. Raising a priority narrowed the gap. It did not close it.

**What it cannot know.** With a semaphore, a condition variable or a message
queue, the recording does not say whether L "holds a lock" or "will hand
over data". The detector only claims that H's timing depends on L, which is
true in both cases. And when the weak spot did turn into a real inversion
in the recording, it is a root cause, and the ordinary report has it.

In a build, `qla recording.jsonl.gz --check` prints a near miss as a `RISK`
line and still passes. With `--strict` a near miss fails the build.

## 18. The point of no return

A late job is usually described by one number: how late it finished. That
hides when things went wrong. Think of a train connection. You see the train
leave at 10:00, but you had already missed it at 9:53, when you were still
stuck in traffic too far away to make it.

A job has a deadline and some work of its own to do. At any instant it has
some **spare time**:

    spare time = time until the deadline - work it still has to do

While the job is working, its spare time stays the same. While it waits for
anything, its spare time runs down. The instant it reaches zero is the
**point of no return**. From then on the deadline cannot be met, even if the
job got the CPU at once and kept it. For the drone:

> Job 2: The deadline passed 10.0 ms after the job's release, but it was
> already lost at 6.7 ms: with 3.3 ms of work still to do, it could not have
> finished in time even with the CPU to itself. At that moment video_encoder
> (priority 20), a less important thread, was holding up work the job was
> waiting for.

**Why it matters.** One number hides when things went wrong. Early delays
only eat spare time, and the job can still be saved. The report names what
was happening at the point of no return. If something else had used up most
of the spare time before that, it names that too.

Two special cases:

* **Lost before it began.** If the job's own work is longer than its
  deadline, it never had any spare time. The report says so, and says that
  no change of priority can save it (`w4_deadline_miss`).
* **Still finishing the last job.** Time a thread spends on an earlier job
  that was already late is not this job's work. It counts as waiting.

"Work it still has to do" is taken from the recording afterwards: it is the
CPU time the job really used from that instant until it finished.

The same sum for jobs that were on time gives their **margin**: the spare
time left at the finish. A thread whose closest job had less than a quarter
of its deadline left is listed as a **close call**.

## 19. One table for every weakness

Car makers list the ways a part can fail and give each one three scores: how
bad it is, how often it happens, and how hard it is to notice before it does
harm. The three are multiplied, and the highest numbers are fixed first. The
method is called FMEA (failure mode and effects analysis).

`qla recording.jsonl.gz --risk` drafts the timing rows of such a table from
a real recording. A row is a root cause that is happening, a near miss that
is waiting to happen, or a close call. Each score is 1, 2 or 3:

| Score | 1 | 2 | 3 |
|---|---|---|---|
| **How bad** (a wait) | less than 1.5 times as long as needed | 1.5 times or more | 3 times or more, or a deadline would be missed |
| **How bad** (a late job) | late by less than a tenth of the deadline | by a tenth or more | by half or more |
| **How bad** (a close call) | a tenth of the deadline or more was left | less than a tenth was left | |
| **How often** (a wait that is happening) | less than once in 10 seconds | less than once a second | once a second or more |
| **How often** (late jobs, close calls) | under 1% of the jobs | 1% or more | 10% or more |
| **How often** (waiting to happen) | the unprotected moment is open under 1% of the time | 1% or more | 10% or more |
| **How hidden** | shows in any test run | shows in some jobs only, or one slower run would show it | did not show at all: a test of this recording passes |

Score = how bad x how often x how hidden. 12 or more is red, 6 to 11 is
amber, less is yellow.

A weakness that hides scores higher than one that any test would catch. That
is on purpose: the hidden one is the one that gets shipped. For the drone's
quiet run the one row is red with 18 points (bad 3, often 2, hidden 3), even
though nothing was late in that recording.

The rules are simple so that a reader can check every number. **The table is
a starting point for an engineer. It is not a safety analysis and it
certifies nothing**: it only knows what one recording shows.

## Glossary

* **Near miss**: a wait that was on time in this recording, with nothing
  protecting it from getting longer.
* **Spare time**: the time until a job's deadline, minus the work the job
  still has to do.
* **Point of no return**: the instant a job's spare time reaches zero.
* **Close call**: a job that met its deadline with little time to spare.
* **Thread**: one task inside a program. A system runs many at once.
* **CPU**: the processor. A thread is running on one, or waiting.
* **Kernel**: the core of the operating system. It decides which thread
  runs on which CPU.
* **Trace** (a `.kev` file): a recording of everything the kernel did.
* **Lock**: a way for threads to take turns with shared data. One holds it,
  the others wait. A **mutex** is a lock with an owner. A **semaphore** is
  a counter with no owner. A **condition variable** and a **message queue**
  are ways to wait for another thread to hand something over.
* **Deadline**: the time by which a piece of work must be finished.

* **Priority**: a number (higher = more important). The QNX scheduler always
  runs the highest-priority READY thread.
* **SCHED_FIFO**: a thread keeps the CPU until it blocks or a *higher*
  priority thread wants it.
* **Priority inversion**: an important thread waits because a less important
  thread is running.
* **Priority inheritance**: QNX's fix for mutexes: the mutex owner is boosted
  to the waiter's priority. Semaphores have no owner, so they do not get it.
* **Priority float**: QNX's message-passing version of the same idea: the
  server runs at the client's priority. `_NTO_CHF_FIXED_PRIORITY` turns it off.
* **Priority ceiling**: another fix for mutexes: whoever holds the lock runs
  at the priority of the most important thread that ever uses it.
* **Round-robin** (`SCHED_RR`): threads of equal priority take turns. On
  QNX one turn (a "timeslice") is 4 ms.
* **Deadlock**: two threads each wait for the other, so neither ever runs.
