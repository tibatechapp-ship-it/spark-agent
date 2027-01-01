#!/usr/bin/env python3
"""Build Kaggle Writeup figures and a draft from real eval/run.py results.

Usage:
  python3 scripts/writeup_report.py --architecture-only --out docs/writeup
  python3 scripts/writeup_report.py --out ~/ple-writeup --sha <40-hex> \
      --run "Opus 5.5=runs/a" --run "Gemini 4 Neon=runs/b" \
      --ablation "No fix rounds=runs/c"

The first --run is the primary run. Scores, tokens, and runtimes come only
from each run's results.json. Qualitative analysis is left as [[FILL: ...]]
markers for the author. Standard library only; --png uses a local Chrome.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "scripts" / "ple_29_tasks_manifest.json"
REPO_URL = "https://github.com/tibatechapp-ship-it/spark-agent"
COLORS = ["#2563eb", "#d97706", "#059669", "#9333ea", "#dc2626", "#0891b2"]
OUTCOMES = [
    ("Solved (>= 0.9)", "#059669"),
    ("Mostly solved (0.5-0.9)", "#65a30d"),
    ("Low score (< 0.5)", "#d97706"),
    ("Zero score", "#dc2626"),
    ("Harness fault", "#7f1d1d"),
    ("Unmeasured", "#6b7280"),
]

DESIGN = """## System design

SPARK treats an engineering task as a small project with a fixed deadline. \
One WebSocket session per task runs a fixed sequence of stages.

- **Orient.** List the project files, detect the discipline, and \
discover any MCP tool servers the task provides.
- **Plan.** A read-only planner lists deliverables and their paths. It wraps \
up at 15% of the task time. In projects with more than 15 files, file text \
is then ranked against the task and the plan with BM25 and reciprocal-rank \
fusion (no embeddings, no network).
- **Work.** The worker computes with code and records key values, with units, \
in an evidence ledger that flags conflicting quantities. It can call 25 \
deterministic solvers across structural, civil, electrical, and mechanical \
engineering, plus a 3D clash check and simulation error metrics. PDF and image drawings \
can be rendered, cropped, and inspected visually, with a text-only fallback, and a document reader exposes comments, tracked changes, and hidden sheets. \
The worker stops with 25% of the time or token budget left.
- **Verify and fix.** A fresh verifier conversation re-reads the deliverables \
and recomputes numbers. Programmatic checks confirm paths, formats, and \
XLSX/DOCX/IFC structure; heuristic findings reach the verifier as hints. Gaps go back to the worker for at most two fix rounds; the last round gets only a logged structural check. If a fix round deletes, empties, or breaks a declared deliverable, or empties or breaks one named only in the plan, its earlier valid version is restored.
- **Deliver.** Every stage degrades on failure, so the harness returns the \
best result so far and files already written still count.

Offline, the programmatic layer must catch at least 90% of 18 injected \
defects with no false positives on clean controls (`tests/test_defect_injection.py`). \
That measures the checker on synthetic cases only.
"""


def svg(width, height, body, title):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Helvetica, Arial, sans-serif">'
        f'<rect width="100%" height="100%" fill="white"/>'
        + text(30, 38, title, 22, weight="bold") + "".join(body) + "</svg>\n"
    )


def text(x, y, s, size=13, anchor="start", fill="#111827", weight="normal", extra=""):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" '
            f'fill="{fill}" font-weight="{weight}" {extra}>{escape(str(s))}</text>')


def box(x, y, w, h, title, lines, fill="#eff6ff", stroke="#2563eb"):
    out = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}" '
           f'stroke="{stroke}" stroke-width="1.5"/>',
           text(x + w / 2, y + 26, title, 16, "middle", weight="bold")]
    out += [text(x + w / 2, y + 50 + i * 19, ln, 13, "middle", "#374151")
            for i, ln in enumerate(lines)]
    return "".join(out)


def arrow(x1, y1, x2, y2, color="#374151"):
    return (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" '
            'stroke-width="2" marker-end="url(#a)"/>')


def architecture_svg():
    b = ['<defs><marker id="a" markerWidth="10" markerHeight="10" refX="8" refY="3" '
         'orient="auto"><path d="M0,0 L0,6 L9,3 z" fill="#374151"/></marker></defs>']
    b.append(box(40, 65, 300, 70, "Evaluator", ["task, cancel, done"], "#f3f4f6", "#6b7280"))
    b.append(box(450, 65, 300, 70, "serve.py + taskbridge", ["WebSocket protocol"]))
    b.append(box(860, 65, 300, 70, "Model endpoint", ["retries, streaming, usage"], "#f3f4f6", "#6b7280"))
    b += [arrow(340, 100, 446, 100), arrow(1010, 170, 1010, 139)]
    b.append('<rect x="20" y="170" width="1160" height="250" rx="10" fill="none" '
             'stroke="#9ca3af" stroke-dasharray="6 4"/>')
    b.append(text(40, 195, "Per-task pipeline (harness.solve), budgeted from the task deadline and a 90M-token cap", 14, fill="#4b5563"))
    b.append(arrow(600, 135, 600, 168))
    stages = [
        ("1. Orient", ["File inventory", "Discipline detection", "MCP discovery"]),
        ("2. Plan", ["Read-only planner", "Deliverables + paths", "Up to 15% of time"]),
        ("3. Work", ["Compute with code", "Evidence ledger", "Wraps up at 75% of time"]),
        ("4. Verify", ["Fresh verifier context", "Programmatic checks", "Advisory hints"]),
        ("5. Deliver", ["Best result so far", "done + final message", "Restart and fallback"]),
    ]
    for i, (t, lines) in enumerate(stages):
        x = 40 + i * 230
        b.append(box(x, 215, 200, 120, t, lines))
        if i < 4:
            b.append(arrow(x + 200, 275, x + 227, 275))
    b.append('<path d="M830,335 L830,375 L600,375 L600,340" fill="none" stroke="#374151" '
             'stroke-width="2" marker-end="url(#a)"/>')
    b.append(text(715, 400, "up to 2 fix rounds, ending 4 min before the deadline; the last is not re-reviewed; broken files are restored", 13, "middle"))
    tools = [
        ("Retrieval", ["BM25 + rank fusion", "Ranks files after planning"]),
        ("Engineering solvers", ["25 solvers, clash check", "Units and cross-checks"]),
        ("Drawings and files", ["PDF/image render and crop", "Office/PDF text, file checks"]),
        ("Task MCP tools", ["Selective exposure + search", "Circuit breaker"]),
    ]
    for i, (t, lines) in enumerate(tools):
        b.append(box(40 + i * 285, 450, 265, 90, t, lines, "#ecfdf5", "#059669"))
    b.append(box(40, 580, 1120, 70, "Isolated task container",
                 ["Project files and deliverables, reached through exec, read_file, write_file, and MCP"],
                 "#f3f4f6", "#6b7280"))
    b.append(arrow(600, 545, 600, 577))
    return svg(1200, 680, b, "SPARK Agent architecture")


def load_run(spec):
    label, sep, path = spec.partition("=")
    if not sep or not label or not path:
        raise ValueError(f"expected LABEL=PATH, got {spec!r}")
    p = Path(path).expanduser()
    if p.is_dir():
        p = p / "results.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    tasks = data.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError(f"{p} has no tasks")
    if data.get("artifacts"):
        raise ValueError(f"{p} is an --artifacts regrade without harness usage; pass the original run")
    if not any(t.get("measured") for t in tasks):
        raise ValueError(f"{p} has no measured tasks")
    return {"label": label, "model": data.get("model", "unknown"),
            "judge": data.get("judge_model") or "unknown", "tasks": tasks}


def tokens(t):
    u = t.get("tokens") or {}
    return (u.get("input") or 0) + (u.get("output") or 0)


def mean(values):
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def summarize(run):
    ts = run["tasks"]
    timed = [t["seconds"] for t in ts if t.get("seconds") is not None]
    return {
        "n": len(ts), "measured": sum(1 for t in ts if t.get("measured")),
        "score": mean(t.get("score") or 0 for t in ts),
        "tokens": sum(tokens(t) for t in ts),
        "minutes": mean(timed) / 60 if timed else None,
    }


def outcome(t):
    if not t.get("measured"):
        return "Unmeasured"
    if t.get("kind") == "harness":
        return "Harness fault"
    s = t.get("score") or 0
    if s >= 0.9:
        return OUTCOMES[0][0]
    if s >= 0.5:
        return OUTCOMES[1][0]
    return OUTCOMES[2][0] if s > 0 else OUTCOMES[3][0]


def cost_axis(runs):
    if all(summarize(r)["tokens"] > 0 for r in runs):
        return "Total tokens per task (input + output, thousands)", lambda t: tokens(t) / 1000 if tokens(t) else None
    return "Harness runtime per task (minutes)", lambda t: t["seconds"] / 60 if t.get("seconds") is not None else None


def cost_svg(runs):
    xlabel, cost = cost_axis(runs)
    pts = [[(cost(t), t.get("score") or 0) for t in r["tasks"] if cost(t) is not None] for r in runs]
    xmax = max((x for p in pts for x, _ in p), default=1) * 1.08 or 1
    L, T, W, H = 90, 80, 760, 460
    X = lambda v: L + W * v / xmax
    Y = lambda v: T + H * (1 - v)
    b = []
    for i in range(6):
        v = i / 5
        b.append(f'<line x1="{L}" y1="{Y(v)}" x2="{L + W}" y2="{Y(v)}" stroke="#e5e7eb"/>')
        b.append(text(L - 10, Y(v) + 5, f"{v:.1f}", 13, "end"))
        b.append(text(X(xmax * v), T + H + 22, f"{xmax * v:,.0f}", 13, "middle"))
    b.append(text(L + W / 2, T + H + 52, xlabel, 15, "middle"))
    b.append(text(30, T + H / 2, "Task score (0-1)", 15, "middle", extra=f'transform="rotate(-90 30 {T + H / 2})"'))
    for i, (r, p) in enumerate(zip(runs, pts)):
        c = COLORS[i % len(COLORS)]
        b += [f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="5" fill="{c}" fill-opacity="0.45"/>' for x, y in p]
        if p:
            mx, my = mean(x for x, _ in p), mean(y for _, y in p)
            b.append(f'<rect x="{X(mx) - 8:.1f}" y="{Y(my) - 8:.1f}" width="16" height="16" fill="{c}" stroke="black" stroke-width="2"/>')
        s = summarize(r)
        b.append(f'<rect x="880" y="{90 + i * 50}" width="14" height="14" fill="{c}"/>')
        b.append(text(902, 102 + i * 50, r["label"], 14, weight="bold"))
        b.append(text(902, 121 + i * 50, f"mean {s['score']:.3f} over {s['n']} tasks", 13, fill="#4b5563"))
    b.append(text(880, T + H - 20, "Dots: tasks. Squares: means", 13, fill="#4b5563"))
    b.append(text(880, T + H, "of plotted tasks.", 13, fill="#4b5563"))
    return svg(1200, 620, b, "Dev-set score versus compute cost")


def failure_svg(run, meta):
    groups = defaultdict(Counter)
    for t in run["tasks"]:
        m = meta.get(t["id"], {})
        groups[("Discipline", m.get("domain", "Other"))][outcome(t)] += 1
        groups[("Grading", m.get("grading", "Other"))][outcome(t)] += 1
    keys = sorted(groups)
    top = max(sum(c.values()) for c in groups.values())
    unit = 700 / top
    b, y = [], 80
    for kind, name in keys:
        b.append(text(290, y + 22, f"{kind}: {name}", 14, "end"))
        x = 305
        for o, c in OUTCOMES:
            n = groups[(kind, name)][o]
            if n:
                w = n * unit
                b.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="32" fill="{c}" stroke="white"/>')
                if w > 16:
                    b.append(text(x + w / 2, y + 21, n, 13, "middle", "white", "bold"))
                x += w
        y += 44
    b.append(text(655, y + 14, "Number of tasks", 15, "middle"))
    for i, (o, c) in enumerate(OUTCOMES):
        lx, ly = 150 + (i % 3) * 320, y + 40 + (i // 3) * 26
        b.append(f'<rect x="{lx}" y="{ly}" width="14" height="14" fill="{c}"/>')
        b.append(text(lx + 22, ly + 12, o, 13))
    return svg(1100, y + 110, b, f"Dev-set outcomes: {run['label']} ({len(run['tasks'])} tasks)")


def table(runs, common=None):
    rows = ["| Run | Model | Tasks measured | Mean score | Tokens/task | Min/task |",
            "|---|---|---:|---:|---:|---:|"]
    for r in runs:
        if common is not None:
            r = {**r, "tasks": [t for t in r["tasks"] if t["id"] in common]}
        s = summarize(r)
        tok = f"{s['tokens'] / s['n']:,.0f}" if s["tokens"] else "n/a"
        mins = f"{s['minutes']:.1f}" if s["minutes"] is not None else "n/a"
        rows.append(f"| {r['label']} | `{r['model']}` | {s['measured']}/{s['n']} | {s['score']:.3f} | {tok} | {mins} |")
    return "\n".join(rows)


def shared(runs):
    return set.intersection(*({t["id"] for t in r["tasks"]} for r in runs))


def draft(runs, ablations, meta, sha, ext):
    p = runs[0]
    s = summarize(p)
    counts = Counter(outcome(t) for t in p["tasks"])
    worst = sorted((t for t in p["tasks"] if t.get("measured")), key=lambda t: t.get("score") or 0)[:5]
    best = max((t for t in p["tasks"] if t.get("measured")), key=lambda t: t.get("score") or 0)
    by_dom = defaultdict(list)
    for t in p["tasks"]:
        by_dom[meta.get(t["id"], {}).get("domain", "Other")].append(t.get("score") or 0)
    out = [f"# SPARK Agent: plan, work, verify for physical engineering\n",
           f"Repository: {REPO_URL}  \nCommit: `{sha or '[[FILL: 40-character SHA]]'}`\n",
           f"**[[FILL: one-sentence headline finding.]]** SPARK scores **{s['score']:.3f}** "
           f"mean over {s['n']} public dev tasks with `{p['model']}` (judge: `{p['judge']}`).\n"]
    if s["n"] < len(meta) or s["measured"] < s["n"]:
        out.append(f"> [[FILL: this run measured {s['measured']} of {len(meta)} dev tasks. Complete it or explain.]]\n")
    out += [DESIGN, f"![Architecture](architecture.{ext})\n",
            "## Insight and failure analysis\n",
            "Outcomes: " + ", ".join(f"{o}: {counts[o]}" for o, _ in OUTCOMES if counts[o]) + ".\n",
            "Mean by discipline: " + ", ".join(f"{d} {mean(v):.3f} (n={len(v)})" for d, v in sorted(by_dom.items())) + ".\n",
            f"![Failure breakdown](failure_breakdown.{ext})\n",
            "Lowest-scoring tasks: " + ", ".join(f"`{t['id']}` ({t.get('score') or 0:.2f})" for t in worst) + ".\n",
            "[[FILL: read those trajectories and name the actual causes, such as misread callouts, wrong clauses, unit errors, or early stops.]]\n"]
    if ablations:
        group = [p] + ablations
        common = shared(group)
        out.append(f"Ablations on the {len(common)} shared tasks:\n\n" + (table(group, common) if common else "[[FILL: no shared tasks]]") + "\n")
        out.append("[[FILL: what each ablation changed and what it shows.]]\n")
    else:
        out.append("[[FILL: add a controlled ablation, for example SPARK_MAX_FIX_ROUNDS=0 or SPARK_PHASE1_GATES=0.]]\n")
    out += ["[[FILL: one idea that failed.]]\n",
            "## Engineering reasoning\n",
            f"[[FILL: walk through one task, for example `{best['id']}` ({best.get('score') or 0:.2f}). "
            "Compare the trajectory with a licensed engineer's workflow: where it held, where it cut corners.]]\n",
            "## Cross-model generalizability\n"]
    common = shared(runs)
    if len({r["model"] for r in runs}) < 2:
        out.append("[[FILL: the rubric asks for at least two models.]]\n")
    out.append(f"Compared on the {len(common)} shared tasks:\n\n" + (table(runs, common) if common else "[[FILL: no shared tasks]]") + "\n")
    out += ["[[FILL: which changes help every model and which help only one.]]\n",
            "## Efficiency and scaling\n", f"![Score versus cost](score_vs_cost.{ext})\n",
            "[[FILL: where accuracy plateaus as budget grows and how much headroom remains.]]\n"]
    return "\n".join(out)


def to_png(path, content):
    names = ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser")
    chrome = next((c for c in map(shutil.which, names) if c), None)
    if not chrome:
        return False
    w, h = re.search(r'width="(\d+)" height="(\d+)"', content).groups()
    target = path.with_suffix(".png").resolve()
    target.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        proc = subprocess.Popen(
            [chrome, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
             f"--user-data-dir={profile}", f"--window-size={w},{h}",
             f"--screenshot={target}", path.resolve().as_uri()],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 45
        while proc.poll() is None and time.monotonic() < deadline:
            if target.is_file() and target.read_bytes().endswith(b"IEND\xaeB`\x82"):
                break
            time.sleep(0.3)
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    return target.is_file()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--run", action="append", default=[], metavar="LABEL=PATH")
    ap.add_argument("--ablation", action="append", default=[], metavar="LABEL=PATH")
    ap.add_argument("--sha", default="")
    ap.add_argument("--architecture-only", action="store_true")
    ap.add_argument("--png", action="store_true")
    a = ap.parse_args(argv)
    if a.sha and not re.fullmatch(r"[0-9a-f]{40}", a.sha):
        ap.error("--sha must be a 40-character lowercase hex commit")
    if not a.architecture_only and not a.run:
        ap.error("pass at least one --run LABEL=PATH to a real eval/run.py result")
    out = a.out.expanduser().resolve()
    meta = {t["id"]: t for t in json.loads(MANIFEST.read_text(encoding="utf-8"))["tasks"]}
    figs = {"architecture": architecture_svg()}
    if not a.architecture_only:
        if out == ROOT or ROOT in out.parents:
            ap.error("write results outside the repository; adding files to the entry changes the checked commit")
        try:
            runs = [load_run(r) for r in a.run]
            abl = [load_run(r) for r in a.ablation]
        except (OSError, ValueError) as exc:
            ap.error(str(exc))
        figs["score_vs_cost"] = cost_svg(runs + abl)
        figs["failure_breakdown"] = failure_svg(runs[0], meta)
    out.mkdir(parents=True, exist_ok=True)
    png = a.png
    for name, content in figs.items():
        path = out / f"{name}.svg"
        path.write_text(content, encoding="utf-8")
        if png and not to_png(path, content):
            print("warning: PNG export unavailable; keeping SVG", file=sys.stderr)
            png = False
    if not a.architecture_only:
        (out / "writeup_draft.md").write_text(draft(runs, abl, meta, a.sha, "png" if png else "svg"), encoding="utf-8")
    print(f"wrote {', '.join(sorted(f.name for f in out.iterdir()))} to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
