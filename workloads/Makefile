# Build the workloads for the QNX x86_64 VM.  Needs: source ~/qnx800/qnxsdp-env.sh
CC      = qcc -Vgcc_ntox86_64
CFLAGS  = -O1 -g -Wall -Wextra -std=gnu11
PROGS   = w1_sem_inversion w2_msg_chain w3_same_prio_hog w4_deadline_miss w5_control
# Fixed twins of w1..w4: one source, the program name picks the scenario.
WFIXED  = w1_sem_inversion_fixed w2_msg_chain_fixed w3_same_prio_hog_fixed w4_deadline_miss_fixed
# Held-out scenarios and their fixed twins: one source, chosen by program name.
HELD    = h1_timeout h2_condvar h3_mutex_none h4_smp h5_rr h6_mixed h7_mq \
          h2_condvar_fixed h3_mutex_none_fixed h4_smp_fixed h6_mixed_fixed h7_mq_fixed
# The w1 bug and its fix with the threads named like a real device (the demo in the README).
DEMO    = demo_drone demo_drone_fixed demo_drone_lucky
# "Lucky" runs: the buggy program, but the hog works 40 ms later so the bug
# does not fire (see common.h). Input for the near-miss detector.
LUCKY_W = w1_sem_inversion_lucky w2_msg_chain_lucky
LUCKY_H = h2_condvar_lucky h3_mutex_none_lucky h4_smp_lucky h6_mixed_lucky h7_mq_lucky
OUT     = ../build/x86_64

all: $(addprefix $(OUT)/,$(PROGS) $(WFIXED) $(HELD) $(DEMO) $(LUCKY_W) $(LUCKY_H) qla_provoke)

$(OUT)/w1_sem_inversion_lucky: w1_sem_inversion.c common.c scenarios.c common.h scenarios.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ w1_sem_inversion.c common.c scenarios.c

$(OUT)/w2_msg_chain_lucky: w2_msg_chain.c common.c scenarios.c common.h scenarios.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ w2_msg_chain.c common.c scenarios.c

$(addprefix $(OUT)/,$(LUCKY_H)): heldout.c common.c common.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ heldout.c common.c

# The helper that makes a near miss happen on purpose (see qla_provoke.c).
$(OUT)/qla_provoke: qla_provoke.c | $(OUT)
	$(CC) $(CFLAGS) -o $@ qla_provoke.c

$(addprefix $(OUT)/,$(PROGS)): $(OUT)/%: %.c common.c scenarios.c common.h scenarios.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $< common.c scenarios.c

$(addprefix $(OUT)/,$(WFIXED)): wfixed.c common.c scenarios.c common.h scenarios.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ wfixed.c common.c scenarios.c

$(addprefix $(OUT)/,$(DEMO)): demo_drone.c common.c scenarios.c common.h scenarios.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ demo_drone.c common.c scenarios.c

$(addprefix $(OUT)/,$(HELD)): heldout.c common.c common.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ heldout.c common.c

$(OUT):
	mkdir -p $@

clean:
	rm -f $(addprefix $(OUT)/,$(PROGS) $(WFIXED) $(HELD) $(DEMO) $(LUCKY_W) $(LUCKY_H) qla_provoke)
.PHONY: all clean
