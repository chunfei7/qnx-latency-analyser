# Build the workloads for the QNX x86_64 VM.  Needs: source ~/qnx800/qnxsdp-env.sh
CC      = qcc -Vgcc_ntox86_64
CFLAGS  = -O1 -g -Wall -Wextra -std=gnu11
PROGS   = w1_sem_inversion w2_msg_chain w3_same_prio_hog w4_deadline_miss w5_control
OUT     = ../build/x86_64

all: $(addprefix $(OUT)/,$(PROGS))

$(OUT)/%: %.c common.c scenarios.c common.h scenarios.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $< common.c scenarios.c

$(OUT):
	mkdir -p $@

clean:
	rm -f $(addprefix $(OUT)/,$(PROGS))
.PHONY: all clean
