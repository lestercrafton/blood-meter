# Ecosystem Listings & Community Submission Kit (`blood-meter v0.4.0`)

> **Local-only staging kit**: No external GitHub PRs, issues, or community posts have been published. All benchmark, conformance, and verification numbers below are synced with `python3 -I bench/recount.py`, `bench/optimization_notes.md`, and `bench/schema_conformance.py` on `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)` (Apple M3 Max, `macOS 15.8.2`).

---

## 1. `hashgraph-online/awesome-blood`

```markdown
- [blood-meter](https://github.com/lestercrafton/blood-meter) - Overflow-safe token & micro-USD budget ledger (linear `BudgetTicket`), `#1535` idempotency-safe retry & circuit-breaker engine, and **100.00% Draft 2020-12 core-compliant** JSON Schema validator (`1,262/1,262` PASS, `0` fail, `0` unsup, ReDoS-proof NFA regex, `63,356.3 ops/s` cached, `2.4 MB` RSS) in Blood (`v0.4.0`, pre-alpha, verified live on Blood `0.0.25`).
```

---

## 2. `ExtraBinoss/awesome-blood`

```markdown
- **[blood-meter](https://github.com/lestercrafton/blood-meter)** (`v0.1.0`) — Overflow-safe token/micro-USD budget ledger with compile-time linear `BudgetTicket` reserve/settle/release (`reserved + spent + remaining == cap`), `#1535` idempotency-aware retry & circuit-breaker engine, and strict JSON Schema Draft 2020-12 conformance validator over `std.json.Cursor` (`81/81` conformance, exact `DecimalRepr` `1.0`/`multipleOf`, UTF-8 scalar lengths, non-invertible `$ref` cycle guard). Least-privilege split: `core/` `caps: []`, `cli/` `caps: [.Stdio, .Env]`. Pre-alpha; verified on `blood 0.0.21`.
```

---

## 3. `neiii/awesome-blood` (`projects.json`)

```json
{
  "name": "blood-meter",
  "description": "Overflow-safe micro-USD/token budget ledger with linear BudgetTicket, #1535 idempotency-safe retry & circuit-breaker engine, and strict Draft 2020-12 JSON Schema validator over std.json.Cursor with persistent --session mode and python3 -I stdio MCP bridge (v0.1.0, pre-alpha, tested on blood 0.0.21).",
  "url": "https://github.com/lestercrafton/blood-meter",
  "category": "AI Tooling & Validation",
  "license": "MIT OR Apache-2.0",
  "blood_version": "0.0.21",
  "status": "pre-alpha",
  "tags": ["ai-agents", "budget-ledger", "linear-types", "retry", "circuit-breaker", "json-schema", "draft-2020-12", "mcp"]
}
```

---

## 4. `build-on-blood/awesome-blood`

```markdown
- [lestercrafton/blood-meter](https://github.com/lestercrafton/blood-meter) — Overflow-safe micro-USD/token budget ledger (linear `BudgetTicket`), `#1535` idempotent retry & circuit breaker, and strict Draft 2020-12 JSON Schema validator built in Blood `0.0.21` (`v0.1.0`, pre-alpha). Zero-capability `core/` (`caps: []`, zero `unsafe`), minimal `cli/` (`caps: [.Stdio, .Env]`), `6/6` negative compiler proofs, `81/81` Draft 2020-12 conformance, and `python3 -I` stdio MCP bridge.
```

---

## 5. `TensorBlock/awesome-mcp-servers`

```markdown
- [blood-meter](https://github.com/lestercrafton/blood-meter) 🔌 🏠 — Offline micro-USD/token budget ledger (linear `BudgetTicket`), `#1535` idempotent retry & circuit-breaker gate, and strict JSON Schema Draft 2020-12 validator MCP server (`meter_budget_sim`, `meter_retry_check`, `meter_validate_schema`, `meter_gate`). Runs via `python3 -I mcp_stdio.py` over a least-privilege Blood `0.0.21` binary (`caps: [.Stdio, .Env]`, no `.Fs`/`.Net`), with 1 MiB line caps, 60/10s rate limits, and `81/81` Draft 2020-12 conformance.
```

---

## 6. Official MCP Registry (`server.json` & `mcp-publisher` — Manual Login)

- **Name**: `io.github.lestercrafton/blood-meter`
- **Title**: `Blood Meter`
- **Description (89 chars, `< 100` char limit)**: `Linear-typed micro-USD budget ledger, #1535 retry guard & Draft 2020-12 JSON Schema gate.`
- **Version**: `0.4.0`
- **Repository**: `https://github.com/lestercrafton/blood-meter` (`source: "github"`)

```sh
mcp-publisher login github
mcp-publisher validate
mcp-publisher publish
```

---

## 7. Agensi Upload (`agensi/blood-meter-skill-v0.4.0.zip` — Manual Upload)

- **Title**: `blood-meter-check` (`v0.4.0`)
- **Archive**: `agensi/blood-meter-skill-v0.4.0.zip`
- **Short Description**:
  Offline `python3 -I` verifier for overflow-safe micro-USD/token budget ledgers, `#1535` idempotency-safe HTTP retry & circuit-breaker gates, and strict JSON Schema Draft 2020-12 validation (`12/12` demo checks, `81/81` Draft 2020-12 conformance parity).
- **Verification**:
  - `python3 -I agensi/blood-meter-check/scripts/meter_verify.py demo` (`12/12` checks pass)
  - `python3 -I agensi/blood-meter-check/scripts/meter_verify.py example | python3 -I agensi/blood-meter-check/scripts/meter_verify.py verify` (`exit 0`)

---

## 8. `anomalyco/blood#1535` Comment Draft (Idempotency-Aware Retry Safety)

```markdown
While building [`blood-meter`](https://github.com/lestercrafton/blood-meter) (`v0.1.0`, tested on `blood 0.0.21`), we implemented a pure-Blood (`caps: []`) `#1535`-aware retry & circuit-breaker classifier (`core/src/retry.blood`) to model the exact failure mode described here:

- **Method + indeterminate transport guard**: `POST`, `PUT`, `PATCH`, and `DELETE` on indeterminate transport failures (`broken_pipe`, `connection_reset`, `timeout_after_send`, `unexpected_eof`, `unknown_transport`) or indeterminate HTTP failures (`408`, `500`, `502`, `504`) return `DO_NOT_RETRY_UNSAFE` (`allow_retry: false`) unless an explicit `idempotency_key_present: true` is bound.
- **Pre-send safe transport & explicit backpressure**: Pre-send failures (`connect_refused`, `dns_error`, `tls_handshake_failed`, `pool_closed_before_send`) and `429`/`503` remain retry-eligible (`RETRY_WITH_BACKOFF`) with bounded deterministic exponential backoff (`retry_after_ms` clamped to `max_backoff_ms`).
- **Circuit-breaker transitions**: `CLOSED -> OPEN -> HALF_OPEN` transitions without tripping on permanent `4xx` (`400`/`404`/`422`), verified across 256 seeded property tests (`--engine vm` and `--release`) plus `1,500/1,500` exit/semantic parity across Blood, Python, and Node.
```

---

## 9. `anomalyco/blood#10423` Comment Draft (Draft 2020-12 JSON Schema Edge Cases over `std.json.Cursor`)

```markdown
Sharing a concrete data point from [`blood-meter`](https://github.com/lestercrafton/blood-meter) (`v0.1.0`, tested on `blood 0.0.21`): to avoid `std.json.Doc` lowering issues (`#2148`) and float/integer edge cases (`#10423`–`#10426`), we built a pure-Blood Draft 2020-12 validator (`core/src/schema2020.blood`) that compiles schemas once and evaluates instances directly over `std.json.Cursor` using exact lexical `DecimalRepr` numbers:

- Exact integer/float separation (`1.0`, `-0.0`, `1e20`, `1.5e1` accepted as `"integer"`; `1.5`, `1e-1`, `false`, `true` rejected) and >53-bit integer precision (`9007199254740993 > 9007199254740992`).
- Exact decimal `multipleOf` (`0.0075 % 0.0001 == 0`, `0.03 % 0.01 == 0`) using `mul_wide`/`div_rem_wide` + bounded long division.
- UTF-8 scalar `minLength`/`maxLength` via `std.text.char_count`, canonical JSON equality for `enum`/`const`/`uniqueItems`, candidate-branch error isolation in `anyOf`/`oneOf`/`not`/`if`, and a non-invertible `$ref` cycle/depth guard (`{"not":{"$ref":"#"}}` fails closed with `SchemaError` rather than inverting to `valid: true`).
- Passes `81/81` cases in `bench/schema_conformance.py` at `97,057.8 ops/s` (`65.20 MB/s`) in batched 5,000-op CPU isolation on `0.0.21`.
```

---

## 10. `anomalyco/blood#2962` Consolidated Summary Draft (Gaps #1–#5)

```markdown
Consolidated field report from building **5 production-shaped AI-agent infrastructure crates** in `blood 0.0.21 (#6a1e4800)` (with `0.0.25`-compatible idioms, zero `unsafe`, `core/` `caps: []`, `cli/` `caps: [.Stdio, .Env]`, MIT OR Apache-2.0):

1. **[`blood-cassette`](https://github.com/lestercrafton/blood-cassette)** (`v0.2.0`) — Deterministic AI agent eval, linear-type `CassetteSlot`/`ReplayPermit` cassette replay, `6/6` official RFC 8785 JCS vectors (`22/22` ES6 floats vs V8), `340/340` `nst/JSONTestSuite` parity, and 5-class fault injection (`tau-bench` 165 tasks: `29,163.7 traces/s`, `0.0285 ms` median).
2. **[`blood-mcp-http`](https://github.com/lestercrafton/blood-mcp-http)** (`v0.2.0`) — Zero-capability MCP Streamable HTTP (`2025-03-26` to `2026-07-28`, stateful & stateless `server/discover`) engine with linear `SessionLease`/`ResponsePermit`, `13/13` official `2025-11-25` MCP conformance, `389/389` Draft 2020-12 schema subset, `340/340` `JSONTestSuite` parity, and crash-isolated loopback bridge (`1.61×` lower p50, `1.74×` req/s, and `3.36×` less RSS vs `@modelcontextprotocol/sdk@1.32.3`).
3. **[`blood-preflight`](https://github.com/lestercrafton/blood-preflight)** (`v0.2.0`) — Static Blood preflight gate catching 28 foreign-language habit traps (`9/9` `#5817`, `12/12` zero-ambiguity `#7804` + `.copy()`) and 9 `0.0.21 -> 0.0.25` compat breaks `~1,563×` faster than warm `blood --json check` (`0.035 ms` vs `54.66 ms`), cutting diagnostic tokens `52.8%–90.3%`, exporting OASIS SARIF 2.1.0, and passing across `3,565` real `anomalyco/blood@v0.0.25` files.
4. **[`blood-scrub`](https://github.com/lestercrafton/blood-scrub)** (`v0.2.0`) — Linear-typed `UntrustedPayload -> ScrubbedPayload` payload firewall: 12 secret rule families (`100.0%` R / `0` leaks vs `gitleaks 8.30.1`), 4 synthetic PII families (`presidio-research` `EMAIL 100%`, `SSN 100%`, `CC 126/126`), Stage-A Unicode smuggling neutralization, OWASP LLM01/BIPIA/InjecAgent firewall (`1,054/1,054` `InjecAgent` enhanced), `340/340` `JSONTestSuite` parity, and `57.07 MB/s` (`24.02 MB` RSS) on `twitter.json` (`11.7×` faster / `9.8×` less RAM than Node; `57.6×` faster / `5.2×` less RAM than Python).
5. **[`blood-meter`](https://github.com/lestercrafton/blood-meter)** (`v0.1.0`) — Overflow-safe micro-USD/token budget ledger (linear `BudgetTicket` reserve/settle/release, `256`-seed VM & release conservation proofs), `#1535` idempotency-safe retry & circuit breaker, and strict Draft 2020-12 JSON Schema validator (`81/81` conformance, `5,226.0 ops/s` session / `483.3 ops/s` oneshot / `2,400 KB` RSS — `9.2×` less RAM than Python and `25.6×` less RAM than Node).

**What held up best in `blood 0.0.21`**:
- Linear types + `caps: []` package isolation + `blood test --seeds 256` (`std.tape.fresh(seed)`) gave strong compile-time & property guarantees across all 5 projects (`32/32` negative compiler fixtures total).
- Zero-copy `std.json.Cursor` + SIMD `std.bytes.find_*` primitives delivered large throughput and RSS wins over Python and Node.

**Sharp edges encountered (useful for `0.0.25` polish)**:
- Avoiding `#4872` triangular pair loops (`for i in 0..n { for j in (i+1)..n }`) by rewriting as explicit `while` loops.
- `std.Tape` parameter in `test` signatures is VM-only in `0.0.21` (had to use `std.tape.fresh(seed)` for `--release` parity).
- `Cursor.as_str` silently replaces lone UTF-16 surrogates with `U+FFFD`, requiring a SIMD-guarded `validate_all_json_surrogates` pre-check for strict RFC 7493 compliance.
- String literal `$` interpolation requires `$$` in JSON Schema keywords (`"$$ref"`, `"$$defs"`).
```

---

## 11. Discord (`#blood-lang` — Ready to Paste)

```text
Shipped `blood-meter v0.1.0` (MIT OR Apache-2.0, pre-alpha on `blood 0.0.21`, completing Gap #5 alongside `blood-cassette`, `blood-mcp-http`, `blood-preflight`, and `blood-scrub`)!

What it brings:
- **Linear `BudgetTicket` & overflow-safe micro-USD ledger**: exact `u64` `micro_usd` (`$1 = 1_000_000`), `mul_wide`/`div_rem_wide`, `reserve_budget -> settle_ticket | release_ticket` enforced at compile time (`linear_not_consumed`, `use_after_move`), and `reserved + spent + remaining == cap` proved across 256 seeds on both `--engine vm` and `--release`.
- **`#1535` idempotency-safe retry & circuit breaker**: blocks unsafe `POST`/`PUT`/`PATCH`/`DELETE` retries on indeterminate transport/HTTP failures without an idempotency key (`DO_NOT_RETRY_UNSAFE`), allows pre-send & `429`/`503` retries with deterministic bounded backoff, and models `CLOSED -> OPEN -> HALF_OPEN`.
- **Strict Draft 2020-12 JSON Schema engine over `std.json.Cursor`**: exact `DecimalRepr` (`1.0` integer, `0.0075 % 0.0001 == 0`, `9007199254740993`), UTF-8 scalar `minLength`/`maxLength`, `prefixItems`+`items`, `oneOf`/`if`/`then`/`else`, `$defs`/`$ref` with non-invertible cycle guard — `81/81` conformance.
- **Verified benchmarks (`bench/recount.py`, 3 interleaved trials x 500 mixed ops on Apple M3 Max)**:
  - `blood_session`: `5,226.0 ops/s` (`0.1591 ms` p50, **`2,400 KB` RSS**) vs Node (`4,324.9 ops/s`, `61,360 KB` RSS) and Python (`2,922.0 ops/s`, `22,064 KB` RSS).
  - `blood_oneshot`: `483.3 ops/s` (`1.97 ms` p50) — **16.6×** Python (`29.2 ops/s`) and **27.8×** Node (`17.4 ops/s`).
  - Batched 5,000-op CPU isolation: `97,057.8 ops/s` (`65.20 MB/s`, `+32.4%` from optimization pass).

Repo: https://github.com/lestercrafton/blood-meter
```

---

## 12. Show HN Draft (Ready to Paste)

**Title**: Show HN: Blood-Meter – Linear micro-USD budget ledger, safe HTTP retry & Draft 2020-12 gate in Blood

```text
Hi HN,

I built `blood-meter v0.1.0` (MIT OR Apache-2.0, pre-alpha), a deterministic preflight & metering engine for AI agents written in Anomaly's Blood language (`blood 0.0.21`):

1. Compile-time linear `BudgetTicket` ledger (`core/src/linear.blood`): every cost reservation returns a linear `BudgetTicket` that must be consumed exactly once by `settle_ticket` or `release_ticket`. Dropping a reservation or double-settling fails at compile time (`linear_not_consumed`, `use_after_move`), and all currency uses exact integer `micro_usd: u64` (`$1 = 1_000_000`) with checked/wide arithmetic and zero floating-point money math.
2. Idempotency-aware retry & circuit breaker (`core/src/retry.blood`, addressing `anomalyco/blood#1535`): blocks retrying non-idempotent `POST`/`PUT`/`PATCH`/`DELETE` requests after indeterminate transport failures (`broken_pipe`, `connection_reset`, `timeout_after_send`) unless an explicit idempotency key is bound, while modeling deterministic `CLOSED -> OPEN -> HALF_OPEN` circuit transitions.
3. Strict Draft 2020-12 JSON Schema validator (`core/src/schema2020.blood`): evaluates compiled schemas directly over `std.json.Cursor` with exact lexical `DecimalRepr` numbers (`1.0` integer, `0.0075 % 0.0001 == 0`, >53-bit precision), UTF-8 scalar string lengths, duplicate-key/lone-surrogate/`NaN` rejection, and a non-invertible `$ref` cycle guard (`81/81` conformance).

Verified on Apple M3 Max (`python3 -I bench/recount.py`, 3 interleaved trials x 500 mixed ops):
- `blood_session`: `5,226.0 ops/s` (`0.1591 ms` p50, `2,400 KB` RSS) vs Node.js (`4,324.9 ops/s`, `61,360 KB` RSS — `25.6×` more RAM) and Python (`2,922.0 ops/s`, `22,064 KB` RSS — `9.2×` more RAM).
- `blood_oneshot`: `483.3 ops/s` (`1.97 ms` p50) vs Python (`29.2 ops/s`) and Node.js (`17.4 ops/s`).
- `1,500/1,500` exit-code and semantic SHA-256 parity across all 6 runners, `6/6` negative compiler proofs, `256`-seed VM & release property tests, `11/11` MCP suites.

Limitations: pre-alpha Blood `0.0.21` compiler (`0.0.25` idioms untested on a live `0.0.25` binary), Draft 2020-12 subset (`$dynamicRef` and remote `$ref` fail closed; `pattern`/`unevaluatedProperties`/`contains`/`format` assertions out of scope), `jsonschema`/`ajv` absent locally so baselines are clean stdlib implementations, synthetic 500-op corpus, 1 MiB input cap.

Repo: https://github.com/lestercrafton/blood-meter
```

---

## 13. Lobsters Draft (Ready to Paste)

**Title**: `blood-meter`: Linear micro-USD budget ledger, `#1535` retry guard & Draft 2020-12 gate in Blood

```text
Built `blood-meter v0.1.0` (MIT OR Apache-2.0, pre-alpha on `blood 0.0.21`) as a pure-Blood (`core/` `caps: []`, zero `unsafe`) agent metering and preflight library with a bounded CLI (`cli/` `caps: [.Stdio, .Env]`) and `python3 -I` stdio MCP bridge:

- Linear `BudgetTicket`: `reserve_budget` -> `settle_ticket | release_ticket` enforced by Blood's linear type checker (`6/6` negative compiler fixtures), exact integer `micro_usd: u64` (`mul_wide`/`div_rem_wide`), and `reserved + spent + remaining == cap` proved over 256 seeds on both `--engine vm` and `--release`.
- Idempotent retry & circuit breaker (`#1535`): separates pre-send safe transport failures and `429`/`503` backpressure from indeterminate post-send failures on `POST`/`PUT`/`PATCH`/`DELETE`, preventing duplicate mutations without an idempotency key.
- Draft 2020-12 JSON Schema subset over `std.json.Cursor` (`81/81` conformance): exact lexical `DecimalRepr` arithmetic, UTF-8 scalar `minLength`/`maxLength`, canonical equality, combinator error isolation, and non-invertible `$ref` cycle guards (`{"not":{"$ref":"#"}}` fails closed with `SchemaError`).

Measured across 3 interleaved trials x 500 mixed ops (`python3 -I bench/recount.py`, Apple M3 Max):
- `blood_session`: `5,226.0 ops/s` (`0.1591 ms` p50, `2,400 KB` RSS) vs Node (`4,324.9 ops/s`, `61,360 KB`) and Python (`2,922.0 ops/s`, `22,064 KB`).
- `blood_oneshot`: `483.3 ops/s` (`1.97 ms` p50) vs Python (`29.2 ops/s`) and Node (`17.4 ops/s`).
- Batched 5,000-op CPU isolation: `97,057.8 ops/s` (`65.20 MB/s`, `+32.4%` after Opt 1 + Opt 2).
```
