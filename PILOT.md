# `blood-meter` Commercial Evaluation & Pilot Guide (`v0.4.0`)

`blood-meter` is a deterministic, zero-capability (`core/` `caps: []`) agent metering and preflight gate written in Anomaly's [Blood](https://github.com/anomalyco/blood) programming language (`blood 0.0.25`), dual-licensed under **MIT OR Apache-2.0**. Every claim below maps directly to a reproducible offline verifier (`python3 -B -I bench/recount_accepted.py` and `make test`).

---

## Top 5 Commercial Benefits

### 1. Runaway Agent Spend FinOps Cap (Exact Integer `micro_usd` + Linear `BudgetTicket`)
Autonomous agent loops fail expensively when pricing calculations drift under IEEE-754 floating-point math or when reservations leak across early returns.
- **Mechanism**: Every reservation returns a compile-time linear `BudgetTicket` that must be consumed exactly once by `settle_ticket` or `release_ticket` (`linear_not_consumed`, `use_after_move` rejected at compile time). All money uses exact `u64` `micro_usd` (`\$1 = 1_000_000`) with checked/wide integer math and conservation invariant `reserved + spent + remaining == cap` proved across 256 seeds on both `--engine vm` and `--release`.
- **Measured Evidence (`bench/results/financial_retry.json`)**: Across `10,000` fractional micro-USD charges (exact sum `3,666,400` micro-USD / `\$3.6664`), IEEE-754 `f64` drifts by `+7.079e-13` USD (`f64_sum_usd = 3.666400000001`), falsely rejects a strict `\$3.6664` (`10k`) cap (`f64_10k_cap_false_reject: true`), and fails the canonical `0.1 + 0.2 > 0.3` comparison (`f64_01_02_gt_03_bug: true`). `blood-meter` holds `0` drift (`blood_meter_exact_micro_usd_ok: true`).

### 2. Zero Double-Charge / Duplicate-Side-Effect Retries (`anomalyco/blood#1535`)
Generic HTTP retry middleware retries `POST`/`PUT`/`PATCH`/`DELETE` after broken reused connections or `500`/`502`/`504` timeouts when the upstream server may already have committed the charge or mutation.
- **Mechanism**: `core/src/retry.blood` classifies `(method, idempotency_key_present, failure_kind, http_status, attempt, retry_after_ms, circuit_state)` into `RETRY_WITH_BACKOFF`, `DO_NOT_RETRY_UNSAFE`, `CIRCUIT_OPEN`, or `ABORT_PERMANENT`, with deterministic bounded exponential backoff and `CLOSED -> OPEN -> HALF_OPEN` transitions that do not trip on permanent `4xx` errors.
- **Measured Evidence (`bench/results/financial_retry.json`)**: Across `1,000` faulted calls (`500` unsafe, `500` safe):
  - `blood-meter`: **`0` unsafe retries**, **`0` circuit violations**, **`0` missed safe retries**.
  - `naive_always_retry`: **`400` unsafe retries**, **`100` circuit violations**, `0` missed safe retries.
  - `naive_status_only_retry`: **`400` unsafe retries**, **`100` circuit violations**, `0` missed safe retries.

### 3. Deterministic Tool-Schema Gate (`100.00%` — `1,262/1,262` Official Draft 2020-12 Core)
Agent tool calls that silently pass broken payloads or regex ReDoS traps create costly downstream failures and unpredictable latency.
- **Mechanism**: `core/src/schema2020.blood` + `core/src/regex_nfa.blood` (linear-time ReDoS-proof Thompson NFA) + `core/src/uri.blood` (RFC 3986 URI & pointer resolver) implement full Draft 2020-12 core including `pattern`, `patternProperties`, `propertyNames`, `dependentRequired`, `dependentSchemas`, `contains`/`minContains`/`maxContains`, `unevaluatedProperties`, `unevaluatedItems`, embedded `$id`/`$anchor`/`$dynamicAnchor`/`$dynamicRef`, `$vocabulary`, and inline `external_schemas` (zero network access). Unregistered remote `$ref`, unregistered custom `$schema`, and invalid regex syntax still fail closed with `SchemaError` (exit `2`).
- **Measured Evidence (`bench/recount_accepted.py`, `JSON-Schema-Test-Suite` SHA `5010d028b8ad`, `1,262` core Draft 2020-12 cases, `externalSchemas` enabled apples-to-apples)**:
  - `blood_meter_v040` (`blood 0.0.25`): **`1,262/1,262` PASS (`100.00%`)**, **`0` FAIL**, **`0` UNSUP**.
  - `python_jsonschema_2020` (`4.26.0`): `1,252/1,262` (`99.21%`), `4` FAIL, `6` UNSUP (`99.68%` supported accuracy).
  - `ajv_2020` (`8.21.0`): `1,188/1,262` (`94.14%`), `44` FAIL, `30` UNSUP (`96.43%` supported accuracy).

### 4. High-Density Sidecar / Edge Economics (`2.34 MB` RSS & `63,356.3 ops/s` Cached)
Running per-agent Python or Node.js validation sidecars multiplies memory footprint and cold-start latency across multi-tenant agent fleets.
- **Mechanism**: Persistent `--session` mode with bounded `SchemaCache` (`register-schema`, `MAX_CACHED_SCHEMAS = 64`) compiles nested schemas once and reuses them by `schema_id`.
- **Measured Evidence (`bench/recount_accepted.py`, 3 interleaved trials × 500 nested energy/agent/GPU schemas, median of 3, live `blood 0.0.25`)**:
  - `blood_session_cached`: **`7.89 ms` wall**, **`63,356.3 ops/s`**, **`0.0106 ms` p50**, **`0.0142 ms` p95**, **`2,400 KB` (`2.34 MB`) RSS**.
  - **`2.23×` faster** than `blood_session_inline` (`28,466.9 ops/s`, `p50 0.0252 ms`).
  - **`1.54×` faster** and **`9.7×` less RAM** than `py_jsonschema_compiled` (`41,057.1 ops/s`, `23,232 KB` RSS).
  - **`233.5×` faster** and **`48.1×` less RAM** than `ajv_fresh` (`271.4 ops/s`, `115,557 KB` RSS).
  - *Honest trade-off*: in-process V8 JIT-compiled `ajv_compiled` (`746,454.7 ops/s`, `0.0007 ms` p50, `29,514 KB` RSS) is **`11.8×` faster** than `blood_session_cached` over subprocess IPC while using **`12.3×` more RAM** and failing `44` official Draft 2020-12 cases (`0` fails in `blood-meter`).

### 5. Auditable Compliance & Independent Replication
Regulated buyers need deterministic receipts, minimal blast radius, and reproducible verification without trusting a vendor SaaS endpoint.
- **Least-Privilege Split**: `core/` declares `caps: []` (zero I/O, zero `unsafe`, zero unaudited crypto/TLS); `cli/` declares `caps: [.Stdio, .Env]` (no `.Fs`, `.Net`, `.Process`, `.Clock`, `.Random`, `.Db`, `.Tty`, `.Scheduler`, `.Ffi`).
- **One-Command Audit**: `make check && make lint && make test && make test-vm && make test-release && make negative && make conformance && make mcp-test && python3 -B -I bench/recount_accepted.py` verifies everything offline with zero third-party network calls.

---

## Disposable 5-Domain Evaluation Pilots

Each pilot runs completely offline against synthetic/redacted JSONL traces using `./cli/blood-meter --session` (or `python3 -I mcp_stdio.py`) with zero production credentials or write access:

| Domain | Primary Risk Mitigated | Recommended `blood-meter` Gate | Concrete Pass/Fail Exit Criteria |
|---|---|---|---|
| **Agent Payments** | Double-charged `POST` retries & sub-cent float rounding drift | `budget` (`micro_usd`) + `retry-check` (idempotency key) | `0` unsafe retries on indeterminate `POST`/`PUT`, `0` micro-USD drift vs integer ledger across 10k replay ops |
| **GPU Reservations** | Over-committed burst allocations & leaked reservations on tool timeout | Linear `BudgetTicket` reserve/settle/release + `CIRCUIT_OPEN` | `reserved + spent + remaining == cap` on 100% of aborted/timed-out reservations; `0` calls sent while circuit open |
| **Energy Dispatch** | Invalid inverter/battery setpoints reaching field controllers | `gate` (`budget` + `retry-check` + cached Draft 2020-12 `schema_id`) | `100%` fail-closed rejection on malformed/out-of-range/unknown setpoint fields; p95 `< 0.05 ms` cached IPC |
| **Tool Infrastructure** | Multi-tenant sidecar RAM bloat & schema-parsing crashes | Persistent `--session` + `register-schema` (`MAX_CACHED_SCHEMAS = 64`) | Sidecar RSS `< 5 MB` under sustained 500-op nested-schema workload; `0` crashes on fuzz/oversize (`> 1 MiB`) lines |
| **Enterprise Purchasing** | Unbounded PO step loops & silent duplicate vendor PO submissions | `budget` (step cap + USD ceiling) + `retry-check` + `propertyNames`/`dependentRequired` schema | Hard stop before step `N+1` or cap overrun; `DO_NOT_RETRY_UNSAFE` emitted on unkeyed indeterminate `POST` |

---

## Illustrative Economic Model

> **Assumptions for discussion only — neither a quote nor measured savings.** Actual outcomes depend on your agent volume, error rates, remediation labor cost, infrastructure density, and existing gateway controls.

| Cost Driver | Example Input Assumption | Illustrative Monthly Formula | What to Plug In During Your Pilot |
|---|---|---|---|
| **Prevented duplicate-mutation incidents** | `100,000` mutating agent HTTP calls/mo × `0.5%` indeterminate transport failure rate × `10%` unkeyed | `100,000 × 0.005 × 0.10 = 50` risky retries/mo × your avg reversal/support cost | Actual unkeyed `POST`/`PUT`/`PATCH`/`DELETE` timeout rate from gateway logs |
| **Runaway loop spend ceiling** | `1` unguarded agent loop every quarter reaching `\$250–\$2,000` before manual alert | Hard-capped at configured `cap_micro_usd` before the next model call | Max observed single-incident token overrun cost |
| **Sidecar RAM density** | `200` isolated tenant validation sidecars: `~2.4 MB` (`blood-meter`) vs `~25 MB` (Python) vs `~31–125 MB` (Node/AJV) | `~4.5–24 GB` RAM headroom difference per `200` sidecars | Measured container RSS limit & cloud memory cost per GiB-month |
| **Engineering triage time** | Standardized `blood-meter/v1` JSON receipt vs ad-hoc log correlation | Pilot-measured MTTR delta per rejected tool call | Average minutes spent diagnosing malformed tool inputs & retry duplicates |
