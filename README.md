# `blood-meter` (`v0.3.0`)

[![License: MIT OR Apache-2.0](https://img.shields.io/badge/license-MIT%20OR%20Apache--2.0-blue.svg)](LICENSE-MIT)
[![Version: v0.3.0](https://img.shields.io/badge/version-v0.3.0-informational.svg)](CHANGELOG.md)
[![Blood Toolchain: 0.0.25](https://img.shields.io/badge/blood-0.0.25%20verified-orange.svg)](workspace.blood)

Overflow-safe token & micro-USD budget ledger (with compile-time linear `BudgetTicket` reserve/settle/release), `#1535` idempotency-safe retry & circuit-breaker engine, and strict JSON Schema Draft 2020-12 conformance validator (with compiled-schema cache, **`0` fails / `100.00%` supported accuracy** on the official test suite) written in Anomaly's [Blood](https://github.com/anomalyco/blood) programming language, dual-licensed under **MIT OR Apache-2.0**.

> **Status**: Pre-alpha (`v0.3.0`). Compiled and verified on live `blood 0.0.25 (store vintage #e480e909)` on `macOS 15.8.2 (24H232)` (`arm64`, Apple M3 Max). All accepted benchmarks (`json-schema-org/JSON-Schema-Test-Suite`, Node `ajv 8.21.0`, Python `jsonschema 4.26.0`, float-drift & `#1535` retry safety) reproduce offline via `python3 -B -I bench/recount_accepted.py`.

---

## Top 5 Commercial Benefits ([Full Evaluation & Pilot Guide](PILOT.md))

1. **Runaway Agent Spend FinOps Cap** — exact `u64` `micro_usd` (`\$1 = 1_000_000`) + compile-time linear `BudgetTicket` conservation (`0` drift across `10,000` fractional charges vs IEEE-754 `f64` drift `+7.079e-13` USD that falsely rejects a strict `\$3.6664` cap).
2. **Zero Double-Charge / Duplicate-Side-Effect Retries (`#1535`)** — **`0` unsafe retries** and **`0` circuit violations** across `1,000` faulted calls (`500` unsafe, `500` safe), vs **`400` unsafe retries** and **`100` circuit violations** for both naive always-retry and status-only retry middleware.
3. **Tool schema validation** — The current source passes **1,029 of 1,262** Draft 2020-12 core tests (81.54%). The other 233 return an unsupported schema error. The v0.3.0 release passed 1,015 cases.
4. **High-Density Sidecar / Edge Economics** — persistent `--session` compiled-schema cache (`register-schema`, `MAX_CACHED_SCHEMAS = 64`) on live `blood 0.0.25` reaches **`61,315.8 ops/s`** (`0.0108 ms` p50, **`2,224 KB` RSS**): **`1.99×`** inline Blood, **`1.59×` faster / `11.3×` less RAM** than `py_jsonschema_compiled`, and **`237.0×` faster / `53.3×` less RAM** than `ajv_fresh`.
5. **Auditable Compliance & Independent Replication** — zero-capability `core/` (`caps: []`, zero `unsafe`), minimal `cli/` (`caps: [.Stdio, .Env]`), `23/23` unit/CLI tests, `256`-seed VM & release property tests, `6/6` negative compiler proofs, and offline `recount_accepted.py` verification.

---

## Core Capabilities

1. **Compile-Time Linear `BudgetTicket` & Overflow-Safe Ledger (`core/src/linear.blood`, `core/src/budget.blood`)**
   - All currency is exact integer `micro_usd: u64` (`\$1 = 1_000_000` micro-USD) with zero floating-point money math and overflow-safe `std.u64.checked_add` / `checked_sub` / `mul_wide` / `div_rem_wide`.
   - `reserve_budget(...) -> BudgetTicket` returns a **linear** `BudgetTicket` (`priv` fields, read-only public getters) that must be consumed exactly once by `settle_ticket(mut ledger, move ticket, ...)` or `release_ticket(mut ledger, move ticket)` — dropping a reservation (`linear_not_consumed`) or double-settling (`use_after_move`) is a compile-time error.
   - Enforces hard conservation invariants (`reserved + spent + remaining == cap` and `reserved_steps + used_steps + remaining_steps == max_steps`) across normal settlements, overruns, and error rollbacks, proven across 256 seeds on both `--engine vm` and `--release`.

2. **Idempotent-Safe Retry & Circuit-Breaker Engine (`core/src/retry.blood`, mitigating `anomalyco/blood#1535`)**
   - Directly addresses [`anomalyco/blood#1535`](https://github.com/anomalyco/blood/issues/1535) (blindly retrying `PUT` after broken reused connections without knowing whether bytes reached the server).
   - Classifies `(http_method, idempotency_key_present, failure_kind, http_status, attempt, retry_after_ms, circuit_state)` into `RETRY_WITH_BACKOFF`, `DO_NOT_RETRY_UNSAFE`, `CIRCUIT_OPEN`, or `ABORT_PERMANENT`.
   - Blocks retries on non-idempotent methods (`POST`, `PUT`, `PATCH`, `DELETE`) for indeterminate failures (`broken_pipe`, `connection_reset`, `timeout_after_send`, `unexpected_eof`, `unknown_transport`, `408`/`500`/`502`/`504`) unless an explicit idempotency key is bound, while permitting pre-send safe transport failures (`connect_refused`, `dns_error`, `tls_handshake_failed`, `pool_closed_before_send`) and explicit backpressure (`429`, `503`), with deterministic bounded exponential backoff and `CLOSED -> OPEN -> HALF_OPEN` circuit transitions.

3. **Strict JSON Schema Draft 2020-12 Engine & Compiled-Schema Cache (`core/src/schema2020.blood`, `core/src/json_guard.blood`)**
   - Pure Blood validator compiled into `SchemaDoc` and evaluated directly over `std.json.Cursor` (avoiding `std.json.Doc` lowering pitfalls like `#2148`).
   - Exact `DecimalRepr` lexical big-decimal arithmetic (no `f64` truncation or IEEE-754 drift): handles `1.0`/`-0.0`/`1e20`/`1.5e1` as `"integer"`, separates `false`/`0`/`1`/`true`, distinguishes `9007199254740993 > 9007199254740992`, and evaluates decimal `multipleOf` (`0.0075 % 0.0001 == 0`, `0.03 % 0.01 == 0`) exactly.
   - **New in `v0.2.0`**: `propertyNames`, `dependentRequired`, `dependentSchemas`, `contains` + `minContains` (incl. `0`) + `maxContains`, `unevaluatedProperties`, `unevaluatedItems` with `EvalAnn` annotation tracking (zero overhead when `!doc.has_uneval`), and persistent `SchemaCache` (`register-schema` + `schema_id`, `MAX_CACHED_SCHEMAS = 64`).
   - Unsupported keywords (`pattern`, `patternProperties`, remote `$ref`, `$dynamicRef`) **fail closed** with `MeterError.SchemaError` (exit `2`) rather than silently validating.
   - Single-pass strict JSON framing rejects duplicate keys (including `\u0061` vs `a`), `NaN`/`Infinity`/`-Infinity`, unpaired/inverted UTF-16 surrogates, trailing tokens, and depth `> 128`.

---

## Compiler & Runtime Compatibility

- **Verified Blood toolchain**: `blood 0.0.25 (store vintage #e480e909)`
- **Host runtimes**: `macOS 15.8.2 (24H232)` (`arm64`, Apple M3 Max, 16 CPUs, 48.0 GiB RAM), `Python 3.13.1` (`python3 -I`), `Node.js v25.4.0`
- **External benchmark peers (installed outside repo, never committed)**: `json-schema-org/JSON-Schema-Test-Suite` (`5010d028b8ad1ae1cce4ee85e495730cd38f374a`), Node `ajv 8.21.0`, Python `jsonschema 4.26.0`.
- **`0.0.25`-compatible idioms enforced across `core/` and `cli/`**:
  - Explicit `namespace core` / `namespace cli` at top of every file and explicit `pub`/`priv` visibility on declarations and struct fields.
  - No user-defined types named `Self` or root primitives; no `#4872` triangular pair loops; release-compatible property tests using `std.tape.fresh(seed)`.
  - Zero `unsafe` and zero unaudited cryptography or TLS.

---

## Quickstart & Verification

```sh
export BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1

make check         # blood --json check (0 errors)
make lint          # blood lint (0 findings)
make test          # 23 unit & CLI capability tests
make test-vm       # 256-seed property tests on --engine vm (3 x 256 pass)
make test-release  # 256-seed property tests on --release (3 x 256 pass)
make build         # Release binary at cli/blood-meter (--opt 3)
make negative      # 6/6 negative compiler fixtures
make conformance   # 97 Draft 2020-12 conformance cases (Blood/Python/Node)
make mcp-test      # 11/11 black-box stdio MCP acceptance suites
make agensi        # 12/12 offline Agensi skill verifier checks
make recount       # Recompute v0.1.0 mixed-corpus 3-trial summary
python3 -B -I bench/recount_accepted.py  # Recompute v0.1.0 -> v0.2.0 official suite, peer & financial/retry tables
```

### Session `register-schema` & `schema_id` Cache (`v0.2.0`)

Inside `./cli/blood-meter --session`, register a schema once (up to `64` entries per session) and reference it by `schema_id` in `validate-schema` or `gate`:

```json
{"op":"register-schema","id":1,"schema_id":"dispatch-v1","schema":{"type":"object","required":["site","kw"],"properties":{"site":{"type":"string","minLength":1},"kw":{"type":"integer","minimum":0}},"unevaluatedProperties":false}}
{"op":"validate-schema","id":2,"schema_id":"dispatch-v1","instance":{"site":"sub-a","kw":250}}
{"op":"gate","id":3,"schema_id":"dispatch-v1","instance":{"site":"sub-a","kw":250},"budget":null,"retry":null}
```

### CLI Subcommands & Exit Codes (`./cli/blood-meter`)

| Subcommand | Exit `0` | Exit `1` | Exit `2` |
|---|---|---|---|
| `budget` | `allowed: true` | `allowed: false` (budget/step cap, unsettled tickets, duplicate/missing `ticket_key`) | Malformed JSON, unknown field, invalid model/op, `u64` overflow, `> 1 MiB` |
| `retry-check` | `RETRY_WITH_BACKOFF` | `DO_NOT_RETRY_UNSAFE` / `CIRCUIT_OPEN` / `ABORT_PERMANENT` | Malformed JSON, unknown field, invalid method/failure/status pairing |
| `validate-schema` | `valid: true` | `valid: false` | Malformed JSON, invalid/unsupported keyword (`pattern`, remote `$ref`), cache miss, cycle/depth error |
| `gate` | `passed: true` | `passed: false` (budget fail, preflight `CIRCUIT_OPEN`/unsafe retry, or schema fail) | Malformed JSON, all 3 sections null/missing, invalid sub-payload |
| `--session` | NDJSON `{"ok":bool,"exit_code":0\|1,"result":...}` (supports `register-schema`, echoes `"id"`); exits `0` on EOF | — | Malformed/oversize (`> 1 MiB`) line emits `{"ok":false,"exit_code":2,"error":...}` & resumes |

---

## Accepted External Benchmarks (`python3 -B -I bench/recount_accepted.py`)

### 1. Official `json-schema-org/JSON-Schema-Test-Suite` (Draft 2020-12 Core)

Suite SHA `5010d028b8ad1ae1cce4ee85e495730cd38f374a` (`1,262` core cases; `955` optional `format-*` excluded; `*-legacy.json` excluded via official `compatibility` filter):

| Runner | PASS | FAIL | UNSUP (Fail-Closed) | Crash | Overall % | Supported Acc % |
|---|---:|---:|---:|---:|---:|---:|
| `blood_meter_v010` | 948/1,262 | 163 | 151 | 0 | 75.12% | 85.33% |
| `blood_meter_v020` | 1,020/1,262 | 2 | 240 | 0 | 80.82% | 99.80% |
| `blood_meter_v030` | 1,015/1,262 | 0 | 247 | 0 | 80.43% | 100.00% |
| [Current source (unreleased)](bench/results/official_suite_unreleased.csv) | **1,029/1,262** | **0** | **233** | **0** | **81.54%** | **100.00%** |
| `ajv_2020` (`8.21.0`) | 1,142/1,262 | 39 | 81 | 0 | 90.49% | 96.70% |
| `python_jsonschema_2020` (`4.26.0`) | 1,206/1,262 | 4 | 52 | 0 | 95.56% | 99.67% |

- **`v0.1.0 -> v0.3.0` delta**: **+67 PASS** (+5.31 pp), **-163 FAIL (-100.0%)**, +96 fail-closed unsupported, **+14.67 pp supported accuracy**.
- **`v0.2.0 -> v0.3.0` delta**: `vocabulary.json` (`pass=5, fail=2, unsup=0` → `pass=0, fail=0, unsup=7`); non-Draft-2020-12 `$schema` metaschemas now fail closed (`SchemaError`, exit `2`) instead of silently validating with disabled vocabularies.
- **Notable file jumps (`v0.1.0 → v0.3.0`)**: `contains.json` `42/76 -> 76/76`, `dependentRequired.json` `19/30 -> 30/30`, `dependentSchemas.json` `11/22 -> 22/22`, `not.json` `39/40 -> 40/40`, `propertyNames.json` `17/23 -> 20/23` (`0` fail), `unevaluatedItems.json` `47/80 -> 78/80` (`0` fail), `unevaluatedProperties.json` `85/134 -> 103/134` (`0` fail), `ref.json` `30/52 -> 31/52` (`0` fail).

The 14 additional passing cases cover empty enumerations and percent-encoded local references. An empty [`enum`](https://json-schema.org/draft/2020-12/json-schema-validation#section-6.1.2) rejects every instance. The validator decodes [JSON Pointer URI fragments](https://www.rfc-editor.org/rfc/rfc6901#section-6) once, before interpreting pointer escapes. Malformed encodings and nonlocal references still return schema errors. The v0.3.0 ZIP remains unchanged.

To rerun the current source with a local checkout of the [pinned suite](https://github.com/json-schema-org/JSON-Schema-Test-Suite/tree/5010d028b8ad1ae1cce4ee85e495730cd38f374a), set `SUITE` to its root directory and run the following commands. The offline recount script above reads historical release results.

```sh
make build
python3 -IB bench/run_official_suite.py --suite-dir "$SUITE" \
    --label blood_meter_unreleased --out-json .blood/schema.json --out-csv .blood/schema.csv
```

### 2. 3-Trial Interleaved Peer Benchmark (`500` Nested Energy/Agent/GPU Schemas, Median of 3)

| Runner (`v0.3.0` on live `blood 0.0.25`) | Wall (ms) | Ops/s | p50 (ms) | p95 (ms) | RSS (KB) | Correct |
|---|---:|---:|---:|---:|---:|---:|
| **`blood_session_cached`** | **8.15** | **61,315.8** | **0.0108** | **0.0138** | **2,224** | **1,500/1,500** |
| `blood_session_inline` | 16.22 | 30,829.9 | 0.0220 | 0.0299 | 2,272 | 1,500/1,500 |
| `py_jsonschema_compiled` (`4.26.0`) | 12.93 | 38,683.6 | 0.0268 | 0.0345 | 25,120 | 1,500/1,500 |
| `py_jsonschema_fresh` (`4.26.0`) | 14.63 | 34,167.0 | 0.0298 | 0.0377 | 25,312 | 1,500/1,500 |
| `ajv_fresh` (`8.21.0`) | 1,932.41 | 258.7 | 3.7524 | 4.6420 | 118,645 | 1,500/1,500 |
| `ajv_compiled` (`8.21.0`, in-proc V8 JIT) | 0.98 | 512,733.2 | 0.0007 | 0.0037 | 30,026 | 1,500/1,500 |

- **`blood_session_cached` vs `blood_session_inline`**: **1.99×** throughput (`p50 0.0220 -> 0.0108 ms`).
- **`blood_session_cached` vs `py_jsonschema_compiled`**: **1.59×** throughput, **11.3×** less RSS.
- **`blood_session_cached` vs `ajv_fresh`**: **237.0×** throughput, **53.3×** less RSS.
- **Disclosed trade-off**: In-process V8 JIT `ajv_compiled` is **8.4× faster** than Blood over subprocess pipe IPC while consuming **13.5× more RAM** (`30,026 KB` vs `2,224 KB`).

### 3. Financial Float-Drift & `#1535` Retry-Safety Benchmarks

- **Float drift (`10,000` fractional charges, exact `3,666,400` micro-USD)**: IEEE-754 `f64` sums to `3.666400000001` (`+7.079e-13` USD drift), falsely rejects a strict `\$3.6664` cap (`f64_10k_cap_false_reject: true`), and hits `0.1 + 0.2 > 0.3` (`true`). `blood-meter` exact integer arithmetic has **`0` drift**.
- **Retry safety (`1,000` faulted calls: `500` unsafe, `500` safe)**:
  - `blood_meter`: **`0` unsafe retries**, **`0` circuit violations**, **`0` missed safe retries**.
  - `naive_always_retry`: `400` unsafe retries, `100` circuit violations, `0` missed safe retries.
  - `naive_status_only_retry`: `400` unsafe retries, `100` circuit violations, `0` missed safe retries.

*(Legacy `v0.1.0` mixed-corpus benchmarks remain reproducible via `make recount` — `5,226.0 ops/s` session / `483.3 ops/s` oneshot / `2,400 KB` RSS across `500` mixed budget/retry/schema/gate ops, `81/81` canonical conformance.)*

---

## What This Does Not Prove (Honest Limitations)

- **Pre-alpha Blood `0.0.25`**: Compiled and verified live on `blood 0.0.25 (store vintage #e480e909)`. (Upstream `v0.0.26` is newer and not yet adopted.)
- **In-Process V8 JIT Advantage**: `ajv_compiled` (running inside V8 with JIT codegen) beats `blood_session_cached` (running across subprocess stdin/stdout pipes) by **8.4×** on raw throughput (`512,733.2` vs `61,315.8 ops/s`), at the cost of **13.5×** higher RSS (`30,026` vs `2,224 KB`) and lower supported accuracy (`96.70%` vs `100.00%` on the official core suite).
- **Fail-Closed Draft 2020-12 Scope**: `pattern`, `patternProperties`, `$dynamicRef`/`$dynamicAnchor`, remote/URI `$ref`, and custom non-Draft-2020-12 `$schema` metaschemas **fail closed** with `MeterError.SchemaError` (exit `2`) — accounting for the `247` `UNSUPPORTED_FAIL_CLOSED` cases (`0` silent misvalidations / `0` fails on the official core suite). `format` assertions (`955` optional tests) and `contentEncoding`/`contentMediaType` are excluded/unasserted.
- **Stateless & Bounded Scope**: Inputs and `--session` lines are bounded at `1 MiB` (`1,048,576` bytes); `SchemaCache` holds at most `64` schemas per session; the retry engine is pure/stateless (no wall-clock jitter or cross-process circuit persistence).
- **ROI Disclaimer**: Any cost illustrations in [PILOT.md](PILOT.md) are *"Assumptions for discussion only — neither a quote nor measured savings."*
