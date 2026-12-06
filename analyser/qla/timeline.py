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

from . import analyse, model, report, trace, whatif
from .model import DEPENDENCY_STATES
from .trace import (READY, RUNNING, STATE_NAMES, UEV_JOB_BEGIN, UEV_JOB_END,
                    UEV_WAIT_BEGIN, UEV_WAIT_END)

TEMPLATE = os.path.join(os.path.dirname(__file__), "timeline_template.html")
MARKERS = {UEV_JOB_BEGIN: "job start", UEV_JOB_END: "job end",
           UEV_WAIT_BEGIN: "wait start", UEV_WAIT_END: "wait end"}


def build_data(m: model.Model, causes: list[dict], groups: list[dict]) -> dict:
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
            occ.append({"start": us(f.start), "end": us(f.end), "info": o, "pieces": pieces,
                        "chain": chain, "totals": {k: dur(v) for k, v in f.detail.get("totals", {}).items()}})
        findings.append({k: d.get(k) for k in ("kind", "title", "victim", "victim_prio", "culprit",
                                                "culprit_prio", "count", "lost_us", "chain", "what",
                                                "why", "fix", "cause", "whatif", "suspected", "checked")}
                        | {"occurrences": occ})

    return {"trace": os.path.basename(tr.path).replace(".jsonl.gz", "").replace(".jsonl", ""),
            "events": tr.n_raw, "cpus_n": tr.cpu_num, "duration": us(m.t_end),
            "states": {str(k): v for k, v in STATE_NAMES.items()},
            "dependency": sorted(DEPENDENCY_STATES), "running": RUNNING, "ready": READY,
            "markers_names": {str(k): v for k, v in MARKERS.items()},
            "threads": threads, "cpus": cpus, "markers": markers, "findings": findings,
            # stretches where the kernel dropped events: [start, end, cpu, events dropped]
            "gaps": [[us(s), us(e), c, n] for s, e, c, n in tr.gaps],
            "events_dropped": sum(g[3] for g in tr.gaps), "loss_known": tr.loss_known,
            "damaged": tr.header.get("damaged_on_purpose")}


def data_for(path: str, opt: analyse.Options | None = None) -> dict:
    tr = trace.load(path)
    m = model.build(tr)
    groups = report.group(analyse.analyse(m, opt or analyse.Options()))
    causes = [report.describe(m, g) for g in groups]
    return build_data(m, causes, groups)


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
        name = data["trace"]
        datas[name], where[name] = data, p
        spec = os.path.join(expected_dir or "", name + ".json")
        if expected_dir and os.path.exists(spec):
            specs[name] = json.load(open(spec))
        what = specs.get(name, {}).get("planted", "")
        num, _, rest = name.partition("_")
        label = "%s %s" % (num, rest.replace("_", " "))
        if data["gaps"] or data["damaged"]:
            label = "lossy: " + label
            what = ("%s, with %s" % (num, data["damaged"])) if data["damaged"] else \
                "%s recorded with too few kernel trace buffers on purpose" % num
            data["what"] = what
        # a fixed twin is reached from its bug's page, not from the top bar
        traces.append({"name": name, "label": label, "what": what,
                       "twin_of": specs.get(name, {}).get("twin_of")})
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
