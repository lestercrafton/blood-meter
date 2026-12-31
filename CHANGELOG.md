# Changelog

All notable changes to `blood-meter` are documented here. Format follows Keep a Changelog; versioning follows SemVer (pre-alpha `0.x`).

## [0.5.0] — 2026-12-30

### Added
- **Linear-Time Thompson-NFA Lookahead Assertions (`core/src/regex_nfa.blood`)**: Supports positive `(?=...)` and negative `(?!...)` zero-width lookahead assertions (nested and quantified, `MAX_LOOKAROUNDS = 32`, state kinds `7u8`/`8u8`) via bottom-up reverse-NFA CSR bitmask precomputation (`Vec<u32>`), keeping matching strictly linear in input length with iterative epsilon closure (no recursion overflow). Closes `#2`.
- **Accurate Fail-Closed Regex Diagnostics (`core/src/regex_nfa.blood`)**: Replaces misleading `nothing to repeat before quantifier in regex` errors on unsupported `(?...)` constructs with explicit diagnostics for `(?<=...)`, `(?<!...)`, `(?<name>...)`, lone `(?`, and unknown `(?...)`.
- **Draft 2020-12 Format Assertion Module (`core/src/formats.blood`)**: Validates `uuid`, `date-time`, `date`, `time`, `ipv4`, `ipv6`, `email`, `hostname`, `uri`, `uri-reference`, `json-pointer`, and `regex` (Gregorian leap years, RFC 3339 UTC `23:59:60` leap-second normalization; unknown format names pass; non-strings ignored). Remains annotation-only by default; enabled via the `format-assertion` `$vocabulary` or opt-in `assert_formats: true`. Closes `#3` and `#4`.
- **Backward-Compatible Options APIs (`core/src/schema2020.blood`)**: Added `compile_schema_from_cursor_with_options`, `compile_schema_from_cursor_with_externals_and_options`, `validate_schema_doc_with_instance_and_options`, `validate_schema_bytes_with_options`, and optional `"assert_formats": bool` on `validate_schema_request_cursor_cached` (safe regardless of JSON key order).

### Verified
- Official `JSON-Schema-Test-Suite` Draft 2020-12 core (`b66285956f2f`): **`1,262/1,262` (`100.00%`), `0` FAIL, `0` UNSUP**.
- Format assertions (`assert_formats: true`, excluding the single annotation-only-by-default case per file): `format-uuid.json` `29/29`, `format-date.json` `82/82`, `format-ipv4.json` `41/41`, `format-ipv6.json` `51/51`, `format-json-pointer.json` `46/46`, `format-regex.json` `18/18`, `format-date-time.json` `54/57` (3 historical IERS leap-second table dates differ from algorithmic RFC 3339).
- Dual toolchain: `blood check` + `blood test` (`25/25`) pass on both `blood 0.0.25` and `blood 0.0.28` (`BLOOD_TOOLCHAIN=local`).
- Canonical suite `97/97`, negative proofs `6/6`, MCP black-box suites `11/11`, Agensi checks `12/12`.

## [0.4.0] — 2026-12-28

### Added
- **Pure-Blood Linear-Time Thompson NFA Regex Engine (`core/src/regex_nfa.blood`)**: ReDoS-proof (`MAX_NFA_STATES = 4096`, `MAX_REGEX_REPEAT = 256`), `caps: []`, zero `unsafe`, supporting ECMA-262 literals (incl. UTF-8/Unicode), `.`, `^`/`$`, `[...]`/`[^...]`, `(...)`/`(?:...)`, `|`, `*`/`+`/`?`/`{m,n}` (greedy & non-greedy), `\d`/`\w`/`\s`, `\xHH`/`\uHHHH`/`\u{...}`, and `\p{Letter}`/`\p{L}` (`\P{...}`). Enabled `pattern` and `patternProperties` (interacting cleanly with `properties`, `additionalProperties`, and `unevaluatedProperties`).
- **Pure-Blood RFC 3986 URI & JSON Pointer Module (`core/src/uri.blood`)**: relative URI resolution with dot-segment removal, non-hierarchical URN handling, `%XX` percent-decoding, JSON Pointer fragment normalization (`~1`/`~0`), and plain-name anchor validation.
- **Full Draft 2020-12 Core Resolution (`core/src/schema2020.blood`, `core/src/engine.blood`)**:
  - Embedded `$id`, `$anchor`, `$dynamicAnchor`, and `$dynamicRef` (Draft 2020-12 bookend rule + runtime `dyn_scopes` stack).
  - `$vocabulary` metaschema gating (respects disabled validation vocabulary; rejects unknown required vocabularies).
  - Optional inline `"external_schemas"` registry on `validate-schema`, `gate`, and `register-schema` (zero network access; unregistered remote URIs still fail closed).
  - Empty `enum: []` (valid schema matching no instance) and lazy `$ref` compilation into unknown/non-applicator keywords.
- **Apples-to-Apples Official Suite Wiring (`bench/run_official_suite.py`)**: Wired `externalSchemas` uniformly into `blood-meter`, Node `ajv 8.21.0`, and Python `jsonschema 4.26.0`.

### Changed
- **Official `JSON-Schema-Test-Suite` Draft 2020-12 Core (`5010d028b8ad`, `1,262` cases)**:
  - **`blood_meter_v040`**: **`1,262/1,262` PASS (`100.00%`), `0` FAIL, `0` UNSUP** (up from `948` in `v0.1.0`, `1,020` in `v0.2.0`, `1,015` in `v0.3.0`).
  - `python_jsonschema_2020` (`4.26.0`, with `externalSchemas`): `1,252/1,262` (`99.21%`), `4` FAIL, `6` UNSUP.
  - `ajv_2020` (`8.21.0`, with `externalSchemas`): `1,188/1,262` (`94.14%`), `44` FAIL, `30` UNSUP.
- **3-Trial Interleaved Peer Bench (`500` nested schemas, live `blood 0.0.25`)**: **`blood_session_cached` `7.89 ms`, `63,356.3 ops/s`, `p50 0.0106 ms`, `p95 0.0142 ms`, `2,400 KB` RSS** (`2.23×` inline Blood, `1.54×` faster / `9.7×` less RAM vs `py_jsonschema_compiled`, `233.5×` faster / `48.1×` less RAM vs `ajv_fresh`; in-proc V8 JIT `ajv_compiled` is `11.8×` faster at `12.3×` more RAM).
- Bumped version to `0.4.0` across manifests, `mcp_stdio.py`, `cli.blood`, and Agensi zip (`agensi/blood-meter-skill-v0.4.0.zip`).

## [0.3.0] — 2026-12-28

### Changed
- **Live `blood 0.0.25` Toolchain**: Migrated `workspace.blood`, `manifest.json`, `core/package.blood`, `cli/package.blood`, `bench/verify_negative.py`, `Makefile`, `CONTRIBUTING.md`, `server.json`, `antigravity/blood-meter/plugin.json`, `mcp_stdio.py`, and Agensi skill (`agensi/blood-meter-skill-v0.3.0.zip`) to live `blood 0.0.25 (store vintage #e480e909)`. Removed old `v0.1.0`/`v0.2.0` zips and all hardcoded user paths.
- **Fail-Closed `$schema` Metaschema Guard (`core/src/schema2020.blood`)**: Rejects non-Draft-2020-12 `$schema` URIs with `MeterError.SchemaError` (exit `2`), eliminating the last 2 `vocabulary.json` FAILs.
- **Re-verified Accepted Benchmarks on `blood 0.0.25`**:
  - Official `JSON-Schema-Test-Suite` (`5010d028b8ad`, `1,262` core cases): **`1,015/1,262` PASS (`80.43%`), `0` FAIL, `247` fail-closed UNSUP, `100.00%` supported accuracy** (`vocabulary.json` shifted `5 pass / 2 fail` → `7 fail-closed unsup`).
  - 3-trial interleaved peer bench (`500` nested schemas): **`blood_session_cached` `8.15 ms`, `61,315.8 ops/s`, `p50 0.0108 ms`, `p95 0.0138 ms`, `2,224 KB` RSS** (**1.99×** inline Blood, **1.59× faster / 11.3× less RAM** than `py_jsonschema_compiled`, **237.0× faster / 53.3× less RAM** than `ajv_fresh`; in-proc V8 JIT `ajv_compiled` is `8.4×` faster at `13.5×` more RAM).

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
