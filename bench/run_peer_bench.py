#!/usr/bin/env python3
"""3-trial interleaved peer benchmark: blood-meter vs real Node ajv (Ajv2020)
and Python jsonschema (Draft202012Validator) on a 500-validation Draft 2020-12
workload (nested energy-dispatch, agent tool-call, and API metering schemas).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import resource
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BIN = REPO_ROOT / "cli" / "blood-meter"

SCHEMAS: dict[str, dict[str, Any]] = {
    "dispatch_order": {
        "type": "object",
        "required": ["site_id", "window_hour", "max_kw", "tariff_micro_usd", "mode", "tags"],
        "additionalProperties": False,
        "properties": {
            "site_id": {"type": "string", "minLength": 3, "maxLength": 40},
            "window_hour": {"type": "integer", "minimum": 0, "maximum": 23},
            "max_kw": {"type": "number", "exclusiveMinimum": 0, "maximum": 5000},
            "tariff_micro_usd": {"type": "integer", "minimum": 0, "multipleOf": 100},
            "mode": {"enum": ["charge", "discharge", "hold", "curtail"]},
            "tags": {"type": "array", "minItems": 1, "maxItems": 8, "uniqueItems": True, "items": {"type": "string", "minLength": 1}},
            "approval": {
                "type": "object",
                "required": ["grant_id", "approved_hour"],
                "properties": {
                    "grant_id": {"type": "string", "minLength": 4},
                    "approved_hour": {"type": "integer", "minimum": 0, "maximum": 23},
                },
            },
        },
    },
    "agent_tool_call": {
        "type": "object",
        "required": ["tool", "attempt", "budget_micro_usd", "payload"],
        "properties": {
            "tool": {"type": "string", "minLength": 2, "maxLength": 64},
            "attempt": {"type": "integer", "minimum": 1, "maximum": 5},
            "idempotency_key": {"type": "string", "minLength": 8},
            "budget_micro_usd": {"type": "integer", "minimum": 1, "maximum": 100000000},
            "payload": {
                "oneOf": [
                    {"type": "object", "required": ["query"], "properties": {"query": {"type": "string", "minLength": 1}}},
                    {"type": "object", "required": ["amount", "currency"], "properties": {"amount": {"type": "integer", "minimum": 1}, "currency": {"enum": ["USD", "EUR"]}}},
                ]
            },
        },
        "if": {"properties": {"tool": {"const": "payments.charge"}}},
        "then": {"required": ["idempotency_key"]},
    },
    "gpu_reservation": {
        "$defs": {
            "region": {"enum": ["us-east", "us-west", "eu-central"]},
        },
        "type": "object",
        "required": ["cluster", "gpu_count", "duration_mins", "spot_ok"],
        "properties": {
            "cluster": {"$ref": "#/$defs/region"},
            "gpu_count": {"type": "integer", "minimum": 1, "maximum": 64},
            "duration_mins": {"type": "integer", "minimum": 15, "maximum": 1440, "multipleOf": 15},
            "spot_ok": {"type": "boolean"},
            "labels": {"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer", "minimum": 0}], "items": {"type": "string"}},
        },
    },
}


def make_workload(n: int = 500) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    keys = list(SCHEMAS.keys())
    for i in range(n):
        sid = keys[i % len(keys)]
        bad = (i % 5) == 4
        if sid == "dispatch_order":
            inst = {
                "site_id": f"site-{i:04d}",
                "window_hour": (i % 24) if not bad else 25,
                "max_kw": 250.5,
                "tariff_micro_usd": 125000 if not bad else 125050,
                "mode": "discharge",
                "tags": ["microgrid", "peak"] if not bad else ["dup", "dup"],
                "approval": {"grant_id": f"gr-{i}", "approved_hour": i % 24},
            }
        elif sid == "agent_tool_call":
            if i % 2 == 0:
                inst = {
                    "tool": "payments.charge",
                    "attempt": 1,
                    "budget_micro_usd": 500000,
                    "payload": {"amount": 2500, "currency": "USD"},
                }
                if not bad:
                    inst["idempotency_key"] = f"idem-key-{i:06d}"
            else:
                inst = {
                    "tool": "search.docs",
                    "attempt": 1 if not bad else 9,
                    "budget_micro_usd": 20000,
                    "payload": {"query": "tariff schedule"},
                }
        else:
            inst = {
                "cluster": "us-east" if not bad else "ap-unknown",
                "gpu_count": 4,
                "duration_mins": 60 if not bad else 47,
                "spot_ok": True,
                "labels": ["batch", i % 10, "v2"],
            }
        items.append({"schema_id": sid, "instance": inst, "expected": not bad})
    return items


def pct(vals: list[float], p: float) -> float:
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


def run_blood(binary: Path, items: list[dict[str, Any]], use_cache: bool, warmup: int) -> dict[str, Any]:
    env = os.environ.copy()
    env["BLOOD_TOOLCHAIN_AUTO"] = "0"
    env["BLOOD_OFFLINE"] = "1"
    proc = subprocess.Popen(
        [str(binary), "--session"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    if use_cache:
        for sid, sch in SCHEMAS.items():
            reg = json.dumps({"op": "register-schema", "schema_id": sid, "schema": sch}, separators=(",", ":"))
            proc.stdin.write(reg + "\n")
            proc.stdin.flush()
            resp = json.loads(proc.stdout.readline())
            assert resp.get("exit_code") == 0, f"register-schema failed: {resp}"

    def one(it: dict[str, Any]) -> tuple[bool, float]:
        if use_cache:
            req = {"op": "validate-schema", "schema_id": it["schema_id"], "instance": it["instance"]}
        else:
            req = {"op": "validate-schema", "schema": SCHEMAS[it["schema_id"]], "instance": it["instance"]}
        line = json.dumps(req, separators=(",", ":")) + "\n"
        t0 = time.perf_counter()
        proc.stdin.write(line)
        proc.stdin.flush()
        raw = proc.stdout.readline()
        dt = (time.perf_counter() - t0) * 1000.0
        resp = json.loads(raw)
        return bool(resp["result"]["valid"]), dt

    for it in items[:warmup]:
        one(it)
    lats: list[float] = []
    ok_n = 0
    t_wall0 = time.perf_counter()
    for it in items:
        valid, dt = one(it)
        lats.append(dt)
        if valid == it["expected"]:
            ok_n += 1
    wall_ms = (time.perf_counter() - t_wall0) * 1000.0
    rss_kb = 0
    try:
        ps = subprocess.check_output(["ps", "-o", "rss=", "-p", str(proc.pid)], text=True).strip()
        if ps:
            rss_kb = int(ps)
    except Exception:
        pass
    proc.stdin.close()
    proc.wait(timeout=5)
    return {
        "runner": "blood_session_cached" if use_cache else "blood_session_inline",
        "wall_ms": wall_ms,
        "ops_s": len(items) / (wall_ms / 1000.0),
        "p50_ms": pct(lats, 50),
        "p95_ms": pct(lats, 95),
        "p99_ms": pct(lats, 99),
        "rss_kb": rss_kb,
        "correct": ok_n,
        "total": len(items),
    }


def run_ajv_peer(ajv_dir: Path, items: list[dict[str, Any]], precompile: bool, warmup: int) -> dict[str, Any]:
    driver = r"""
const fs = require("fs");
const path = require("path");
const { performance } = require("perf_hooks");
const Ajv2020 = require(path.join(process.argv[1], "node_modules", "ajv", "dist", "2020")).default;
const precompile = process.argv[2] === "1";
const warmup = Number(process.argv[3]);
const data = JSON.parse(fs.readFileSync(0, "utf8"));
const schemas = data.schemas;
const items = data.items;
const compiled = {};
const ajv = new Ajv2020({ strict: false, validateFormats: false, allErrors: false });
if (precompile) {
  for (const [k, s] of Object.entries(schemas)) compiled[k] = ajv.compile(s);
}
function one(it) {
  const t0 = performance.now();
  let v;
  if (precompile) {
    v = Boolean(compiled[it.schema_id](it.instance));
  } else {
    const fn = new Ajv2020({ strict: false, validateFormats: false, allErrors: false }).compile(schemas[it.schema_id]);
    v = Boolean(fn(it.instance));
  }
  return [v, performance.now() - t0];
}
for (let i = 0; i < warmup; i++) one(items[i]);
const lats = [];
let correct = 0;
const w0 = performance.now();
for (const it of items) {
  const [v, dt] = one(it);
  lats.push(dt);
  if (v === it.expected) correct++;
}
const wall = performance.now() - w0;
lats.sort((a, b) => a - b);
const q = p => lats[Math.min(lats.length - 1, Math.max(0, Math.round((p / 100) * (lats.length - 1))))];
const rssKb = Math.round(process.memoryUsage().rss / 1024);
process.stdout.write(JSON.stringify({
  runner: precompile ? "ajv_compiled" : "ajv_fresh",
  wall_ms: wall,
  ops_s: items.length / (wall / 1000),
  p50_ms: q(50), p95_ms: q(95), p99_ms: q(99),
  rss_kb: rssKb, correct, total: items.length
}));
"""
    payload = json.dumps({"schemas": SCHEMAS, "items": items}, separators=(",", ":"))
    proc = subprocess.run(
        ["node", "-e", driver, str(ajv_dir), "1" if precompile else "0", str(warmup)],
        input=payload,
        text=True,
        capture_output=True,
        timeout=60,
        check=True,
    )
    return json.loads(proc.stdout)


def run_py_peer(py_venv: Path, items: list[dict[str, Any]], precompile: bool, warmup: int) -> dict[str, Any]:
    driver = r"""
import json, resource, sys, time
from jsonschema import Draft202012Validator
precompile = sys.argv[1] == "1"
warmup = int(sys.argv[2])
data = json.loads(sys.stdin.read())
schemas = data["schemas"]
items = data["items"]
compiled = {k: Draft202012Validator(s) for k, s in schemas.items()} if precompile else {}
def one(it):
    t0 = time.perf_counter()
    if precompile:
        v = bool(compiled[it["schema_id"]].is_valid(it["instance"]))
    else:
        v = bool(Draft202012Validator(schemas[it["schema_id"]]).is_valid(it["instance"]))
    return v, (time.perf_counter() - t0) * 1000.0
for it in items[:warmup]:
    one(it)
lats = []
correct = 0
w0 = time.perf_counter()
for it in items:
    v, dt = one(it)
    lats.append(dt)
    if v == it["expected"]:
        correct += 1
wall = (time.perf_counter() - w0) * 1000.0
lats.sort()
def q(p): return lats[min(len(lats)-1, max(0, int(round((p/100.0)*(len(lats)-1)))))]
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
rss_kb = int(rss / 1024) if sys.platform == "darwin" else int(rss)
print(json.dumps({
    "runner": "py_jsonschema_compiled" if precompile else "py_jsonschema_fresh",
    "wall_ms": wall, "ops_s": len(items) / (wall / 1000.0),
    "p50_ms": q(50), "p95_ms": q(95), "p99_ms": q(99),
    "rss_kb": rss_kb, "correct": correct, "total": len(items),
}))
"""
    payload = json.dumps({"schemas": SCHEMAS, "items": items}, separators=(",", ":"))
    proc = subprocess.run(
        [str(py_venv / "bin" / "python"), "-c", driver, "1" if precompile else "0", str(warmup)],
        input=payload,
        text=True,
        capture_output=True,
        timeout=60,
        check=True,
    )
    return json.loads(proc.stdout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--binary", type=Path, default=DEFAULT_BIN)
    ap.add_argument("--ajv-dir", type=Path, required=True)
    ap.add_argument("--py-venv", type=Path, required=True)
    ap.add_argument("--include-cached", action="store_true")
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--count", type=int, default=500)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--out-prefix", type=str, required=True)
    args = ap.parse_args()

    items = make_workload(args.count)
    out_dir = REPO_ROOT / "bench" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    all_rows: dict[str, list[dict[str, Any]]] = {}

    for t in range(1, args.trials + 1):
        trial_rows: list[dict[str, Any]] = [
            run_blood(args.binary, items, use_cache=False, warmup=args.warmup),
        ]
        if args.include_cached:
            trial_rows.append(run_blood(args.binary, items, use_cache=True, warmup=args.warmup))
        trial_rows.extend(
            [
                run_ajv_peer(args.ajv_dir, items, precompile=False, warmup=args.warmup),
                run_ajv_peer(args.ajv_dir, items, precompile=True, warmup=args.warmup),
                run_py_peer(args.py_venv, items, precompile=False, warmup=args.warmup),
                run_py_peer(args.py_venv, items, precompile=True, warmup=args.warmup),
            ]
        )
        csv_path = out_dir / f"{args.out_prefix}_trial_{t}.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["runner", "wall_ms", "ops_s", "p50_ms", "p95_ms", "p99_ms", "rss_kb", "correct", "total"])
            w.writeheader()
            for r in trial_rows:
                w.writerow(r)
                all_rows.setdefault(r["runner"], []).append(r)

    print(f"=== Peer Benchmark Summary ({args.out_prefix}, {args.trials} interleaved trials x {args.count}) ===")
    print(f"{'Runner':<24} {'MedWall(ms)':>11} {'MedOps/s':>10} {'p50(ms)':>9} {'p95(ms)':>9} {'RSS(KB)':>9} {'Correct':>10}")
    for name, rows in all_rows.items():
        print(
            f"{name:<24} "
            f"{statistics.median(r['wall_ms'] for r in rows):>11.2f} "
            f"{statistics.median(r['ops_s'] for r in rows):>10.1f} "
            f"{statistics.median(r['p50_ms'] for r in rows):>9.4f} "
            f"{statistics.median(r['p95_ms'] for r in rows):>9.4f} "
            f"{int(statistics.median(r['rss_kb'] for r in rows)):>9d} "
            f"{rows[0]['correct']}/{rows[0]['total']:>4d}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
