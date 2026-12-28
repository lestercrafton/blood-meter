#!/usr/bin/env python3
"""Deterministic generator for the 500-operation blood-meter benchmark corpus."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import json
import random
from pathlib import Path
from typing import Any

CORPUS_PATH = Path(__file__).resolve().parent / "fixtures" / "corpus_500.jsonl"
SEED = 20261228

MODELS = [
    "claude-sonnet-4-6",
    "claude-opus-4-6",
    "claude-haiku-4-5",
    "gpt-4o",
    "gpt-4o-mini",
    "dispatch-meter-v1",
]


def build_corpus() -> list[dict[str, Any]]:
    rng = random.Random(SEED)
    items: list[dict[str, Any]] = []
    idx = 0

    def add_item(
        category: str,
        subclass: str,
        op: str,
        expected_exit: int,
        payload_fields: dict[str, Any],
    ) -> None:
        nonlocal idx
        req = {"op": op, "id": idx, **payload_fields}
        items.append({
            "id": idx,
            "category": category,
            "subclass": subclass,
            "op": op,
            "expected_exit": expected_exit,
            "request": req,
        })
        idx += 1

    # ------------------------------------------------------------------
    # 1. Budget Ledger Operations (150 items: 90 allow / 60 deny)
    # ------------------------------------------------------------------
    for i in range(60):
        model = MODELS[i % len(MODELS)]
        in_tok = rng.randint(500, 12000)
        out_tok = rng.randint(100, 3000)
        cached_tok = rng.randint(0, 4000)
        add_item("budget", "reserve_settle_allow", "budget", 0, {
            "cap_micro_usd": 5_000_000,
            "max_steps": 6,
            "ops": [
                {
                    "op": "reserve",
                    "ticket_key": f"t_{i}_a",
                    "model": model,
                    "max_input_tokens": in_tok + 1000,
                    "max_output_tokens": out_tok + 500,
                    "max_cached_tokens": cached_tok,
                },
                {
                    "op": "settle",
                    "ticket_key": f"t_{i}_a",
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "cached_tokens": cached_tok,
                },
                {
                    "op": "charge_direct",
                    "model": "gpt-4o-mini",
                    "input_tokens": 200,
                    "output_tokens": 100,
                    "cached_tokens": 0,
                },
            ],
        })

    for i in range(30):
        model = MODELS[i % len(MODELS)]
        add_item("budget", "reserve_release_allow", "budget", 0, {
            "cap_micro_usd": 1_000_000,
            "max_steps": 4,
            "ops": [
                {
                    "op": "reserve",
                    "ticket_key": f"rel_{i}",
                    "model": model,
                    "max_input_tokens": 4000,
                    "max_output_tokens": 1000,
                },
                {"op": "release", "ticket_key": f"rel_{i}"},
                {
                    "op": "reserve",
                    "ticket_key": f"rel_{i}_2",
                    "model": model,
                    "max_input_tokens": 2000,
                    "max_output_tokens": 500,
                },
                {
                    "op": "settle",
                    "ticket_key": f"rel_{i}_2",
                    "input_tokens": 1500,
                    "output_tokens": 400,
                },
            ],
        })

    for i in range(30):
        add_item("budget", "budget_exceeded_deny", "budget", 1, {
            "cap_micro_usd": 1_000,
            "max_steps": 5,
            "ops": [
                {
                    "op": "reserve",
                    "ticket_key": f"ov_{i}",
                    "model": "claude-opus-4-6",
                    "max_input_tokens": 10_000,
                    "max_output_tokens": 2_000,
                },
            ],
        })

    for i in range(15):
        add_item("budget", "step_cap_deny", "budget", 1, {
            "cap_micro_usd": 10_000_000,
            "max_steps": 1,
            "ops": [
                {"op": "charge_direct", "model": "gpt-4o-mini", "input_tokens": 100, "output_tokens": 50},
                {"op": "charge_direct", "model": "gpt-4o-mini", "input_tokens": 100, "output_tokens": 50},
            ],
        })

    for i in range(15):
        add_item("budget", "unsettled_ticket_deny", "budget", 1, {
            "cap_micro_usd": 500_000,
            "max_steps": 3,
            "auto_release_open": False,
            "ops": [
                {"op": "reserve", "ticket_key": f"unsettled_{i}", "model": "dispatch-meter-v1", "max_input_tokens": 1000, "max_output_tokens": 200},
            ],
        })

    # ------------------------------------------------------------------
    # 2. #1535 Retry & Circuit-Breaker Operations (125 items: 55 retry / 70 block)
    # ------------------------------------------------------------------
    indet_failures = ["broken_pipe", "connection_reset", "timeout_after_send", "unexpected_eof", "unknown_transport"]
    presend_failures = ["connect_refused", "dns_error", "tls_handshake_failed", "pool_closed_before_send"]
    unsafe_methods = ["POST", "PUT", "PATCH", "DELETE"]
    safe_methods = ["GET", "HEAD", "OPTIONS", "TRACE"]

    # 25 safe methods retrying on indeterminate failures
    for i in range(25):
        add_item("retry", "safe_method_retry", "retry-check", 0, {
            "http_method": safe_methods[i % len(safe_methods)],
            "idempotency_key_present": False,
            "failure_kind": indet_failures[i % len(indet_failures)],
            "http_status": 0,
            "attempt": (i % 2) + 1,
            "retry_after_ms": 0,
            "circuit_state": {
                "state": "CLOSED", "consecutive_failures": 0, "failure_threshold": 4,
                "half_open_successes": 0, "half_open_target": 2, "open_elapsed_ms": 0, "open_cooldown_ms": 5000,
            },
        })

    # 30 unsafe methods WITH idempotency key or pre-send/429/503 -> allow retry
    for i in range(30):
        if i % 3 == 0:
            fk, hs, idem = presend_failures[i % len(presend_failures)], 0, False
        elif i % 3 == 1:
            fk, hs, idem = "http_status", (429 if i % 2 == 0 else 503), False
        else:
            fk, hs, idem = indet_failures[i % len(indet_failures)], 0, True
        add_item("retry", "idempotent_or_presend_retry", "retry-check", 0, {
            "http_method": unsafe_methods[i % len(unsafe_methods)],
            "idempotency_key_present": idem,
            "failure_kind": fk,
            "http_status": hs,
            "attempt": 1,
            "retry_after_ms": 500 if hs == 429 else 0,
            "circuit_state": {
                "state": "CLOSED", "consecutive_failures": 0, "failure_threshold": 5,
                "half_open_successes": 0, "half_open_target": 2, "open_elapsed_ms": 0, "open_cooldown_ms": 5000,
            },
        })

    # 35 #1535 unsafe methods WITHOUT idempotency key on indeterminate failure -> DO_NOT_RETRY_UNSAFE (exit 1)
    for i in range(35):
        use_http = (i % 4 == 3)
        add_item("retry", "unsafe_1535_blocked", "retry-check", 1, {
            "http_method": unsafe_methods[i % len(unsafe_methods)],
            "idempotency_key_present": False,
            "failure_kind": "http_status" if use_http else indet_failures[i % len(indet_failures)],
            "http_status": 502 if use_http else 0,
            "attempt": 1,
            "retry_after_ms": 0,
            "circuit_state": {
                "state": "CLOSED", "consecutive_failures": 0, "failure_threshold": 5,
                "half_open_successes": 0, "half_open_target": 2, "open_elapsed_ms": 0, "open_cooldown_ms": 5000,
            },
        })

    # 20 circuit open / threshold trip -> CIRCUIT_OPEN (exit 1)
    for i in range(20):
        is_open = i % 2 == 0
        add_item("retry", "circuit_open_blocked", "retry-check", 1, {
            "http_method": "GET",
            "idempotency_key_present": False,
            "failure_kind": "http_status",
            "http_status": 503,
            "attempt": 1,
            "retry_after_ms": 0,
            "circuit_state": {
                "state": "OPEN" if is_open else "CLOSED",
                "consecutive_failures": 3 if is_open else 2,
                "failure_threshold": 3,
                "half_open_successes": 0,
                "half_open_target": 2,
                "open_elapsed_ms": 1000 if is_open else 0,
                "open_cooldown_ms": 5000,
            },
        })

    # 15 permanent 400/404 or max_attempts exhausted -> ABORT_PERMANENT (exit 1)
    for i in range(15):
        perm_http = i % 2 == 0
        add_item("retry", "permanent_or_exhausted", "retry-check", 1, {
            "http_method": "GET",
            "idempotency_key_present": False,
            "failure_kind": "http_status" if perm_http else "connection_reset",
            "http_status": 404 if perm_http else 0,
            "attempt": 1 if perm_http else 3,
            "retry_after_ms": 0,
            "max_attempts": 3,
            "circuit_state": {
                "state": "CLOSED", "consecutive_failures": 0, "failure_threshold": 5,
                "half_open_successes": 0, "half_open_target": 1, "open_elapsed_ms": 0, "open_cooldown_ms": 5000,
            },
        })

    # ------------------------------------------------------------------
    # 3. Draft 2020-12 JSON Schema Operations (125 items: 70 valid / 55 invalid)
    # ------------------------------------------------------------------
    compute_schema = {
        "$defs": {
            "quota": {
                "type": "object",
                "required": ["max_usd", "step_cap"],
                "properties": {
                    "max_usd": {"type": "number", "minimum": 0.01, "multipleOf": 0.01},
                    "step_cap": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "additionalProperties": False,
            }
        },
        "type": "object",
        "required": ["job_id", "tier", "tags", "quota"],
        "properties": {
            "job_id": {"type": "string", "minLength": 3, "maxLength": 32},
            "tier": {"enum": ["batch", "realtime", "canary"]},
            "tags": {"prefixItems": [{"type": "string"}], "items": {"type": "integer"}, "uniqueItems": True},
            "quota": {"$ref": "#/$defs/quota"},
        },
        "if": {"properties": {"tier": {"const": "canary"}}},
        "then": {"properties": {"quota": {"properties": {"step_cap": {"maximum": 10}}}}},
        "additionalProperties": False,
    }

    for i in range(70):
        tier = ["batch", "realtime", "canary"][i % 3]
        step_cap = 5 if tier == "canary" else (10 + (i % 50))
        max_usd = round((i % 20 + 1) * 0.25, 2)
        add_item("schema", "compute_schema_valid", "validate-schema", 0, {
            "schema": compute_schema,
            "instance": {
                "job_id": f"job-😀-{i:03d}",
                "tier": tier,
                "tags": ["v1", i + 1, i + 2],
                "quota": {"max_usd": max_usd, "step_cap": step_cap},
            },
        })

    for i in range(55):
        mode = i % 5
        if mode == 0:
            # 1.0 integer pass vs 1.5 integer fail
            inst = {"job_id": f"job-{i:03d}", "tier": "batch", "tags": ["v1", 1], "quota": {"max_usd": 1.50, "step_cap": 1.5}}
        elif mode == 1:
            # uniqueItems canonical 1 vs 1.0 fail
            inst = {"job_id": f"job-{i:03d}", "tier": "realtime", "tags": ["v1", 1, 1.0], "quota": {"max_usd": 2.0, "step_cap": 5}}
        elif mode == 2:
            # conditional canary step_cap > 10 fail
            inst = {"job_id": f"job-{i:03d}", "tier": "canary", "tags": ["v1"], "quota": {"max_usd": 1.0, "step_cap": 25}}
        elif mode == 3:
            # multipleOf 0.01 fail
            inst = {"job_id": f"job-{i:03d}", "tier": "batch", "tags": ["v1"], "quota": {"max_usd": 1.005, "step_cap": 5}}
        else:
            # additionalProperties: false fail
            inst = {"job_id": f"job-{i:03d}", "tier": "batch", "tags": ["v1"], "quota": {"max_usd": 1.0, "step_cap": 5}, "extra": True}
        add_item("schema", "compute_schema_invalid", "validate-schema", 1, {
            "schema": compute_schema,
            "instance": inst,
        })

    # ------------------------------------------------------------------
    # 4. Combined Gate + Synthetic Energy-Dispatch Scenarios (100 items: 60 pass / 40 deny)
    # ------------------------------------------------------------------
    dispatch_schema = {
        "$defs": {
            "window": {
                "type": "object",
                "required": ["hour_utc", "target_kw", "mode"],
                "properties": {
                    "hour_utc": {"type": "integer", "minimum": 0, "maximum": 23},
                    "target_kw": {"type": "number", "minimum": -1000, "maximum": 1000, "multipleOf": 0.25},
                    "mode": {"oneOf": [{"const": "charge"}, {"const": "discharge"}, {"const": "idle"}]},
                },
                "additionalProperties": False,
            }
        },
        "type": "object",
        "required": ["site_code", "dispatch_id", "window", "devices_isolated"],
        "properties": {
            "site_code": {"type": "string", "minLength": 4, "maxLength": 24},
            "dispatch_id": {"type": "string", "minLength": 4, "maxLength": 32},
            "window": {"$ref": "#/$defs/window"},
            "devices_isolated": {"const": True},
        },
        "additionalProperties": False,
    }

    for i in range(60):
        hour = i % 24
        kw = ((i % 16) - 8) * 12.5
        mode = "charge" if kw < 0 else ("discharge" if kw > 0 else "idle")
        circuit_st = "HALF_OPEN" if i % 5 == 0 else "CLOSED"
        add_item("gate", "energy_dispatch_gate_pass", "gate", 0, {
            "budget": {
                "cap_micro_usd": 200_000,
                "max_steps": 4,
                "ops": [
                    {"op": "reserve", "ticket_key": f"d_{i}", "model": "dispatch-meter-v1", "max_input_tokens": 5000, "max_output_tokens": 1000},
                    {"op": "settle", "ticket_key": f"d_{i}", "input_tokens": 2500, "output_tokens": 600, "cached_tokens": 400},
                ],
            },
            "retry": {
                "http_method": "POST",
                "idempotency_key_present": True,
                "failure_kind": "none",
                "http_status": 0,
                "attempt": 1,
                "retry_after_ms": 0,
                "circuit_state": {
                    "state": "OPEN" if circuit_st == "HALF_OPEN" else "CLOSED",
                    "consecutive_failures": 3 if circuit_st == "HALF_OPEN" else 0,
                    "failure_threshold": 3,
                    "half_open_successes": 0,
                    "half_open_target": 2,
                    "open_elapsed_ms": 6000 if circuit_st == "HALF_OPEN" else 0,
                    "open_cooldown_ms": 5000,
                },
            },
            "schema": {
                "schema": dispatch_schema,
                "instance": {
                    "site_code": f"sim-grid-{i % 10:02d}",
                    "dispatch_id": f"disp-{hour:02d}-{i:03d}",
                    "window": {"hour_utc": hour, "target_kw": kw, "mode": mode},
                    "devices_isolated": True,
                },
            },
        })

    for i in range(40):
        fail_kind = i % 4
        cap = 500 if fail_kind == 0 else 200_000
        open_elapsed = 500 if fail_kind == 1 else 6000
        circuit_st = "OPEN" if fail_kind == 1 else "CLOSED"
        devices_iso = False if fail_kind == 2 else True
        target_kw = 10.1 if fail_kind == 3 else 25.5
        add_item("gate", "energy_dispatch_gate_deny", "gate", 1, {
            "budget": {
                "cap_micro_usd": cap,
                "max_steps": 3,
                "ops": [
                    {"op": "reserve", "ticket_key": f"dg_{i}", "model": "dispatch-meter-v1", "max_input_tokens": 5000, "max_output_tokens": 1000},
                    {"op": "settle", "ticket_key": f"dg_{i}", "input_tokens": 2500, "output_tokens": 600},
                ],
            },
            "retry": {
                "http_method": "POST",
                "idempotency_key_present": True,
                "failure_kind": "none",
                "http_status": 0,
                "attempt": 1,
                "retry_after_ms": 0,
                "circuit_state": {
                    "state": circuit_st,
                    "consecutive_failures": 3 if circuit_st == "OPEN" else 0,
                    "failure_threshold": 3,
                    "half_open_successes": 0,
                    "half_open_target": 2,
                    "open_elapsed_ms": open_elapsed,
                    "open_cooldown_ms": 5000,
                },
            },
            "schema": {
                "schema": dispatch_schema,
                "instance": {
                    "site_code": f"sim-grid-{i % 10:02d}",
                    "dispatch_id": f"disp-deny-{i:03d}",
                    "window": {"hour_utc": i % 24, "target_kw": target_kw, "mode": "discharge"},
                    "devices_isolated": devices_iso,
                },
            },
        })

    assert len(items) == 500, f"Expected 500 corpus items, got {len(items)}"
    return items


def main() -> int:
    CORPUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    items = build_corpus()
    with CORPUS_PATH.open("w", encoding="utf-8", newline="\n") as fh:
        for item in items:
            fh.write(json.dumps(item, separators=(",", ":"), ensure_ascii=False) + "\n")
    counts: dict[str, int] = {}
    for item in items:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    print(f"Generated {len(items)} corpus items -> {CORPUS_PATH}")
    print("Category breakdown:", counts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
