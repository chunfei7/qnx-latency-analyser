"""Export a trace and its findings as one self-contained interactive HTML page.

    python3 -m qla.timeline ../traces/w1_sem_inversion.jsonl.gz -o w1.html

The page needs no server and no internet: data, styles and script are all
inside the file, so it can be opened straight from disk or attached to a bug
report.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

from . import analyse, model, nearmiss, noreturn, report, risk, trace, whatif
from .model import DEPENDENCY_STATES
from .trace import (READY, RUNNING, STATE_NAMES, UEV_JOB_BEGIN, UEV_JOB_END,
                    UEV_WAIT_BEGIN, UEV_WAIT_END)

TEMPLATE = os.path.join(os.path.dirname(__file__), "timeline_template.html")
MARKERS = {UEV_JOB_BEGIN: "job start", UEV_JOB_END: "job end",
           UEV_WAIT_BEGIN: "wait start", UEV_WAIT_END: "wait end"}


def build_data(m: model.Model, causes: list[dict], groups: list[dict], misses: list[dict] = (),
               table: list[dict] = (), calls: list[dict] = ()) -> dict:
    tr = m.trace
    us = lambda t: round((t - tr.t0) * 1e6 / tr.cycles_per_sec, 2)
    dur = lambda c: round(c * 1e6 / tr.cycles_per_sec, 2)

    involved = set()
    for g in groups:
        for f in g["findings"]:
            for p in f.pieces:
                involved.add(p.thread)
                if p.culprit:
                    involved.add(p.culprit)
            involved.add(f.victim)
    focus = {f.victim[0] for g in groups if not g.get("unchecked") for f in g["findings"]}
    if not focus:   # nothing found: focus on whoever wrote user events
        for ev in tr.user_events:
            for sp, s, e in m.cpu_slice(ev.cpu, ev.t, ev.t + 1):
                focus.add(sp.key[0])

    keys = []
    for key, tl in m.threads.items():
        if m.is_idle(key):
            continue
        ran = any(iv.state == RUNNING for iv in tl.intervals)
        if ran or key in involved:
            keys.append(key)

    def base_prio(tl):
        c = Counter(iv.prio for iv in tl.intervals if iv.state == RUNNING and iv.prio is not None)
        return c.most_common(1)[0][0] if c else None

    # the victim's process first, then named processes, then short-lived unnamed ones
    keys.sort(key=lambda k: (k[0] not in focus, k[0] not in tr.process_names, tr.pname(k[0]),
                             -(base_prio(m.threads[k]) or 0), k[1]))
    index = {k: i for i, k in enumerate(keys)}

    threads = []
    for k in keys:
        tl = m.threads[k]
        flat = []
        for iv in tl.intervals:
            flat += [us(iv.start), us(iv.end), iv.state, iv.prio if iv.prio is not None else -1,
                     index.get(iv.waker, -1) if iv.waker else -1]
        threads.append({"proc": tr.pname(k[0]), "name": tr.tname(k), "pid": k[0], "tid": k[1],
                        "prio": base_prio(tl), "focus": k[0] in focus, "iv": flat})

    cpus = []
    for cpu in sorted(m.cpus):
        flat = []
        for sp in m.cpus[cpu]:
            flat += [us(sp.start), us(sp.end), index.get(sp.key, -1), sp.prio if sp.prio is not None else -1]
        cpus.append(flat)

    markers = []
    for ev in tr.user_events:
        if ev.code in MARKERS:
            for sp, s, e in m.cpu_slice(ev.cpu, ev.t, ev.t + 1):
                if sp.key in index:
                    markers += [us(ev.t), index[sp.key], ev.code, ev.a, ev.b]

    findings = []
    # "could not be checked" entries last, the program under test before the rest of the system
    order = sorted(range(len(groups)), key=lambda i: (bool(groups[i].get("unchecked")),
                                                      bool(groups[i].get("unchecked"))
                                                      and groups[i]["victim"][0] not in focus))
    for d, g in ((causes[i], groups[i]) for i in order):
        occ = []
        for f, o in zip(g["findings"], d["occurrences"]):
            pieces = []
            for p in f.pieces:
                pieces.append([us(p.start), us(p.end), index.get(p.thread, -1), p.category,
                               index.get(p.culprit, -1) if p.culprit else -1, p.depth])
            chain = [index.get(k, -1) for k in f.detail.get("chain", [f.victim])]
            if o.get("no_return"):         # when the deadline was lost, on the page's own clock
                o["no_return"]["lost_us"] = us(o["no_return"].pop("lost_at"))
            occ.append({"start": us(f.start), "end": us(f.end), "info": o, "pieces": pieces,
                        "chain": chain, "totals": {k: dur(v) for k, v in f.detail.get("totals", {}).items()}})
        findings.append({k: d.get(k) for k in ("kind", "title", "victim", "victim_prio", "culprit",
                                                "culprit_prio", "count", "lost_us", "chain", "what",
                                                "why", "fix", "cause", "whatif", "suspected", "checked")}
                        | {"occurrences": occ})

    # Near misses are shown like findings: the same view, another colour.
    for d in misses:
        low = tuple(d["low_key"])
        cand = d["candidates"][0] if d["candidates"] else None
        ckey = tuple(cand["key"]) if cand else None
        bursts = [bp for bp in nearmiss._busy_periods(m, ckey)
                  if tr.us(bp[2]) >= nearmiss.MIN_BURST_US] if ckey else []
        occ = []
        for o in d["occurrences"]:
            pieces, tot = [], Counter()
            for p in o["pieces"]:
                cat = p.category
                if (p.depth >= 1 and p.kind == "running" and p.thread == low
                        and p.prio is not None and p.prio <= d["victim_prio"] - 2):
                    cat = "exposed"        # the work the victim waits for, with nothing protecting it
                pieces.append([us(p.start), us(p.end), index.get(p.thread, -1), cat,
                               index.get(p.culprit, -1) if p.culprit else -1, p.depth])
                tot[cat] += p.dur
            # the nearest stretch of work of the thread that could have landed in this wait
            near = None
            if bursts:
                gap = lambda b: max(b[0] - o["end"], o["start"] - b[1], 0)
                b = min(bursts, key=gap)
                if tr.us(gap(b)) < 150000:
                    near = [us(b[0]), us(b[1]), dur(gap(b)), b[0] >= o["end"]]
            occ.append({"start": us(o["start"]), "end": us(o["end"]),
                        "info": {"at_ms": o["at_ms"], "waited_us": o["waited_us"],
                                 "exposed_us": o["exposed_us"], "near_burst": near},
                        "pieces": pieces, "chain": [index.get(tuple(k), -1) for k in d["chain_keys"]],
                        "also": [index[ckey]] if ckey in index else [],
                        "totals": {k: dur(v) for k, v in tot.items()}})
        findings.append({"kind": "near_miss", "title": "Near miss through %s" % (
                             d["mechanism"] if d["mechanism"] == "message passing" else "a " + d["mechanism"]),
                         "victim": d["victim"], "victim_prio": d["victim_prio"], "culprit": None,
                         "low": d["low_name"], "low_prio": d["low_prio"], "band": d["band"],
                         "count": d["count"], "lost_us": 0, "wait_us": d["wait_us"], "chain": d["chain"],
                         "what": nearmiss.story(d), "why": d["why"], "fix": d["fix"],
                         "candidate": {k: cand[k] for k in ("name", "prio", "burst_us", "would_wait_us")}
                         if cand else None,
                         "provoke": d["provoke"], "occurrences": occ})

    return {"trace": os.path.basename(tr.path).replace(".jsonl.gz", "").replace(".jsonl", ""),
            "events": tr.n_raw, "cpus_n": tr.cpu_num, "duration": us(m.t_end),
            "states": {str(k): v for k, v in STATE_NAMES.items()},
            "dependency": sorted(DEPENDENCY_STATES), "running": RUNNING, "ready": READY,
            "markers_names": {str(k): v for k, v in MARKERS.items()},
            "threads": threads, "cpus": cpus, "markers": markers, "findings": findings,
            "risk": list(table), "risk_note": risk.NOTE,
            "close_calls": [noreturn.close_call_sentence(c) for c in calls],
            # stretches where the kernel dropped events: [start, end, cpu, events dropped]
            "gaps": [[us(s), us(e), c, n] for s, e, c, n in tr.gaps],
            "events_dropped": sum(g[3] for g in tr.gaps), "loss_known": tr.loss_known,
            "damaged": tr.header.get("damaged_on_purpose")}


def data_for(path: str, opt: analyse.Options | None = None) -> dict:
    tr = trace.load(path)
    m = model.build(tr)
    groups = report.group(analyse.analyse(m, opt or analyse.Options()))
    causes = [report.describe(m, g) for g in groups]
    misses = nearmiss.near_misses(m, opt, keep_pieces=True)
    all_calls = noreturn.job_stats(m)
    late = {d["victim"] for d in causes if d["kind"] == "deadline_miss"}
    calls = [c for c in noreturn.closest_calls(m, noreturn.CLOSE_SHARE) if c["thread"] not in late]
    return build_data(m, causes, groups, misses, risk.rows(m, causes, misses, all_calls), calls)


def _page(title: str, data, traces: list) -> str:
    j = lambda o: json.dumps(o, separators=(",", ":")).replace("</", "<\\/")
    html = open(TEMPLATE, encoding="utf-8").read()
    return (html.replace("__TITLE__", title).replace("__DATA__", j(data))
            .replace("__TRACES__", j(traces)))


def render(path: str, opt: analyse.Options | None = None) -> str:
    data = data_for(path, opt)
    return _page(data["trace"], data, [])


def site(paths: list[str], out_dir: str, expected_dir: str | None = None) -> None:
    """Several traces in one folder: index.html plus data/<trace>.json, picked by #trace."""
    os.makedirs(os.path.join(out_dir, "data"), exist_ok=True)
    traces, datas, where, specs = [], {}, {}, {}
    for p in paths:
        data = data_for(p)
        if os.path.basename(os.path.dirname(os.path.abspath(p))) == "provoked":
            data["trace"] += "_provoked"   # same file name as the quiet recording it was made from
        name = data["trace"]
        datas[name], where[name] = data, p
        # the description of a recording: expected/<name>.json, or a file of
        # that name next to the recording itself (traces/demo/)
        for spec in (os.path.join(expected_dir or "", name + ".json"),
                     os.path.join(os.path.dirname(p), name + ".json")):
            if (expected_dir or spec.startswith(os.path.dirname(p))) and os.path.exists(spec):
                specs[name] = json.load(open(spec))
                break
        what = specs.get(name, {}).get("planted", "")
        num, _, rest = name.partition("_")
        label = "%s %s" % (num, rest.replace("_", " "))
        if data["gaps"] or data["damaged"]:
            label = "lossy: " + label
            what = ("%s, with %s" % (num, data["damaged"])) if data["damaged"] else \
                "%s recorded with too few kernel trace buffers on purpose" % num
            data["what"] = what
        # A fixed twin is reached from its bug's page, not from the top bar. So
        # are the runs in which a bug did not fire (_lucky) and the runs in
        # which a near miss was made to happen (_provoked). The drone's stay.
        hidden = name.endswith("_provoked") or (name.endswith("_lucky") and not name.startswith("demo"))
        if name.endswith("_lucky"):
            what = "the bug of %s is in the program, but it does not fire in this run" % name[:-6]
        traces.append({"name": name, "label": label, "what": what, "hidden": hidden,
                       "twin_of": specs.get(name, {}).get("twin_of")})
    for name, data in datas.items():
        if name.endswith("_lucky") and name[:-6] in datas:
            data["lucky_of"] = name[:-6]
            datas[name[:-6]]["lucky"] = name
        quiet = name[:-9] if name.endswith("_provoked") else None
        if quiet in datas:
            near = next((f for f in datas[quiet]["findings"] if f["kind"] == "near_miss"), None)
            got = [o["info"]["waited_us"] for f in data["findings"]
                   if f["kind"] == "priority_inversion" and "qla_provoke" in (f.get("culprit") or "")
                   for o in f["occurrences"]]
            if near:
                p = near["provoke"]
                data["provoked_from"] = {"name": quiet, "victim": near["victim"].split("/")[-1],
                                         "prio": p["prio"], "burst_us": p["burst_us"],
                                         "predicted_us": p["predicted_wait_us"]}
                datas[quiet]["provoked"] = {"name": name, "prio": p["prio"], "burst_us": p["burst_us"],
                                            "predicted_us": p["predicted_wait_us"], "measured_us": got}
    # Link every bug to its fixed twin, and put the twin's own stopwatch time
    # next to each prediction made from the buggy recording.
    for name, spec in specs.items():
        bug = spec.get("twin_of")
        if not bug or bug not in datas:
            continue
        datas[name]["twin_of"] = bug
        datas[name]["fix_applied"] = spec.get("fix_applied", "")
        datas[bug]["twin"] = name
        datas[bug]["fix_applied"] = spec.get("fix_applied", "")
        rows = whatif.compare(where[bug], where[name], specs[bug])
        for fd in datas[bug]["findings"]:
            for o in fd["occurrences"]:
                for r in rows:
                    same_kind = (r["kind"] == fd["kind"]
                                 or (r["kind"] == "overrun" and fd["kind"] == "deadline_miss"))
                    if same_kind and abs(r["at_ms"] - o["info"]["at_ms"]) < 0.001 and r["twin_us"] is not None:
                        o["info"]["twin_us"] = r["twin_us"]
    for name, data in datas.items():
        with open(os.path.join(out_dir, "data", name + ".json"), "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(_page("QNX latency timeline", None, traces))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.timeline")
    ap.add_argument("trace", nargs="+")
    ap.add_argument("-o", "--out", help="write one self-contained HTML file for one trace")
    ap.add_argument("--site", help="write a folder with index.html and data/*.json for several traces")
    ap.add_argument("--expected", help="expected/ folder, to describe each trace in --site mode")
    a = ap.parse_args(argv)
    if a.site:
        site(a.trace, a.site, a.expected)
        print("wrote", os.path.join(a.site, "index.html"))
    elif a.out and len(a.trace) == 1:
        open(a.out, "w", encoding="utf-8").write(render(a.trace[0]))
        print("wrote", a.out)
    else:
        ap.error("give -o FILE with one trace, or --site DIR")
    return 0


if __name__ == "__main__":
    sys.exit(main())
