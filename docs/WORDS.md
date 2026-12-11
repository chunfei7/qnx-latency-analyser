# Words used in this project

A short word list for readers who are new to QNX or to real-time systems.
Back to the [README](../README.md).

| Word | What it means |
|---|---|
| QNX | An operating system for machines that must react on time, such as cars, robots and medical devices. |
| Thread | One task inside a program. A system runs many of them at once. |
| Priority | A number that says how important a thread is. When two threads want the processor, QNX gives it to the one with the higher number. |
| CPU | The processor. A thread is either running on one or waiting for one. |
| ms | Millisecond: one thousandth of a second. A microsecond is a thousand times shorter. |
| Lock | A way for threads to take turns with shared data. One thread holds the lock, the others wait. A **mutex** and a **semaphore** are two kinds of lock. |
| Priority inversion | An important thread is stuck waiting behind a less important one. |
| Priority inheritance | The cure for priority inversion. While an important thread waits for a lock, the thread that holds the lock borrows its priority, so no thread in between can push in. QNX does this for a mutex. It cannot do it for a semaphore, because a semaphore does not record who holds it. |
| Deadline | The time by which a piece of work must be finished. |
| Job | One round of a thread's repeating work, from the moment it is due to start (its release) until it is done. |
| Root cause | The thing that started a delay, as opposed to what only followed from it. |
| Near miss | A wait that was on time in this recording, with nothing to stop it from getting longer. |
| Kernel | The core of the operating system. It decides which thread runs. |
| Trace, or `.kev` file | A recording of everything the kernel did, made with QNX's `tracelogger`. Recording needs the *instrumented* kernel, the version of the QNX kernel that can make recordings. |
| Event | One line of a recording: one step the kernel took. |
| Emulator, or virtual machine | A program that plays the part of another computer. Here the emulator QEMU plays the computer that QNX runs on. |
