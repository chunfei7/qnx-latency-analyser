"""Timing risk table: every timing weakness of one recording, scored.

    python3 -m qla.risk recording.jsonl.gz [--md table.md]

Car makers list the ways a part can fail and give each one three scores: how
bad it is, how often it occurs, and how hard it is to notice before it does
harm (the method is called FMEA). The three scores are multiplied, and the
highest products are fixed first. This module drafts the timing rows of such
a table from a real recording.

A row is one of:
  happening          a root cause the analyser found in the recording
  waiting to happen  a near miss (nearmiss.py): nothing was late, by luck
  close call         a job that met its deadline with little time to spare

Each score is 1, 2 or 3. The rules are simple on purpose, so that a reader can
check every number:

  How bad
    late job:     time over the deadline: more than half the deadline 3,
                  more than a tenth 2, otherwise 1
    a wait:       how many times longer the wait is than it needs to be:
                  3 times or more 3, 1.5 times or more 2, otherwise 1
    close call:   spare time left: under a tenth of the deadline 2, otherwise 1
  How often
    happening:    how many times per second of the busy part of the recording:
                  1 or more 3, 0.1 or more 2, otherwise 1
    waiting:      how much of that time the unprotected moment is open:
                  a tenth or more 3, a hundredth or more 2, otherwise 1
    close call:   share of the thread's jobs that were that close:
                  a tenth or more 3, a hundredth or more 2, otherwise 1
  How hidden
    1  it shows in any test run (it happened every time it could)
    2  it shows in some runs, or one slower run would show it
    3  it did not show at all: a test of this recording passes

  Score = bad x often x hidden.  12 or more: red.  6 to 11: amber.  Less: yellow.

This is a starting point for an engineer. It is not a safety analysis and it
certifies nothing: it only knows what one recording shows.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import analyse, model, nearmiss, noreturn, report, trace

CLOSE_CALL_SHARE = noreturn.CLOSE_SHARE     # a close call: less than this share of the deadline left
COLOURS = [(12, "red"), (6, "amber"), (0, "yellow")]
SQUARE = {"red": "\U0001F7E5", "amber": "\U0001F7E7", "yellow": "\U0001F7E8"}
STATUS_WORDS = {"happening": "happening", "waiting": "waiting to happen", "close": "close call"}


def _ms(us: float) -> str:
    return "%.1f ms" % (us / 1000)


def _level(value: float, high: float, mid: float) -> int:
    return 3 if value >= high else 2 if value >= mid else 1


def _busy_seconds(m, occurrences) -> float:
    """Length of the part of the recording in which this thing goes on, in seconds."""
    tr = m.trace
    at = sorted(o["at_ms"] for o in occurrences)
    if len(at) < 2:
        return max(tr.us(m.t_end - tr.t0) / 1e6, 1e-9)
    period = (at[-1] - at[0]) / (len(at) - 1)
    return max((at[-1] - at[0] + period) / 1000, 1e-9)


def rows(m, causes: list[dict], misses: list[dict], calls: list[dict]) -> list[dict]:
    out = []
    late_threads = set()
    for d in causes:
        if d["kind"] == "cannot_tell":
            continue
        occ = d["occurrences"]
        per_s = len(occ) / _busy_seconds(m, occ)
        often = _level(per_s, 1.0, 0.1)
        often_words = "%d time%s, %.1f a second" % (len(occ), "" if len(occ) == 1 else "s", per_s)
        hidden, hidden_words = 1, "shows in any test run"
        if d["kind"] == "deadline_miss":
            late_threads.add(d["victim"])
            over = max(o["response_us"] - o["deadline_us"] for o in occ)
            dl = occ[0]["deadline_us"]
            bad = _level(over / dl, 0.5, 0.1)
            bad_words = "finished up to %s after a %s deadline" % (_ms(over), _ms(dl))
            call = next((c for c in calls if c["thread"] == d["victim"]), None)
            if call and call["jobs"]:
                share = call["late"] / call["jobs"]
                often = _level(share, 0.10, 0.01)
                often_words = "%d of %d jobs late" % (call["late"], call["jobs"])
                if share < 0.5:
                    hidden, hidden_words = 2, "shows in some jobs only"
            what = d["title"]
        else:
            key = "waited_us" if d["kind"] == "priority_inversion" else "ready_us"
            worst = max(occ, key=lambda o: o[key])
            need = worst.get("predicted_us")
            if need is None:
                need = worst[key] - worst.get("inversion_us", worst.get("starved_us", 0.0))
            factor = worst[key] / max(need, 100.0)
            bad = _level(factor, 3.0, 1.5)
            bad_words = "waits up to %s where about %s is needed" % (_ms(worst[key]), _ms(need))
            what = d["title"]
        out.append({"status": "happening", "what": what, "who": d["victim"],
                    "trigger": " and ".join([d["culprit"]] + d.get("also", [])) if d.get("culprit") else "its own work",
                    "bad": bad, "bad_words": bad_words, "often": often, "often_words": often_words,
                    "hidden": hidden, "hidden_words": hidden_words, "fix": d.get("fix", "")})
    for d in misses:
        occ = d["occurrences"]
        busy = _busy_seconds(m, occ)
        open_share = sum(o["waited_us"] for o in occ) / 1e6 / busy
        if d["candidates"]:
            c = d["candidates"][0]
            bad = _level(c["would_wait_us"] / max(d["wait_us"], 100.0), 3.0, 1.5)
            bad_words = "would wait about %s where %s is needed" % (_ms(c["would_wait_us"]), _ms(d["wait_us"]))
            if c.get("late_by_us"):
                bad = 3
                bad_words += ", and miss its %s deadline" % _ms(d["deadline"]["deadline_us"])
            trigger = "%s, or any thread with priority %d to %d" % (c["thread"], d["band"][0], d["band"][1])
        else:
            bad = 2
            bad_words = "waits 1 ms longer for every ms such a thread is busy"
            trigger = "any thread with priority %d to %d (none in this recording yet)" % tuple(d["band"])
        out.append({"status": "waiting",
                    "what": "Unprotected wait through %s" % (
                        d["mechanism"] if d["mechanism"] == "message passing" else "a " + d["mechanism"]),
                    "who": d["victim"], "trigger": trigger,
                    "bad": bad, "bad_words": bad_words,
                    "often": _level(open_share, 0.10, 0.01),
                    "often_words": "open %.1f%% of the time (%d times, %s each)" % (
                        100 * open_share, len(occ), _ms(d["wait_us"])),
                    "hidden": 3, "hidden_words": "did not show: this recording passes a test",
                    "fix": d["fix"]})
    for c in calls:
        if (c["margin_us"] is None or c["margin_us"] > CLOSE_CALL_SHARE * c["deadline_us"]
                or c["thread"] in late_threads):
            continue
        tight = max(c.get("tight", 1), 1)
        out.append({"status": "close", "what": "Deadline met with little to spare", "who": c["thread"],
                    "trigger": "anything that costs it another %s" % _ms(c["margin_us"]),
                    "bad": 2 if c["margin_us"] < 0.10 * c["deadline_us"] else 1,
                    "bad_words": "%s to spare of a %s deadline (job %s)" % (
                        _ms(c["margin_us"]), _ms(c["deadline_us"]), c.get("job")),
                    "often": _level(tight / max(c["jobs"], 1), 0.10, 0.01),
                    "often_words": "%d of %d jobs that close" % (tight, c["jobs"]),
                    "hidden": 2, "hidden_words": "on time here; one slower run misses",
                    "fix": "Find what the job waits for (the timeline shows it) or give it more time."})
    for r in out:
        r["score"] = r["bad"] * r["often"] * r["hidden"]
        r["colour"] = next(c for limit, c in COLOURS if r["score"] >= limit)
    out.sort(key=lambda r: -r["score"])
    return out


def for_model(m) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """(risk rows, root causes, near misses, closest calls) of one recording."""
    causes = [report.describe(m, g) for g in report.group(analyse.analyse(m, analyse.Options()))]
    misses = nearmiss.near_misses(m)
    calls = noreturn.job_stats(m)
    late = {d["victim"] for d in causes if d["kind"] == "deadline_miss"}
    close = [c for c in noreturn.closest_calls(m, CLOSE_CALL_SHARE) if c["thread"] not in late]
    return rows(m, causes, misses, calls), causes, misses, close


NOTE = ("A starting point for an engineer, drafted from one recording. It is not a safety analysis "
        "and it certifies nothing.")


def markdown(table: list[dict]) -> str:
    lines = ["| | Status | Weakness | Who suffers | Triggered by | How bad | How often | How hidden | Score | Fix |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in table:
        lines.append("| %s | %s | %s | `%s` | %s | **%d** %s | **%d** %s | **%d** %s | **%d** | %s |" % (
            SQUARE[r["colour"]], STATUS_WORDS[r["status"]], r["what"], r["who"], r["trigger"],
            r["bad"], r["bad_words"], r["often"], r["often_words"], r["hidden"], r["hidden_words"],
            r["score"], r["fix"]))
    if not table:
        lines.append("| | | No timing weakness found in this recording | | | | | | | |")
    lines += ["", "Score = how bad x how often x how hidden, each from 1 to 3. "
              "Red is 12 or more, amber 6 to 11, yellow below 6. " + NOTE]
    return "\n".join(lines)


def text(table: list[dict]) -> str:
    if not table:
        return "TIMING RISK TABLE\n    No timing weakness found in this recording."
    lines = ["TIMING RISK TABLE  (score = how bad x how often x how hidden, each 1 to 3)"]
    for r in table:
        lines += ["  %-6s %2d  %s: %s" % (r["colour"].upper(), r["score"],
                                          STATUS_WORDS[r["status"]].upper(), r["what"]),
                  "             who suffers: %s    triggered by: %s" % (r["who"], r["trigger"]),
                  "             how bad %d: %s" % (r["bad"], r["bad_words"]),
                  "             how often %d: %s" % (r["often"], r["often_words"]),
                  "             how hidden %d: %s" % (r["hidden"], r["hidden_words"])]
    lines.append("  " + NOTE)
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.risk", description="Timing risk table of one recording")
    ap.add_argument("trace")
    ap.add_argument("--md", help="write the table as markdown to this file")
    ap.add_argument("--json", help="write the rows as JSON to this file")
    a = ap.parse_args(argv)
    m = model.build(trace.load(a.trace))
    table = for_model(m)[0]
    print(text(table))
    if a.md:
        with open(a.md, "w", encoding="utf-8") as f:
            f.write("# Timing risk table: %s\n\n%s\n" % (a.trace.split("/")[-1], markdown(table)))
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"trace": a.trace, "rows": table}, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
