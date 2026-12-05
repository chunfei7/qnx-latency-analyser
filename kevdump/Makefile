# Build kevdump for the QNX x86_64 VM.  Needs: source ~/qnx800/qnxsdp-env.sh
CC     = qcc -Vgcc_ntox86_64
CFLAGS = -O2 -g -Wall -Wextra -std=gnu11
OUT    = ../build/x86_64

all: $(OUT)/kevdump

$(OUT)/kevdump: kevdump.c | $(OUT)
	$(CC) $(CFLAGS) -o $@ $< -Wl,-Bstatic -ltraceparser -Wl,-Bdynamic

$(OUT):
	mkdir -p $@

clean:
	rm -f $(OUT)/kevdump
.PHONY: all clean
