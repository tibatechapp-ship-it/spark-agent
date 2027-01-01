#!/usr/bin/env python3
"""Controlled comparisons of SPARK variants on the official PLE evaluator.

  python3 scripts/ablation.py run --ple ~/ple --env-file ~/ple.env \
      --out ~/spark-study --variants full,baseline,no-verify,no-plan
  python3 scripts/ablation.py report ~/spark-study

Every variant runs the same tasks on the same model. Variants are built in
separate folders, so the repository and its artifacts/ stay untouched.
Finished variants are skipped when the command is run again. The report
uses only tasks measured in both runs and gives a paired bootstrap interval.
"""

import argparse
import json
import random
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKS = ("data-hall-mep-routing,data-hall-mep-routing-offset,"
          "data-center-site-model,frame-extension-method,mv-conveyance-study,"
          "data-hall-device-takeoff,division-26-specifications,"
          "heat-rejection-life-cycle-cost,cooling-water-flush-plan,"
          "wind-diaphragm-shear,seismic-diaphragm-shear,roof-deck-design")
VARIANTS = {
    "full": {},
    "baseline": None,  # official sample submission on the same model
    "no-plan": {"SPARK_NO_PLAN": "1"},
    "no-verify": {"SPARK_NO_VERIFY": "1"},
    "no-guidance": {"SPARK_NO_GUIDANCE": "1"},
    "strict-gates": {"SPARK_STRICT_GATES": "1"},
    "high-effort": {"SPARK_REASONING_EFFORT": "high"},
    "medium-effort": {"SPARK_REASONING_EFFORT": "medium"},
    "one-fix": {"SPARK_MAX_FIX_ROUNDS": "1"},
}
RUNTIME = ("spark", "serve.py", "harness.py", "taskbridge.py", "requirements.txt")


def with_env(config, name, env):
    """Returns submission.yaml text renamed and with `env` applied."""
    config = re.sub(r"(?m)^name:.*$", f"name: {name}", config, count=1)
    for key in env:
        config = re.sub(rf"(?m)^  {key}:.*\n?", "", config)
    if env:
        if not re.search(r"(?m)^env:\s*$", config):
            config = config.rstrip("\n") + "\nenv:\n"
        lines = "".join(f'  {k}: "{v}"\n' for k, v in env.items())
        config = re.sub(r"(?m)^env:[ \t]*\n", lambda m: m.group(0) + lines,
                        config, count=1)
    return config


def build(variant, config, ple, baseline, dest):
    if dest.exists():
        shutil.rmtree(dest)
    if VARIANTS[variant] is None:
        src = ple / "sample_submissions" / baseline
        shutil.copytree(src, dest, symlinks=False)
        model = re.search(r"(?m)^model_api:.*$", config).group(0)
        text = (dest / "submission.yaml").read_text(encoding="utf-8")
        (dest / "submission.yaml").write_text(
            re.sub(r"(?m)^model_api:.*$", model, text, count=1), encoding="utf-8")
        return dest
    dest.mkdir(parents=True)
    for item in RUNTIME:
        src = ROOT / item
        if src.is_dir():
            shutil.copytree(src, dest / item,
                            ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, dest / item)
    (dest / "submission.yaml").write_text(
        with_env(config, f"spark-{variant}", VARIANTS[variant]), encoding="utf-8")
    return dest


def load(path):
    return json.loads((Path(path) / "results.json").read_text(encoding="utf-8"))


def run(args):
    ple, out = Path(args.ple).expanduser().resolve(), Path(args.out).expanduser().resolve()
    source = (ROOT / "configs" / "models" / f"{args.preset}.yaml"
              if args.preset else ROOT / "submission.yaml")
    config = source.read_text(encoding="utf-8")
    variants = args.variants.split(",")
    unknown = [v for v in variants if v not in VARIANTS]
    if unknown:
        sys.exit(f"unknown variants: {', '.join(unknown)}")
    out.mkdir(parents=True, exist_ok=True)
    for variant in variants:
        result = out / variant
        if (result / "results.json").exists():
            print(f"skip {variant}: already has results")
            continue
        entry = build(variant, config, ple, args.baseline, out / "entries" / variant)
        cmd = ["uv", "run", "python", "eval/run.py", str(entry),
               "--env-file", str(Path(args.env_file).expanduser().resolve()),
               "--tasks", args.tasks, "--out", str(result), "--no-export"]
        if args.tasks_dir:
            cmd += ["--tasks-dir", str(Path(args.tasks_dir).expanduser().resolve())]
        if args.trials:
            cmd += ["--trials", str(args.trials)]
        print(" ".join(cmd), flush=True)
        if not args.dry_run:
            subprocess.run(cmd, cwd=ple, check=False)
    if not args.dry_run:
        print(report(out))


def measured(data):
    return {t["id"]: t for t in data.get("tasks", []) if t.get("measured")}


def tokens(task):
    used = task.get("tokens") or {}
    return (used.get("input") or 0) + (used.get("output") or 0)


def interval(deltas, draws=5000, seed=0):
    """95% percentile bootstrap interval of the mean paired difference."""
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(deltas, k=len(deltas)))
                   for _ in range(draws))
    return means[int(0.025 * draws)], means[int(0.975 * draws)]


def report(out):
    out = Path(out).expanduser()
    if not (out / "full" / "results.json").exists():
        return "No results for the 'full' variant yet."
    ref = load(out / "full")
    base = measured(ref)
    lines = [f"# SPARK comparison ({ref.get('model', 'unknown model')})", "",
             "| Variant | Paired tasks | Full | Variant | Difference | 95% interval"
             " | Wins/ties/losses | Token change |", "|---|---:|---:|---:|---:|---|---|---:|"]
    for path in sorted(out.glob("*/results.json")):
        name = path.parent.name
        if name == "full":
            continue
        data = load(path.parent)
        if data.get("model") != ref.get("model"):
            lines.append(f"| {name} | skipped: different model | | | | | | |")
            continue
        other = measured(data)
        ids = sorted(set(base) & set(other))
        if not ids:
            lines.append(f"| {name} | 0 | | | | | | |")
            continue
        a = [base[i]["score"] for i in ids]
        b = [other[i]["score"] for i in ids]
        d = [y - x for x, y in zip(a, b)]
        low, high = interval(d)
        ta, tb = sum(tokens(base[i]) for i in ids), sum(tokens(other[i]) for i in ids)
        change = f"{(tb - ta) / ta:+.0%}" if ta else "n/a"
        wins, losses = sum(x > 0 for x in d), sum(x < 0 for x in d)
        lines.append(
            f"| {name} | {len(ids)} | {statistics.fmean(a):.3f} | {statistics.fmean(b):.3f}"
            f" | {statistics.fmean(d):+.3f} | [{low:+.3f}, {high:+.3f}]"
            f" | {wins}/{len(d) - wins - losses}/{losses} | {change} |")
    lines += ["", "Difference is variant minus full. One run per task, so the"
              " interval covers task sampling only."]
    text = "\n".join(lines) + "\n"
    (out / "report.md").write_text(text, encoding="utf-8")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    cmds = ap.add_subparsers(dest="cmd", required=True)
    r = cmds.add_parser("run")
    r.add_argument("--ple", required=True)
    r.add_argument("--env-file", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--variants", default="full,baseline,no-verify,no-plan,strict-gates")
    r.add_argument("--tasks", default=CHECKS)
    r.add_argument("--tasks-dir")
    r.add_argument("--trials", type=int)
    r.add_argument("--preset", help="model preset in configs/models")
    r.add_argument("--baseline", default="pi-opus")
    r.add_argument("--dry-run", action="store_true")
    cmds.add_parser("report").add_argument("out")
    args = ap.parse_args(argv)
    if args.cmd == "run":
        run(args)
    else:
        print(report(args.out))


if __name__ == "__main__":
    main()
