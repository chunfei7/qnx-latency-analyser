# Build the workloads for the QNX x86_64 VM.  Needs: source ~/qnx800/qnxsdp-env.sh
CC      = qcc -Vgcc_ntox86_64
CFLAGS  = -O1 -g -Wall -Wextra -std=gnu11
PROGS   = w1_sem_inversion w2_msg_chain w3_same_prio_hog w4_deadline_miss w5_control
# Fixed twins of w1..w4: one source, the program name picks the scenario.
WFIXED  = w1_sem_inversion_fixed w2_msg_chain_fixed w3_same_prio_hog_fixed w4_deadline_miss_fixed
# Held-out scenarios and their fixed twins: one source, chosen by program name.
HELD    = h1_timeout h2_condvar h3_mutex_none h4_smp h5_rr h6_mixed h7_mq \
          h2_condvar_fixed h3_mutex_none_fixed h4_smp_fixed h6_mixed_fixed h7_mq_fixed
OUT     = ../build/x86_64

all: $(addprefix $(OUT)/,$(PROGS) $(WFIXED) $(HELD))

$(addprefix $(OUT)/,$(PROGS)): $(OUT)/%: %.c common.c scenarios.c common.h scenarios.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $< common.c scenarios.c

$(addprefix $(OUT)/,$(WFIXED)): wfixed.c common.c scenarios.c common.h scenarios.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ wfixed.c common.c scenarios.c

$(addprefix $(OUT)/,$(HELD)): heldout.c common.c common.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ heldout.c common.c

$(OUT):
	mkdir -p $@

clean:
	rm -f $(addprefix $(OUT)/,$(PROGS) $(WFIXED) $(HELD))
.PHONY: all clean
