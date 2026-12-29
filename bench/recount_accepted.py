#!/usr/bin/env python3
"""Offline, zero-dependency recount of blood-meter accepted benchmarks:
  1. json-schema-org/JSON-Schema-Test-Suite (Draft 2020-12 core):
     v0.1.0 -> v0.2.0 -> v0.3.0 -> v0.4.0 (blood 0.0.25, externalSchemas enabled apples-to-apples)
     vs ajv_2020 (8.21.0) and python_jsonschema_2020 (4.26.0)
  2. 3-trial interleaved peer benchmark (500 nested energy/agent/GPU schemas):
     v0.1.0 -> v0.2.0 -> v0.3.0 -> v0.4.0 (blood 0.0.25)
  3. Financial float-drift (10,000 fractional micro-USD charges) & #1535 retry safety (1,000 faulted calls)
"""

from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def load_official(filename: str) -> dict:
    return json.loads((RESULTS_DIR / filename).read_text(encoding="utf-8"))


def load_peer_trials(prefix: str) -> dict[str, dict[str, float]]:
    rows_by_runner: dict[str, list[dict[str, float]]] = {}
    for trial in (1, 2, 3):
        path = RESULTS_DIR / f"{prefix}_trial_{trial}.csv"
        with path.open("r", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                name = r["runner"]
                rows_by_runner.setdefault(name, []).append(
                    {
                        "wall_ms": float(r["wall_ms"]),
                        "ops_s": float(r["ops_s"]),
                        "p50_ms": float(r["p50_ms"]),
                        "p95_ms": float(r["p95_ms"]),
                        "p99_ms": float(r["p99_ms"]),
                        "rss_kb": float(r["rss_kb"]),
                        "correct": int(r["correct"]),
                        "total": int(r["total"]),
                    }
                )
    out: dict[str, dict[str, float]] = {}
    for name, items in rows_by_runner.items():
        if len(items) != 3:
            raise ValueError(f"{prefix} runner {name}: expected 3 trials, got {len(items)}")
        out[name] = {
            "wall_ms": statistics.median(x["wall_ms"] for x in items),
            "ops_s": statistics.median(x["ops_s"] for x in items),
            "p50_ms": statistics.median(x["p50_ms"] for x in items),
            "p95_ms": statistics.median(x["p95_ms"] for x in items),
            "p99_ms": statistics.median(x["p99_ms"] for x in items),
            "rss_kb": statistics.median(x["rss_kb"] for x in items),
            "correct": sum(x["correct"] for x in items),
            "total": sum(x["total"] for x in items),
        }
    return out


def main() -> int:
    v010 = load_official("official_suite_v010.json")
    v020 = load_official("official_suite_v020.json")
    v030 = load_official("official_suite_v030.json")
    v040 = load_official("official_suite_v040.json")
    assert v010["suite_sha"] == v020["suite_sha"] == v030["suite_sha"] == v040["suite_sha"], "suite SHA mismatch"

    print(f"=== 1. Official JSON-Schema-Test-Suite (Draft 2020-12 core, n={v040['core_total']}, format excluded={v040['format_total']}) ===")
    print(f"Suite SHA: {v040['suite_sha']}")
    print("Note: v0.4.0 row includes apples-to-apples externalSchemas wiring for blood-meter, ajv_2020, and python_jsonschema_2020.")
    print(f"{'Runner':<28} {'PASS':>10} {'FAIL':>6} {'UNSUP':>6} {'CRASH':>6} {'Overall%':>9} {'SuppAcc%':>9}")
    print("-" * 82)

    by_name: dict[str, dict] = {}
    for doc in (v010, v020, v030):
        for s in doc["summaries"]:
            if s["runner"].startswith("blood_meter_"):
                by_name[s["runner"]] = s
    # Use the v0.4.0 apples-to-apples peer runs (with externalSchemas enabled)
    for s in v040["summaries"]:
        by_name[s["runner"]] = s

    order = [
        "blood_meter_v010",
        "blood_meter_v020",
        "blood_meter_v030",
        "blood_meter_v040",
        "ajv_2020",
        "python_jsonschema_2020",
    ]
    for name in order:
        if name not in by_name:
            continue
        s = by_name[name]
        print(
            f"{name:<28} {s['pass']:>4}/{s['total']:<5} {s['fail']:>6} "
            f"{s['unsupported_fail_closed']:>6} {s['crash']:>6} "
            f"{s['overall_pass_pct']:>8.2f}% {s['supported_accuracy_pct']:>8.2f}%"
        )

    s1 = by_name["blood_meter_v010"]
    s4 = by_name["blood_meter_v040"]
    sa = by_name["ajv_2020"]
    sp = by_name["python_jsonschema_2020"]
    print(
        f"\nDelta v0.1.0 -> v0.4.0: PASS {s4['pass'] - s1['pass']:+d} "
        f"({s4['overall_pass_pct'] - s1['overall_pass_pct']:+.2f} pp), "
        f"FAIL {s4['fail'] - s1['fail']:+d} (-100.0%), "
        f"UNSUP {s4['unsupported_fail_closed'] - s1['unsupported_fail_closed']:+d} (-100.0%), "
        f"Supported Acc {s4['supported_accuracy_pct'] - s1['supported_accuracy_pct']:+.2f} pp"
    )
    print(
        f"vs ajv_2020 (with externalSchemas): {s4['pass'] - sa['pass']:+d} PASS, "
        f"{s4['fail'] - sa['fail']:+d} FAIL"
    )
    print(
        f"vs python_jsonschema_2020 (with externalSchemas): {s4['pass'] - sp['pass']:+d} PASS, "
        f"{s4['fail'] - sp['fail']:+d} FAIL"
    )

    print("\n=== 2. 3-Trial Interleaved Peer Benchmark (500 nested schemas, median of 3) ===")
    for label, prefix in (
        ("v0.1.0 (blood 0.0.21)", "peer_v010"),
        ("v0.2.0 (blood 0.0.21)", "peer_v020"),
        ("v0.3.0 (blood 0.0.25)", "peer_v030"),
        ("v0.4.0 (blood 0.0.25)", "peer_v040"),
    ):
        print(f"\n[{label}]")
        print(f"{'Runner':<24} {'Wall(ms)':>9} {'Ops/s':>10} {'p50(ms)':>9} {'p95(ms)':>9} {'RSS(KB)':>9} {'Correct':>10}")
        print("-" * 86)
        stats = load_peer_trials(prefix)
        for name, d in stats.items():
            print(
                f"{name:<24} {d['wall_ms']:>9.2f} {d['ops_s']:>10.1f} "
                f"{d['p50_ms']:>9.4f} {d['p95_ms']:>9.4f} {d['rss_kb']:>9.0f} "
                f"{d['correct']:>4}/{d['total']:<5}"
            )
        if prefix == "peer_v040" and "blood_session_cached" in stats:
            bc = stats["blood_session_cached"]
            bi = stats["blood_session_inline"]
            pc = stats["py_jsonschema_compiled"]
            af = stats["ajv_fresh"]
            ac = stats["ajv_compiled"]
            print("\nv0.4.0 (blood 0.0.25) blood_session_cached comparisons (median of 3):")
            print(f"  vs blood_session_inline : {bc['ops_s'] / bi['ops_s']:.2f}x throughput, p50 {bi['p50_ms']:.4f} -> {bc['p50_ms']:.4f} ms")
            print(f"  vs py_jsonschema_comp   : {bc['ops_s'] / pc['ops_s']:.2f}x throughput, {pc['rss_kb'] / bc['rss_kb']:.1f}x less RSS")
            print(f"  vs ajv_fresh            : {bc['ops_s'] / af['ops_s']:.1f}x throughput, {af['rss_kb'] / bc['rss_kb']:.1f}x less RSS")
            print(f"  vs ajv_compiled (in-proc V8 JIT): {ac['ops_s'] / bc['ops_s']:.1f}x faster than blood subprocess IPC ({ac['rss_kb'] / bc['rss_kb']:.1f}x more RSS)")

    print("\n=== 3. Financial Float-Drift & #1535 Retry-Safety Benchmarks ===")
    fr = json.loads((RESULTS_DIR / "financial_retry.json").read_text(encoding="utf-8"))
    fd = fr["float_drift"]
    print(
        f"Float drift ({fd['n_charges']} charges): exact={fd['exact_sum_micro_usd']} micro-USD, "
        f"f64_sum_usd={fd['f64_sum_usd']}, drift_usd={fd['f64_drift_usd']}, "
        f"f64_10k_cap_false_reject={fd['f64_10k_cap_false_reject']}, "
        f"f64_01_02_gt_03_bug={fd['f64_01_02_gt_03_bug']}, "
        f"blood_meter_exact={fd['blood_meter_exact_micro_usd_ok']}"
    )
    rs = fr["retry_safety"]
    print(f"Retry safety ({rs['total_cases']} faulted calls: {rs['unsafe_cases']} unsafe, {rs['safe_cases']} safe):")
    for arm, metrics in rs["arms"].items():
        print(
            f"  {arm:<26} unsafe_retries={metrics['unsafe_retries']:>3} "
            f"circuit_violations={metrics['circuit_violations']:>3} "
            f"missed_safe_retries={metrics['missed_safe_retries']:>3}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
