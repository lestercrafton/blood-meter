# Changelog

All notable changes to `blood-meter` are documented here. Format follows Keep a Changelog; versioning follows SemVer (pre-alpha `0.x`).

## [0.2.0] — 2026-12-28

### Added
- **Draft 2020-12 Applicators & Annotation Tracking (`core/src/schema2020.blood`)**:
  - `propertyNames`, `dependentRequired`, `dependentSchemas`.
  - `contains`, `minContains` (including `0`), and `maxContains`.
  - `unevaluatedProperties` and `unevaluatedItems` via `EvalAnn` annotation tracking (zero overhead when `!doc.has_uneval`).
  - Explicit fail-closed `SchemaError` (exit `2`) on unsupported `pattern` and `patternProperties` keywords (instead of silently ignoring them).
- **Compiled-Schema Cache (`core/src/schema2020.blood`, `core/src/engine.blood`, `cli/src/cli.blood`)**:
  - Added `SchemaDoc`, `SchemaCache` (`MAX_CACHED_SCHEMAS = 64`), `compile_schema_from_cursor`, and `validate_schema_request_cursor_cached`.
  - Added `register-schema` session command and `schema_id` lookup inside `validate-schema` and `gate` (wired persistently into `cli/src/cli.blood`'s `--session` loop).
- **Accepted External Benchmarks & Recount (`bench/`)**:
  - `bench/run_official_suite.py` — official `json-schema-org/JSON-Schema-Test-Suite` (`5010d028b8ad`, `1,262` core Draft 2020-12 cases, unified `validation/tests/*.json` compatibility filter) comparing `blood_meter_v010`, `blood_meter_v020`, `ajv_2020` (`8.21.0`), and `python_jsonschema_2020` (`4.26.0`).
  - `bench/run_peer_bench.py` — 3-trial interleaved peer benchmark (`500` nested energy-dispatch / agent-tool / GPU schemas, warmup=10).
  - `bench/financial_retry_bench.py` — `10,000`-charge float-drift test vs IEEE-754 `f64` and `1,000`-call `#1535` retry-safety test vs naive retry strategies.
  - `bench/recount_accepted.py` — zero-dependency offline recount reproducing all `v0.1.0 -> v0.2.0` tables.
- **Commercial Evaluation Guide**: Added `PILOT.md` (Top 5 commercial benefits, 5-domain evaluation matrix, illustrative non-quote ROI model) and `CHANGELOG.md`.
- **Tests**: Added `v020 draft2020 keywords contains propertyNames dependents unevaluated` (`core/src/core_tests.blood`) and `cli session register-schema cache hit miss and invalid` (`cli/src/cli_tests.blood`), bringing `blood test` to `20/20`.

### Changed
- Bumped version to `0.2.0` in `cli/src/cli.blood`, `server.json`, `antigravity/blood-meter/plugin.json`, `agensi/blood-meter-check/SKILL.md`, `README.md`, `bench/optimization_notes.md`, and `LISTINGS.md`.
- Eliminated 3 `needless_clone` lint notices across `schema2020.blood` and `engine.blood`.
- Official Draft 2020-12 core results improved from `948/1,262` PASS (`163` FAIL, `85.33%` supported accuracy) in `v0.1.0` to **`1,020/1,262` PASS (`2` FAIL, `-98.8%`; `240` fail-closed unsupported; `99.80%` supported accuracy)** in `v0.2.0`.
- Cached `--session` throughput reached **`56,576.8 ops/s`** (`8.84 ms` wall, `p50 0.0120 ms`, `2,432 KB` RSS) — **`2.00×`** faster than inline Blood (`28,238.4 ops/s`), **`1.47×`** faster and **`10.3×`** less RAM than `py_jsonschema_compiled` (`38,391.5 ops/s`, `25,024 KB`), and **`236.9×`** faster and **`51.3×`** less RAM than `ajv_fresh` (`238.8 ops/s`, `124,853 KB`).

## [0.1.0] — 2026-12-28

### Added
- Initial pre-alpha release of `blood-meter` (`MIT OR Apache-2.0`, tested on `blood 0.0.21`).
- Compile-time linear `BudgetTicket` & overflow-safe integer `micro_usd` ledger (`core/src/linear.blood`, `core/src/budget.blood`).
- `#1535` idempotency-safe HTTP retry & circuit-breaker engine (`core/src/retry.blood`).
- Strict Draft 2020-12 JSON Schema core subset over `std.json.Cursor` with exact lexical `DecimalRepr` arithmetic (`core/src/schema2020.blood`, `core/src/json_guard.blood`).
- Least-privilege `core/` (`caps: []`, zero `unsafe`) and `cli/` (`caps: [.Stdio, .Env]`) split, `python3 -I` stdio MCP bridge (`mcp_stdio.py`), `server.json`, Antigravity plugin, and offline Agensi verifier (`agensi/blood-meter-skill-v0.1.0.zip`).
- Initial `81/81` canonical conformance suite, `6/6` negative compiler proofs, `11/11` MCP suites, and 3-trial interleaved `500`-op mixed-corpus benchmarks (`5,226.0 ops/s` session / `483.3 ops/s` oneshot / `2,400 KB` RSS).
