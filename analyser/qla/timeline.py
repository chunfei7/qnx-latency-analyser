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

from . import analyse, model, report, trace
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
    focus = {f.victim[0] for g in groups for f in g["findings"]}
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
    for d, g in zip(causes, groups):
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
                                                "why", "fix", "cause")} | {"occurrences": occ})

    return {"trace": os.path.basename(tr.path).replace(".jsonl.gz", "").replace(".jsonl", ""),
            "events": tr.n_raw, "cpus_n": tr.cpu_num, "duration": us(m.t_end),
            "states": {str(k): v for k, v in STATE_NAMES.items()},
            "dependency": sorted(DEPENDENCY_STATES), "running": RUNNING, "ready": READY,
            "markers_names": {str(k): v for k, v in MARKERS.items()},
            "threads": threads, "cpus": cpus, "markers": markers, "findings": findings}


def render(path: str, opt: analyse.Options | None = None) -> str:
    tr = trace.load(path)
    m = model.build(tr)
    groups = report.group(analyse.analyse(m, opt or analyse.Options()))
    causes = [report.describe(m, g) for g in groups]
    data = build_data(m, causes, groups)
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    html = open(TEMPLATE, encoding="utf-8").read()
    return html.replace("__TITLE__", data["trace"]).replace("__DATA__", blob)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="qla.timeline")
    ap.add_argument("trace")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args(argv)
    open(a.out, "w", encoding="utf-8").write(render(a.trace))
    print("wrote", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
