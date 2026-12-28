# `blood-meter` (`v0.1.0`)

[![License: MIT OR Apache-2.0](https://img.shields.io/badge/license-MIT%20OR%20Apache--2.0-blue.svg)](LICENSE-MIT)
[![Version: v0.1.0](https://img.shields.io/badge/version-v0.1.0-informational.svg)](workspace.blood)
[![Blood Toolchain: 0.0.21](https://img.shields.io/badge/blood-0.0.21%20tested%20%7C%200.0.25%20idioms-orange.svg)](workspace.blood)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-lestercrafton-blood-meter-c08a2b24/badge.svg)](https://www.tensorblock.co/mcp/servers/github-lestercrafton-blood-meter-c08a2b24)


Overflow-safe token & micro-USD budget ledger (with compile-time linear `BudgetTicket` reserve/settle/release), `#1535` idempotency-safe retry & circuit-breaker engine, and strict JSON Schema Draft 2020-12 conformance validator written in Anomaly's [Blood](https://github.com/anomalyco/blood) programming language, dual-licensed under **MIT OR Apache-2.0**.

> **Status**: Pre-alpha (`v0.1.0`). Tested on `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)` on `macOS 15.8.2 (24H232)` (`arm64`, Apple M3 Max) using `0.0.25`-compatible idioms. All conformance (`81/81`), negative compiler proofs (`6/6`), MCP black-box suites (`11/11`), optimization measurements (`+32.4%` batched CPU throughput), and 3-trial interleaved benchmarks (`1,500/1,500` exit & semantic parity across all 6 runners) are verified offline via `python3 -I bench/recount.py`.

---

## Core Capabilities

1. **Compile-Time Linear `BudgetTicket` & Overflow-Safe Ledger (`core/src/linear.blood`, `core/src/budget.blood`)**
   - All currency is exact integer `micro_usd: u64` (`$1 = 1_000_000` micro-USD) with zero floating-point money math and overflow-safe `std.u64.checked_add` / `checked_sub` / `mul_wide` / `div_rem_wide`.
   - `reserve_budget(...) -> BudgetTicket` returns a **linear** `BudgetTicket` (`priv` fields, read-only public getters) that must be consumed exactly once by `settle_ticket(mut ledger, move ticket, ...)` or `release_ticket(mut ledger, move ticket)` — dropping a reservation (`linear_not_consumed`) or double-settling (`use_after_move`) is a compile-time error.
   - Enforces hard conservation invariants (`reserved + spent + remaining == cap` and `reserved_steps + used_steps + remaining_steps == max_steps`) across normal settlements, overruns, and error rollbacks, proven across 256 seeds on both `--engine vm` and `--release`.

2. **Idempotent-Safe Retry & Circuit-Breaker Engine (`core/src/retry.blood`, mitigating `anomalyco/blood#1535`)**
   - Directly addresses [`anomalyco/blood#1535`](https://github.com/anomalyco/blood/issues/1535) (blindly retrying `PUT` after broken reused connections without knowing whether bytes reached the server).
   - Classifies `(http_method, idempotency_key_present, failure_kind, http_status, attempt, retry_after_ms, circuit_state)` into `RETRY_WITH_BACKOFF`, `DO_NOT_RETRY_UNSAFE`, `CIRCUIT_OPEN`, or `ABORT_PERMANENT`.
   - Blocks retries on non-idempotent methods (`POST`, `PUT`, `PATCH`, `DELETE`) for indeterminate failures (`broken_pipe`, `connection_reset`, `timeout_after_send`, `unexpected_eof`, `unknown_transport`, `408`/`500`/`502`/`504`) unless an explicit idempotency key is bound, while permitting pre-send safe transport failures (`connect_refused`, `dns_error`, `tls_handshake_failed`, `pool_closed_before_send`) and explicit backpressure (`429`, `503`), with deterministic bounded exponential backoff and `CLOSED -> OPEN -> HALF_OPEN` circuit transitions.

3. **Strict JSON Schema Draft 2020-12 Engine (`core/src/schema2020.blood`, `core/src/json_guard.blood`)**
   - Pure Blood validator compiled once into flat `SchemaNode`s and evaluated directly over `std.json.Cursor` (avoiding `std.json.Doc` lowering pitfalls like `#2148`).
   - Exact `DecimalRepr` lexical big-decimal arithmetic (no `f64` truncation or IEEE-754 drift): handles `1.0`/`-0.0`/`1e20`/`1.5e1` as `"integer"`, separates `false`/`0`/`1`/`true`, distinguishes `9007199254740993 > 9007199254740992`, and evaluates decimal `multipleOf` (`0.0075 % 0.0001 == 0`, `0.03 % 0.01 == 0`) exactly.
   - Supports `type` (single & union array), `enum`, `const` (canonical JSON equality), `required`, `properties`, `additionalProperties` (bool & subschema), `minProperties`/`maxProperties`, `prefixItems`, `items`, `minItems`/`maxItems`, `uniqueItems`, `minimum`/`maximum`/`exclusiveMinimum`/`exclusiveMaximum`/`multipleOf`, `minLength`/`maxLength` (UTF-8 Unicode scalar count via `std.text.char_count`), `allOf`/`anyOf`/`oneOf`/`not`/`if`/`then`/`else` (with candidate-branch error isolation), and local `$defs`/`$ref` (with non-invertible cycle/depth guard `<= 64` and fail-closed rejection of remote `$ref` and `$dynamicRef`).
   - Single-pass strict JSON framing rejects duplicate keys (including `\u0061` vs `a`), `NaN`/`Infinity`/`-Infinity`, unpaired/inverted UTF-16 surrogates, trailing tokens, and depth `> 128`.

---

## Compiler & Runtime Compatibility

- **Verified Blood toolchain**: `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)`
- **Host runtimes**: `macOS 15.8.2 (24H232)` (`arm64`, Apple M3 Max, 16 CPUs, 48.0 GiB RAM), `Python 3.13.1` (`python3 -I`), `Node.js v25.4.0`
- **`0.0.25`-compatible idioms enforced across `core/` and `cli/`**:
  - Explicit `namespace core` / `namespace cli` at top of every file and explicit `pub`/`priv` visibility on declarations and struct fields (public getters for `BudgetTicket` and `BudgetLedger`).
  - No user-defined types named `Self` or root primitives; no `#4872` triangular pair loops (`for i in 0..n { for j in (i+1)..n { ... } }`).
  - Release-compatible property tests using `test "name" (seed: u64)` with `let t = std.tape.fresh(seed)` inside the body (passing on both `--engine vm` and `--release`).
  - Single-pass `std.json.Cursor` parsing with checked integer math (`checked_add`, `checked_sub`, `checked_mul`, `mul_wide`, `div_rem_wide`), zero `unsafe`, and zero unaudited cryptography or TLS.

---

## Architecture & Least-Privilege Containment

```text
blood-meter/
├── workspace.blood                  # Toolchain "0.0.21", members ["core", "cli"]
├── Makefile                         # Offline pinned build, lint, test, negative, conformance, MCP & bench targets
├── core/                            # caps: [] (zero unsafe, zero I/O, zero crypto/TLS)
│   ├── package.blood
│   └── src/
│       ├── types.blood              # Constants, MeterError, Budget/Retry/Schema/Gate DTOs
│       ├── json_guard.blood         # SIMD surrogate check, DecimalRepr, JCS canonicalizer, typed Cursor decoders
│       ├── linear.blood             # Linear BudgetTicket + BudgetLedger conservation invariants
│       ├── budget.blood             # Pricing tables, ceil_div_1m, charge_direct, simulate_budget_ops
│       ├── retry.blood              # #1535 idempotent-safe retry & circuit-breaker engine
│       ├── schema2020.blood         # Compiled Draft 2020-12 JSON Schema validator over Cursor
│       ├── engine.blood             # budget / retry-check / validate-schema / gate / --session dispatchers
│       └── core_tests.blood         # Unit tests + 256-seed property tests
├── cli/                             # caps: [.Stdio, .Env]
│   ├── package.blood
│   └── src/
│       ├── cli.blood                # Bounded 1 MiB one-shot CLI & SIMD newline --session loop
│       └── cli_tests.blood          # CLI tests via Stdio.Capture & Env.Test
├── mcp_stdio.py                     # python3 -I stdlib-only stdio MCP bridge (4 bounded inline tools)
├── server.json                      # Official MCP Registry manifest (<100 char description)
├── negative/                        # 6 compile-time rejection fixtures (bench/verify_negative.py)
├── antigravity/blood-meter/         # Antigravity plugin.json & mcp_config.json
├── agensi/                          # Offline python3 -I skill bundle (SKILL.md + meter_verify.py + zip)
├── bench/                           # 81-case Draft 2020-12 suite, 500-op corpus, baselines, run_bench & recount
└── LISTINGS.md                      # Ecosystem listing drafts + consolidated #2962 summary across Gaps #1-#5
```

- **`core/` (`caps: []`, zero `unsafe`)**: Pure in-memory engine; cannot access filesystem, network, stdio, environment, clock, random, database, or FFI.
- **`cli/` (`caps: [.Stdio, .Env]`)**: Bounded 1 MiB stdin / line framing (`MAX_INPUT_BYTES = 1_048_576`); strictly withholds `.Fs`, `.Net`, `.Process`, `.Clock`, `.Random`, `.Db`, `.Tty`, `.Scheduler`, and `.Ffi`.
- **`mcp_stdio.py` (`python3 -I`, stdlib only)**: Persistent `./cli/blood-meter --session` backend, `1 MiB` line cap, `60 calls / 10.0s` rate limit, strict duplicate-key/`NaN`/`Infinity`/lone-surrogate rejection, sanitized errors (zero paths/tracebacks/env vars), and **4 bounded inline-only tools** (`additionalProperties: false`, zero filesystem paths): `meter_budget_sim`, `meter_retry_check`, `meter_validate_schema`, `meter_gate`.

---

## Quickstart & Verification

```sh
export BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1

make check         # blood --json check (0 errors)
make lint          # blood lint (0 findings)
make test          # 18 unit & CLI capability tests (18/18 pass)
make test-vm       # 256-seed property tests on --engine vm (3 x 256 pass)
make test-release  # 256-seed property tests on --release (3 x 256 pass)
make build         # Release binary at cli/blood-meter (--opt 3)
make negative      # 6/6 negative compiler fixtures (linear_not_consumed, use_after_move, service_wiring x2, cannot_mutate_immutable_borrow, unhandled_failure)
make conformance   # 81/81 Draft 2020-12 conformance across Blood, Python, and Node
make mcp-test      # 11/11 black-box stdio MCP acceptance suites
make agensi        # 12/12 offline Agensi skill verifier checks (demo + example | verify)
make bench         # 3 fresh interleaved trials on 500-op mixed corpus
make recount       # Recompute benchmark summary & SHA-256 parity tables
```

### CLI Subcommands & Exit Codes (`./cli/blood-meter`)

| Subcommand | Exit `0` | Exit `1` | Exit `2` |
|---|---|---|---|
| `budget` | `allowed: true` | `allowed: false` (budget/step cap, unsettled tickets, duplicate/missing `ticket_key`) | Malformed JSON, unknown field, invalid model/op, `u64` overflow, `> 1 MiB` |
| `retry-check` | `RETRY_WITH_BACKOFF` | `DO_NOT_RETRY_UNSAFE` / `CIRCUIT_OPEN` / `ABORT_PERMANENT` | Malformed JSON, unknown field, invalid method/failure/status pairing |
| `validate-schema` | `valid: true` | `valid: false` | Malformed JSON, invalid schema keyword, remote/unresolved `$ref`, cycle/depth error |
| `gate` | `passed: true` | `passed: false` (budget fail, preflight `CIRCUIT_OPEN`/unsafe retry, or schema fail) | Malformed JSON, all 3 sections null/missing, invalid sub-payload |
| `--session` | NDJSON `{"ok":bool,"exit_code":0\|1,"result":...}` (echoes `"id"` if given); exits `0` on EOF | — | Malformed/oversize (`> 1 MiB`) line emits `{"ok":false,"exit_code":2,"error":...}` & resumes |

---

## Draft 2020-12 Conformance Summary (`bench/schema_conformance.py`)

| Suite | Cases | `blood-meter` | `baseline.py` (stdlib) | `baseline.mjs` (stdlib) |
|---|---:|---:|---:|---:|
| Draft 2020-12 Canonical Conformance | 81 | **81/81 (100.00%)** | 81/81 (100.00%) | 81/81 (100.00%) |

Covers boolean schemas, `type` (`1.0`/`-0.0`/`1e20`/`1.5e1` integer vs `1.5`/`false`/`0`), `enum`/`const` canonical equality, `required`/`properties`/`additionalProperties`/`minProperties`/`maxProperties`, `prefixItems`+`items`/`uniqueItems`, exact `DecimalRepr` numeric bounds & `multipleOf` (`0.0075 % 0.0001 == 0`, `0.03 % 0.01 == 0`, `2^53+1`), UTF-8 scalar `minLength`/`maxLength`, `allOf`/`anyOf`/`oneOf`/`not`/`if`/`then`/`else` with error isolation, `$defs`/`$ref` pointer escaping, fail-closed remote `$ref`/`$dynamicRef`, and non-invertible cycle guard.

---

## 3-Trial Interleaved Benchmark & Optimization Summary

Verified via `python3 -I bench/recount.py` across 3 fresh interleaved trials on the 500-op mixed corpus (`bench/fixtures/corpus_500.jsonl`: 150 `budget`, 125 `retry`, 125 `schema`, 100 `gate` including synthetic energy-dispatch scenarios):

| Runner | Mean Wall (ms) | Med Wall (ms) | Mean Ops/s | Med Ops/s | p50 (ms) | p95 (ms) | p99 (ms) | RSS (KB) | Exit & Semantic Parity |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `blood_session` | **95.68** | **95.84** | **5,226.0** | **5,217.1** | **0.1591** | **0.4127** | **0.4461** | **2,400** | **1,500/1,500** (`raw_sha256` 1,500/1,500) |
| `node_session` | 115.61 | 114.48 | 4,324.9 | 4,367.6 | 0.1835 | 0.4676 | 0.5378 | 61,360 | 1,500/1,500 |
| `python_session` | 171.12 | 171.29 | 2,922.0 | 2,918.9 | 0.2834 | 0.6983 | 0.7554 | 22,064 | 1,500/1,500 |
| `blood_oneshot` | **1,034.63** | **1,046.09** | **483.3** | **478.0** | **1.9702** | **2.6745** | **3.0555** | — | **1,500/1,500** (`raw_sha256` 1,500/1,500) |
| `python_oneshot` | 17,133.51 | 17,041.93 | 29.2 | 29.3 | 33.5624 | 38.3447 | 39.6263 | — | 1,500/1,500 |
| `node_oneshot` | 28,685.56 | 28,560.30 | 17.4 | 17.5 | 56.7035 | 62.7531 | 68.6769 | — | 1,500/1,500 |

- **Memory footprint**: `blood_session` uses **`2,400 KB` (`2.34 MB`) RSS** — **9.2× less RAM** than Python (`22,064 KB`) and **25.6× less RAM** than Node.js (`61,360 KB`).
- **One-shot cold CLI**: `blood_oneshot` (`483.3 ops/s`, `1.97 ms` p50) is **16.6× faster** than Python (`29.2 ops/s`) and **27.8× faster** than Node.js (`17.4 ops/s`).
- **Optimization Pass (`bench/optimization_notes.md`)**: Batched 5,000-op CPU isolation (`10× corpus_500.jsonl`) improved from `68.23 ms` (`73,277.7 ops/s`, `49.23 MB/s`) to **`51.52 ms` (`97,057.8 ops/s`, `65.20 MB/s`, +32.4% throughput)** via (1) `validate_json_frame_fast` + inline 4-key duplicate check avoiding redundant `Set<str>` full-tree passes, and (2) `schema2020.blood` `u64` `req_mask` + zero-alloc `f.key_eq` property matching + `has_refs` cycle-guard skip + `escape_json_pointer` fast path + session skip-scan removal.

---

## What This Does Not Prove (Honest Limitations)

- **Pre-alpha Blood `0.0.21`**: Built and verified exclusively against `blood 0.0.21 (#6a1e4800)`. Although `0.0.25`-compatible idioms are used throughout, compilation on a live `0.0.25` toolchain was not executed in this offline environment.
- **Draft 2020-12 Subset Boundaries**: Out-of-scope keywords include `$dynamicRef`/`$dynamicAnchor` and remote/URI `$ref` (which **fail closed** with `MeterError.SchemaError`, exit `2`), `$id` base-URI switching, `unevaluatedProperties`/`unevaluatedItems`, `pattern`/`patternProperties`, `format` assertions, `dependentRequired`/`dependentSchemas`, `contains`/`minContains`/`maxContains`, and `contentEncoding`/`contentMediaType`. Non-applicator annotations (`title`, `description`, `default`, `examples`, `$schema`, `$comment`, `readOnly`, `writeOnly`, `$id`, `deprecated`) are accepted and ignored.
- **Absent Third-Party Baseline Packages**: `jsonschema` (Python) and `ajv` (Node.js) were checked locally and are absent (`ModuleNotFoundError` / `MODULE_NOT_FOUND`); all baseline comparisons are against clean stdlib implementations (`bench/baseline.py`, `bench/baseline.mjs`).
- **Stateless & Bounded Scope**: Inputs and `--session` lines are bounded at `1 MiB` (`1,048,576` bytes); the retry engine is pure/stateless (no wall-clock jitter or cross-process circuit persistence), and the 500-op benchmark corpus is synthetic.
