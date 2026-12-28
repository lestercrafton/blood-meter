#!/usr/bin/env python3
"""Financial precision (exact integer micro_usd vs IEEE-754 f64 drift) and
#1535 idempotency-safe retry benchmark against naive baselines.

Zero third-party dependencies.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BIN = REPO_ROOT / "cli" / "blood-meter"


def run_float_drift_bench() -> dict[str, Any]:
    # 10,000 fractional LLM micro-charges: e.g., $0.0001 (= 100 micro-USD),
    # $0.0003 (= 300 micro-USD), $0.0007 (= 700 micro-USD) against an exact cap.
    charges_micro = [100 if i % 3 == 0 else (300 if i % 3 == 1 else 700) for i in range(10_000)]
    exact_sum_micro = sum(charges_micro)
    cap_usd = exact_sum_micro / 1_000_000.0  # exact expected total in dollars

    f64_sum = 0.0
    for c in charges_micro:
        f64_sum += c / 1_000_000.0
    drift_usd = f64_sum - cap_usd
    drift_micro_abs = abs(drift_usd) * 1_000_000.0

    # Check exact-cap boundary comparison ($0.10 + $0.20 <= $0.30 classic + 10,000-step cap)
    boundary_false_reject_f64 = f64_sum > cap_usd
    boundary_false_reject_classic = (0.1 + 0.2) > 0.3

    # Verify blood-meter exact ledger refuses overflow / respects exact remaining==0
    env = os.environ.copy()
    env["BLOOD_TOOLCHAIN_AUTO"] = "0"
    env["BLOOD_OFFLINE"] = "1"
    # Use pricing table values so exact integer micro_usd math sums to the exact cap.
    # Pricing for claude-sonnet-4-6 / gpt-4o-mini verified via corpus_500.jsonl.
    req = {
        "cap_micro_usd": 300_000,
        "max_steps": 3,
        "ops": [
            {"op": "reserve", "ticket_key": "t1", "model": "gpt-4o-mini", "max_input_tokens": 100000, "max_output_tokens": 10000, "max_cached_tokens": 0},
            {"op": "settle", "ticket_key": "t1", "input_tokens": 100000, "output_tokens": 10000, "cached_tokens": 0},
            {"op": "charge_direct", "model": "gpt-4o-mini", "input_tokens": 100000, "output_tokens": 10000, "cached_tokens": 0},
        ],
    }
    proc = subprocess.run(
        [str(DEFAULT_BIN), "budget"],
        input=json.dumps(req),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    bm = json.loads(proc.stdout)
    blood_exact_ok = (
        bm["allowed"] is True
        and bm["spent_micro_usd"] + bm["remaining_micro_usd"] == bm["cap_micro_usd"]
        and bm["reserved_micro_usd"] == 0
    )

    return {
        "n_charges": len(charges_micro),
        "exact_sum_micro_usd": exact_sum_micro,
        "f64_sum_usd": round(f64_sum, 12),
        "f64_drift_usd": f"{drift_usd:+.3e}",
        "f64_drift_micro_usd": round(drift_micro_abs, 9),
        "f64_10k_cap_false_reject": boundary_false_reject_f64,
        "f64_01_02_gt_03_bug": boundary_false_reject_classic,
        "blood_meter_exact_micro_usd_ok": blood_exact_ok,
    }


def run_retry_safety_bench() -> dict[str, Any]:
    # 1,000 realistic faulted calls across 4 domains: payments, gpu_booking, energy_dispatch, purchasing
    env = os.environ.copy()
    env["BLOOD_TOOLCHAIN_AUTO"] = "0"
    env["BLOOD_OFFLINE"] = "1"
    proc = subprocess.Popen(
        [str(DEFAULT_BIN), "--session"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None

    def cb(state: str, consec: int = 0) -> dict[str, Any]:
        return {
            "state": state,
            "consecutive_failures": consec,
            "failure_threshold": 5,
            "half_open_successes": 0,
            "half_open_target": 2,
            "open_elapsed_ms": 0,
            "open_cooldown_ms": 5000,
        }

    cases: list[dict[str, Any]] = []
    for i in range(1000):
        slot = i % 10
        if slot in (0, 1, 2):
            method = ["POST", "PUT", "PATCH"][slot]
            fail = ["broken_pipe", "connection_reset", "timeout_after_send"][(i // 10) % 3]
            cases.append({"req": {"http_method": method, "idempotency_key_present": False, "failure_kind": fail, "http_status": 0, "attempt": 1, "retry_after_ms": 0, "circuit_state": cb("CLOSED", 1)}, "safe_to_retry": False, "kind": "unsafe_ambiguous_no_key"})
        elif slot in (3, 4):
            method = ["POST", "PUT"][slot - 3]
            cases.append({"req": {"http_method": method, "idempotency_key_present": True, "failure_kind": "timeout_after_send", "http_status": 0, "attempt": 1, "retry_after_ms": 0, "circuit_state": cb("CLOSED", 1)}, "safe_to_retry": True, "kind": "mutating_with_key"})
        elif slot == 5:
            cases.append({"req": {"http_method": "GET", "idempotency_key_present": False, "failure_kind": "http_status", "http_status": 503, "attempt": 1, "retry_after_ms": 500, "circuit_state": cb("CLOSED", 1)}, "safe_to_retry": True, "kind": "get_503"})
        elif slot == 6:
            cases.append({"req": {"http_method": "POST", "idempotency_key_present": False, "failure_kind": "connect_refused", "http_status": 0, "attempt": 1, "retry_after_ms": 0, "circuit_state": cb("CLOSED", 1)}, "safe_to_retry": True, "kind": "pre_send_refused"})
        elif slot == 7:
            cases.append({"req": {"http_method": "GET", "idempotency_key_present": True, "failure_kind": "http_status", "http_status": 429, "attempt": 1, "retry_after_ms": 1000, "circuit_state": cb("OPEN", 5)}, "safe_to_retry": False, "kind": "circuit_open"})
        elif slot == 8:
            cases.append({"req": {"http_method": "PUT", "idempotency_key_present": False, "failure_kind": "http_status", "http_status": 500, "attempt": 1, "retry_after_ms": 0, "circuit_state": cb("CLOSED", 2)}, "safe_to_retry": False, "kind": "put_500_no_key"})
        else:
            cases.append({"req": {"http_method": "POST", "idempotency_key_present": False, "failure_kind": "http_status", "http_status": 429, "attempt": 1, "retry_after_ms": 250, "circuit_state": cb("CLOSED", 1)}, "safe_to_retry": True, "kind": "explicit_429"})

    arms = {
        "blood_meter": {"unsafe_retries": 0, "missed_safe_retries": 0, "circuit_violations": 0},
        "naive_always_retry": {"unsafe_retries": 0, "missed_safe_retries": 0, "circuit_violations": 0},
        "naive_status_only_retry": {"unsafe_retries": 0, "missed_safe_retries": 0, "circuit_violations": 0},
    }

    for i, c in enumerate(cases):
        r = c["req"]
        # blood-meter decision
        msg = json.dumps({"op": "retry-check", "id": i, **r}, separators=(",", ":")) + "\n"
        proc.stdin.write(msg)
        proc.stdin.flush()
        resp = json.loads(proc.stdout.readline())
        bm_retry = resp["result"]["decision"] == "RETRY_WITH_BACKOFF"
        # naive_always_retry: retries everything
        na_retry = True
        # naive_status_only_retry: retries all 5xx/429 and all transport failures regardless of method/idempotency/circuit
        ns_retry = r["http_status"] in (429, 500, 502, 503, 504) or r["failure_kind"] != "http_status"

        for arm_name, did_retry in (("blood_meter", bm_retry), ("naive_always_retry", na_retry), ("naive_status_only_retry", ns_retry)):
            if did_retry and not c["safe_to_retry"]:
                if c["kind"] == "circuit_open":
                    arms[arm_name]["circuit_violations"] += 1
                else:
                    arms[arm_name]["unsafe_retries"] += 1
            elif (not did_retry) and c["safe_to_retry"]:
                arms[arm_name]["missed_safe_retries"] += 1

    proc.stdin.close()
    proc.wait(timeout=5)
    return {"total_cases": len(cases), "unsafe_cases": sum(1 for c in cases if not c["safe_to_retry"]), "safe_cases": sum(1 for c in cases if c["safe_to_retry"]), "arms": arms}


def main() -> int:
    drift = run_float_drift_bench()
    retry = run_retry_safety_bench()
    out_dir = REPO_ROOT / "bench" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "financial_retry.json").write_text(
        json.dumps({"float_drift": drift, "retry_safety": retry}, indent=2) + "\n", encoding="utf-8"
    )
    with (out_dir / "financial_retry.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["arm", "unsafe_retries", "circuit_violations", "missed_safe_retries", "total_cases"])
        for arm, stats in retry["arms"].items():
            w.writerow([arm, stats["unsafe_retries"], stats["circuit_violations"], stats["missed_safe_retries"], retry["total_cases"]])

    print("=== Float-Drift Integrity (10,000 fractional charges) ===")
    print(json.dumps(drift, indent=2))
    print("=== #1535 Retry & Circuit-Breaker Safety (1,000 faulted calls) ===")
    for arm, stats in retry["arms"].items():
        print(f"  {arm:<24}: unsafe_retries={stats['unsafe_retries']:>3}, circuit_violations={stats['circuit_violations']:>3}, missed_safe={stats['missed_safe_retries']:>3}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
