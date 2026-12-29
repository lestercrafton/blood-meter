# `blood-meter` Iterative Optimization Notes (Milestone 3)

Measured on `macOS 15.8.2 (24H232)` (`arm64`, Apple M3 Max, 16 logical CPUs, 48.0 GiB RAM), `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)`, `--release --opt 3`, `BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1`.

Workloads (`python3 -I bench/run_bench.py --quick-blood` across `bench/fixtures/corpus_500.jsonl`, `335,899` request bytes per 500 ops):
- **Interactive `blood_session` (500 ops)**: 5 warmup items followed by 500 per-line stdin/stdout IPC round-trips against `./cli/blood-meter --session`.
- **Interactive `blood_oneshot` (500 ops)**: 5 warmup items followed by 500 fresh `./cli/blood-meter` subprocess invocations.
- **Batched 5,000-op CPU isolation**: 10× `corpus_500.jsonl` (`5,000` operations, `3,358,990` input bytes) streamed in one batch into `./cli/blood-meter --session` (median of 3 measured runs after warmup), isolating pure Blood parse + meter/retry/schema evaluation + JSON encoding throughput from Python per-line IPC overhead.

---

## Summary Table (Baseline -> Opt 1 -> Opt 2)

| Workload | Stage | Wall (ms) | Throughput (ops/s) | Throughput (MB/s) | Mean (ms) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Interactive `blood_session` (500 ops) | Baseline (Unoptimized) | 103.45 | 4,833.3 | 3.25 | 0.2069 | 0.1698 | 0.4478 | 0.4738 |
| Interactive `blood_session` (500 ops) | After Opt 1 | 105.30 | 4,748.3 | 3.19 | 0.2106 | 0.1789 | 0.4381 | 0.5052 |
| Interactive `blood_session` (500 ops) | **After Opt 2 (Final)** | **102.95** | **4,856.9** | **3.26** | **0.2059** | **0.1743** | **0.4278** | **0.4488** |
| Interactive `blood_oneshot` (500 ops) | Baseline (Unoptimized) | 1,135.18 | 440.5 | 0.30 | 2.2704 | 2.1607 | 3.1105 | 3.3611 |
| Interactive `blood_oneshot` (500 ops) | After Opt 1 | 1,012.38 | 493.9 | 0.33 | 2.0248 | 1.9460 | 2.5556 | 2.8688 |
| Interactive `blood_oneshot` (500 ops) | **After Opt 2 (Final)** | **1,071.43** | **466.7** | **0.31** | **2.1429** | **2.0685** | **2.6963** | **3.2650** |
| Batched 5,000-op CPU isolation | Baseline (Unoptimized) | 68.23 | 73,277.7 | 49.23 | — | — | — | — |
| Batched 5,000-op CPU isolation | After Opt 1 | 53.00 | 94,340.9 | 63.38 | — | — | — | — |
| Batched 5,000-op CPU isolation | **After Opt 2 (Final)** | **51.52** | **97,057.8** | **65.20** | — | — | — | — |

Net gains (Baseline -> Final Opt 2):
- **Batched 5,000-op CPU isolation**: `68.23 ms -> 51.52 ms` (**-24.5% wall**, **+32.4% throughput**: `73,277.7 -> 97,057.8 ops/s`, `49.23 -> 65.20 MB/s`).
- **Interactive `blood_session`**: `p95: 0.4478 -> 0.4278 ms`, `p99: 0.4738 -> 0.4488 ms` (note interactive single-line `--session` latency is dominated by Python pipe write/flush/readline IPC syscalls, which explains why CPU-bound speedups surface most clearly in batched CPU isolation).
- **Interactive `blood_oneshot`**: `1,135.18 ms -> 1,071.43 ms` (`440.5 -> 466.7 ops/s`, **+5.9% throughput**).

---

## Optimization 1: Zero-Alloc `validate_json_frame_fast` & Inline 4-Key Duplicate Guard

**Bottlenecks diagnosed**:
1. `core/src/engine.blood` (`dispatch_session_inner`, `eval_gate_bytes`) and `core/src/json_guard.blood` (`decode_budget_sim_request`, `decode_retry_check_input`) ran `validate_json_strict(raw)` over the entire request before typed decoding. That recursive pass allocated a `Set<str>` hash table and decoded `f.key_str()` for **every JSON object** in the request—even though `decode_budget_sim_cursor_ex`, `decode_retry_check_cursor_ex`, `eval_gate_cursor_ex`, and `parse_session_meta` already reject duplicate keys via `u64` bitmasks and reject unknown fields in one `std.json.Cursor` pass.
2. For untyped JSON objects inside `schema` and `instance`, `validate_cursor_node` allocated a `Set<str>` even for small 1–4 key objects (e.g., `{"type":"integer"}`, `{"$ref":"#/$defs/quota"}`, `{"const":"canary"}`).

**Changes implemented** (preserving `core/` `caps: []`, zero `unsafe`, and 100% strict JSON parity):
- Added `validate_json_frame_fast(raw)` in `core/src/json_guard.blood`: checks `1..=MAX_INPUT_BYTES`, runs the SIMD-guarded `validate_all_json_surrogates(raw)` check, and validates RFC 8259 syntax, `<= 128` depth, `NaN`/`Infinity` rejection, and trailing tokens via zero-alloc `Cursor.skip_value()` + `Cursor.at_end()`.
- Switched typed entrypoints (`dispatch_session_inner`, `eval_gate_bytes`, `decode_budget_sim_request`, `decode_retry_check_input`, `validate_schema_request_bytes`) to `validate_json_frame_fast(raw)`, and invoked `validate_cursor_strict(f.value, 1u64)` specifically on the untyped `"schema"` and `"instance"` subtrees in `core/src/schema2020.blood`.
- Added an inline 4-slot fast path (`k0..k3`) in `validate_cursor_node` so objects with `<= 4` keys perform exact duplicate-key detection without inserting into `Set<str>`.

**Measured impact**: Batched 5,000-op CPU isolation dropped from `68.23 ms` (`73,277.7 ops/s`) to `53.00 ms` (`94,340.9 ops/s`, **+28.7%**).

---

## Optimization 2: `schema2020.blood` Hot-Path Allocation Elimination & Session Skip Removal

**Bottlenecks diagnosed**:
1. `core/src/schema2020.blood` (`eval_schema_node_inner`) allocated a `Set<str>` (`seen_keys`) and cloned every object key string (`f.key_str()` + `key.clone()`) on every validated JSON object to evaluate `required`, even when `required.len() <= 64` or `required` was empty.
2. `eval_schema_node_inner` always materialized `f.key_str()` before matching `node.prop_keys`, rather than matching `f.key_eq(...)` zero-allocation first.
3. `escape_json_pointer(s)` unconditionally called `std.bytes.of_str(s)` (`Vec<u8>`) and allocated a `std.bytes.Bytes` buffer even when keys contained neither `~` nor `/`.
4. `eval_schema_node` unconditionally pushed/popped `ActiveFrame` (cloning `inst_path`) on every node even when the compiled `SchemaDoc` contained zero `$ref` keywords, and `push_schema_err` omitted the Draft 2020-12 `/${keyword}` suffix on `schema_path`.
5. `parse_session_meta` (`core/src/engine.blood`) and the `allow_session_meta` branches (`json_guard.blood`, `schema2020.blood`, `engine.blood`) called `f.value.raw()?` to skip non-matching top-level fields, causing `std.json.Cursor` to re-scan the entire `schema`/`instance`/`budget` subtree a second time.

**Changes implemented**:
- Added a `u64` `req_mask` fast path for `node.required.len() <= 64` plus zero-alloc `f.key_eq(node.prop_keys[pi])` property matching in `core/src/schema2020.blood`, avoiding `Set<str>` and `f.key_str()` allocations on all matching object fields.
- Added an allocation-free byte scan fast path in `escape_json_pointer` when no `~` (`126u8`) or `/` (`47u8`) is present.
- Added `has_refs: bool` to `SchemaDoc` so cycle-stack `ActiveFrame` pushes/pops are skipped on `$ref`-free schemas, and aligned `push_schema_err` `schema_path` with Draft 2020-12 `${schema_path}/${keyword}` (matching `baseline.py`, `baseline.mjs`, and `agensi/meter_verify.py`).
- Removed redundant `f.value.raw()?` calls in `parse_session_meta` and `allow_session_meta` skip arms (`Cursor.next_field()` already advances past each value).

**Measured impact**: Batched 5,000-op CPU isolation dropped further from `53.00 ms` (`94,340.9 ops/s`) to **`51.52 ms` (`97,057.8 ops/s`, `65.20 MB/s`)** — a **+32.4% cumulative throughput gain** over the unoptimized baseline — while all 18 unit/CLI tests, 256-seed VM & release property tests, 81/81 Draft 2020-12 conformance cases, 6/6 negative fixtures, 11/11 MCP suites, and 12/12 Agensi checks continued to pass cleanly.

---

## Optimization 3 (`v0.2.0`): Compiled-Schema Cache (`register-schema` / `schema_id`)

**Bottleneck diagnosed**:
In repeated tool-schema gating (e.g., energy-dispatch, GPU reservation, and agent-tool MCP endpoints), re-parsing and re-compiling the identical Draft 2020-12 schema JSON on every `validate-schema` or `gate` request dominated CPU time (`28,238.4 ops/s`, `p50 0.0237 ms` inline).

**Changes implemented** (`core/src/schema2020.blood`, `core/src/engine.blood`, `cli/src/cli.blood`):
- Extracted `pub struct SchemaDoc` and `pub struct SchemaCache` (`MAX_CACHED_SCHEMAS = 64u64`) inside zero-capability `core/`.
- Added `compile_schema_from_cursor` and `validate_schema_request_cursor_cached`, plus `handle_register_schema`, `dispatch_session_line_cached`, and `eval_gate_cursor_cached`.
- Wired persistent `SchemaCache` into `cli/src/cli.blood`'s `--session` loop so callers send `{"op":"register-schema","schema_id":"...","schema":{...}}` once and reference `"schema_id"` on subsequent `validate-schema` and `gate` calls.
- Kept `EvalAnn` annotation tracking (`unevaluatedProperties`, `unevaluatedItems`) gated behind `doc.has_uneval` so schemas without `unevaluated*` pay zero annotation-tracking overhead.

**Measured impact (`python3 -B -I bench/recount_accepted.py`, 3 interleaved trials × 500 nested schemas, median of 3)**:
- `blood_session_inline`: `17.71 ms` wall, `28,238.4 ops/s`, `p50 0.0237 ms`, `p95 0.0330 ms`, `2,416 KB` RSS.
- **`blood_session_cached`**: **`8.84 ms` wall**, **`56,576.8 ops/s`**, **`p50 0.0120 ms`**, **`p95 0.0171 ms`**, **`2,432 KB` RSS**.
- **Net gain**: **2.00× throughput** (`p50 0.0237 -> 0.0120 ms`, `p95 0.0330 -> 0.0171 ms`) for **`+16 KB` RSS**.
- Beats `py_jsonschema_compiled` (`38,391.5 ops/s`, `25,024 KB` RSS) by **1.47×** with **10.3× less RAM**, and `ajv_fresh` (`238.8 ops/s`, `124,853 KB` RSS) by **236.9×** with **51.3× less RAM**. In-process V8 JIT `ajv_compiled` (`550,029.6 ops/s`, `30,810 KB` RSS) remains **9.7× faster** than subprocess IPC at **12.7× more RAM**.

---

## Live `blood 0.0.25` Verification (`v0.3.0`)

Re-ran the 3-trial interleaved peer benchmark (`500` nested energy/agent/GPU schemas, median of 3) after migrating to live `blood 0.0.25 (store vintage #e480e909)` and adding the fail-closed `$$schema` metaschema guard:
- `blood_session_inline`: `16.22 ms` wall, `30,829.9 ops/s`, `p50 0.0220 ms`, `p95 0.0299 ms`, `2,272 KB` RSS.
- **`blood_session_cached`**: **`8.15 ms` wall**, **`61,315.8 ops/s`**, **`p50 0.0108 ms`**, **`p95 0.0138 ms`**, **`2,224 KB` (`2.17 MB`) RSS** (**1.99×** inline Blood, **1.59× faster / 11.3× less RAM** than `py_jsonschema_compiled` [`38,683.6 ops/s`, `25,120 KB`], **237.0× faster / 53.3× less RAM** than `ajv_fresh` [`258.7 ops/s`, `118,645 KB`]; in-proc V8 JIT `ajv_compiled` [`512,733.2 ops/s`, `30,026 KB`] is **8.4× faster** at **13.5× more RAM**).

---

## Full Draft 2020-12 Core (`v0.4.0` on Live `blood 0.0.25`)

After adding pure-Blood Thompson NFA regex (`core/src/regex_nfa.blood`), RFC 3986 URI resolution (`core/src/uri.blood`), `$id`/`$anchor`/`$dynamicAnchor`/`$dynamicRef`, `$vocabulary`, and inline `external_schemas` (`1,262/1,262` official Draft 2020-12 core PASS, `0` FAIL, `0` UNSUP):
- `blood_session_inline`: `17.56 ms` wall, `28,466.9 ops/s`, `p50 0.0252 ms`, `p95 0.0316 ms`, `2,320 KB` RSS.
- **`blood_session_cached`**: **`7.89 ms` wall**, **`63,356.3 ops/s`**, **`p50 0.0106 ms`**, **`p95 0.0142 ms`**, **`2,400 KB` (`2.34 MB`) RSS** (**2.23×** inline Blood, **1.54× faster / 9.7× less RAM** than `py_jsonschema_compiled` [`41,057.1 ops/s`, `23,232 KB`], **233.5× faster / 48.1× less RAM** than `ajv_fresh` [`271.4 ops/s`, `115,557 KB`]; in-proc V8 JIT `ajv_compiled` [`746,454.7 ops/s`, `29,514 KB`] is **11.8× faster** at **12.3× more RAM**).
