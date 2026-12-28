#!/usr/bin/env python3
"""Zero-dependency offline verifier for blood-meter benchmark CSVs + environment.json."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

RESULTS_DIR = Path(__file__).resolve().parent / "results"
ENV_PATH = RESULTS_DIR / "environment.json"

EXPECTED_RUNNERS = [
    "blood_session",
    "blood_oneshot",
    "node_session",
    "node_oneshot",
    "python_session",
    "python_oneshot",
]

CATEGORIES = ["budget", "retry", "schema", "gate"]


def percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def load_results() -> tuple[dict[str, Any], list[dict[str, str]]]:
    if not ENV_PATH.is_file():
        raise FileNotFoundError(f"Missing {ENV_PATH}")
    env_data = json.loads(ENV_PATH.read_text(encoding="utf-8"))
    trial_files = sorted(RESULTS_DIR.glob("trial_*.csv"))
    if len(trial_files) < 3:
        raise FileNotFoundError(f"Expected >= 3 trial_*.csv files in {RESULTS_DIR}, found {len(trial_files)}")

    rows: list[dict[str, str]] = []
    for tf in trial_files:
        with tf.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            rows.extend(reader)
    return env_data, rows


def compute_latency_table(rows: list[dict[str, str]]) -> dict[str, dict[str, float]]:
    by_runner: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        by_runner[r["runner"]].append(r)

    table: dict[str, dict[str, float]] = {}
    for runner in EXPECTED_RUNNERS:
        r_rows = by_runner.get(runner, [])
        if not r_rows:
            continue
        by_trial_ms: dict[str, float] = defaultdict(float)
        lats: list[float] = []
        rss_vals: list[int] = []
        total_bytes = 0
        for r in r_rows:
            lat = float(r["latency_ms"])
            lats.append(lat)
            by_trial_ms[r["trial"]] += lat
            total_bytes += int(r["input_bytes"])
            rss_v = int(r.get("rss_kb", "0"))
            if rss_v > 0:
                rss_vals.append(rss_v)
        lats.sort()
        trial_walls = sorted(by_trial_ms.values())
        total_ms = sum(lats)
        n_trials = max(1, len(trial_walls))
        mean_trial_wall_ms = total_ms / n_trials
        median_trial_wall_ms = trial_walls[len(trial_walls) // 2]
        n = len(lats)
        rss_kb = max(rss_vals) if rss_vals else 0
        table[runner] = {
            "count": float(n),
            "trials": float(n_trials),
            "mean_trial_wall_ms": mean_trial_wall_ms,
            "median_trial_wall_ms": median_trial_wall_ms,
            "ops_per_sec": n / (total_ms / 1000.0) if total_ms > 0 else 0.0,
            "median_ops_per_sec": (n / n_trials) / (median_trial_wall_ms / 1000.0) if median_trial_wall_ms > 0 else 0.0,
            "mb_per_sec": (total_bytes / 1_000_000.0) / (total_ms / 1000.0) if total_ms > 0 else 0.0,
            "mean_ms": total_ms / n,
            "p50_ms": percentile(lats, 0.50),
            "p95_ms": percentile(lats, 0.95),
            "p99_ms": percentile(lats, 0.99),
            "rss_kb": float(rss_kb),
        }
    return table


def verify_parity(rows: list[dict[str, str]]) -> tuple[bool, dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    # Group by (trial, idx)
    by_item: dict[tuple[str, str], dict[str, dict[str, str]]] = defaultdict(dict)
    cat_stats: dict[str, dict[str, int]] = {
        cat: {"total": 0, "allow_ok": 0, "deny_ok": 0, "mismatch": 0}
        for cat in CATEGORIES
    }
    runner_stats: dict[str, dict[str, int]] = {
        rn: {"total": 0, "exit_ok": 0, "semantic_parity_ok": 0, "blood_raw_parity_ok": 0}
        for rn in EXPECTED_RUNNERS
    }

    for r in rows:
        by_item[(r["trial"], r["idx"])][r["runner"]] = r

    all_ok = True
    for (trial, idx), runners_map in by_item.items():
        ref_blood = runners_map.get("blood_session")
        if ref_blood is None:
            all_ok = False
            continue
        ref_sem = ref_blood["semantic_sha256"]
        ref_raw = ref_blood["receipt_sha256"]
        cat = ref_blood["category"]
        exp_exit = int(ref_blood["expected_exit"])

        cat_stats[cat]["total"] += 1
        b_exit = int(ref_blood["actual_exit"])
        if b_exit == exp_exit:
            if exp_exit == 0:
                cat_stats[cat]["allow_ok"] += 1
            else:
                cat_stats[cat]["deny_ok"] += 1
        else:
            cat_stats[cat]["mismatch"] += 1
            all_ok = False

        for rn in EXPECTED_RUNNERS:
            rr = runners_map.get(rn)
            if rr is None:
                all_ok = False
                continue
            runner_stats[rn]["total"] += 1
            act_exit = int(rr["actual_exit"])
            if act_exit == exp_exit:
                runner_stats[rn]["exit_ok"] += 1
            else:
                all_ok = False
            if rr["semantic_sha256"] == ref_sem:
                runner_stats[rn]["semantic_parity_ok"] += 1
            else:
                all_ok = False
            if rn.startswith("blood_"):
                if rr["receipt_sha256"] == ref_raw:
                    runner_stats[rn]["blood_raw_parity_ok"] += 1
                else:
                    all_ok = False

    return all_ok, cat_stats, runner_stats


def main() -> int:
    env_data, rows = load_results()
    hw = env_data.get("hardware", {})
    os_info = env_data.get("os", {})
    tc = env_data.get("toolchains", {})
    opt_libs = env_data.get("optional_schema_libs", {})

    print("=== Environment ===")
    print(f"CPU: {hw.get('cpu')} ({hw.get('arch')}, {hw.get('logical_cpus')} CPUs)")
    print(f"OS:  {os_info.get('system')} {os_info.get('product_version')} ({os_info.get('build_version')})")
    print(f"Toolchains: blood={tc.get('blood')} | python={tc.get('python')} | node={tc.get('node')}")
    print(
        f"Optional schema libs: python jsonschema={opt_libs.get('python_jsonschema', 'unknown')} "
        f"| node ajv={opt_libs.get('node_ajv', 'unknown')}"
    )
    print()

    lat_table = compute_latency_table(rows)
    print("=== Head-to-Head Latency & Throughput (500 ops x 3 interleaved trials) ===")
    print(
        f"{'Runner':15s} | {'MeanWall':>9s} | {'MedWall':>9s} | {'MeanOps/s':>9s} | {'MedOps/s':>9s} | "
        f"{'p50(ms)':>8s} | {'p95(ms)':>8s} | {'p99(ms)':>8s} | {'RSS(KB)':>8s}"
    )
    print("-" * 104)
    for runner in EXPECTED_RUNNERS:
        m = lat_table.get(runner)
        if not m:
            print(f"{runner:15s} | MISSING")
            return 1
        rss_str = f"{int(m['rss_kb']):8d}" if m["rss_kb"] > 0 else "       —"
        print(
            f"{runner:15s} | {m['mean_trial_wall_ms']:9.2f} | {m['median_trial_wall_ms']:9.2f} | "
            f"{m['ops_per_sec']:9.1f} | {m['median_ops_per_sec']:9.1f} | "
            f"{m['p50_ms']:8.4f} | {m['p95_ms']:8.4f} | {m['p99_ms']:8.4f} | {rss_str}"
        )
    print()

    all_ok, cat_stats, runner_stats = verify_parity(rows)
    print("=== Category Accuracy (blood_session, 500 x 3 = 1,500) ===")
    print(f"{'Category':10s} | {'Total':>6s} | {'AllowOK':>7s} | {'DenyOK':>7s} | {'Mismatch':>8s}")
    print("-" * 50)
    tot = {"total": 0, "allow_ok": 0, "deny_ok": 0, "mismatch": 0}
    for cat in CATEGORIES:
        d = cat_stats[cat]
        for k in tot:
            tot[k] += d[k]
        print(f"{cat:10s} | {d['total']:6d} | {d['allow_ok']:7d} | {d['deny_ok']:7d} | {d['mismatch']:8d}")
    print(f"{'TOTAL':10s} | {tot['total']:6d} | {tot['allow_ok']:7d} | {tot['deny_ok']:7d} | {tot['mismatch']:8d}")
    print()

    print("=== Cross-Runner Exit Code & SHA-256 Receipt Parity (1,500 ops/runner = 9,000 evals) ===")
    for rn in EXPECTED_RUNNERS:
        d = runner_stats[rn]
        ok_r = d["exit_ok"] == d["total"] and d["semantic_parity_ok"] == d["total"]
        if rn.startswith("blood_"):
            ok_r = ok_r and (d["blood_raw_parity_ok"] == d["total"])
        status = "PASS" if ok_r else "FAIL"
        raw_str = f"raw_sha256={d['blood_raw_parity_ok']}/{d['total']}" if rn.startswith("blood_") else "raw_sha256=n/a"
        print(
            f"[{status}] {rn:15s}: exit_ok={d['exit_ok']}/{d['total']} | "
            f"semantic_sha256={d['semantic_parity_ok']}/{d['total']} | {raw_str}"
        )

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
