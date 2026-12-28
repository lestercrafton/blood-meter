# Contributing to `blood-meter`

Thank you for your interest in contributing to `blood-meter`.

## Licensing

`blood-meter` is dual-licensed under **MIT OR Apache-2.0** (`LICENSE-MIT` and `LICENSE-APACHE`).
Unless you explicitly state otherwise, any contribution intentionally submitted for inclusion in this repository is dual-licensed under both MIT and Apache-2.0 without additional terms or conditions.

## Local Toolchain & Environment Rules

- Target Blood toolchain: `blood 0.0.21` (written with `0.0.25`-compatible idioms), resolved locally at `/Users/lestercrafton/.blood/bin/blood`.
- Always run Blood and Python commands offline and without auto-updates or bytecode emission:

```sh
export BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
```

- Never run `blood update`, modify `/Users/lestercrafton/.blood/`, or add network calls to build/test scripts.
- Never commit `.blood/`, compiled binaries (`cli/blood-meter`), `*.wasm`, `*.profdata`, `__pycache__/`, `*.pyc`, or `.DS_Store`.

## Capability & Blood Coding Policy

1. **Least-privilege capability separation**:
   - `core/` MUST remain `caps: []` with zero `unsafe` blocks, zero I/O, and zero `std.crypto`, `pkg/tls`, `pkg/jwt`, `std.hash` BLAKE3, or `std.SecureMap.new()`.
   - `cli/` MUST remain `caps: [.Stdio, .Env]` and strictly withhold `.Fs`, `.Net`, `.Process`, `.Clock`, `.Random`, `.Db`, `.Tty`, `.Scheduler`, and `.Ffi`.
2. **`0.0.25`-compatible idioms**:
   - Declare an explicit `namespace` at the top of every `.blood` file and specify explicit `pub` or `priv` visibility on every item and struct field.
   - Provide public accessor functions/methods on `core` linear/opaque structs (`BudgetTicket`, `BudgetLedger`) for cross-package reads.
   - Never name user-defined types `Self` or root primitives (`u8`..`u128`, `i8`..`i128`, `f32`, `f64`, `bool`, `str`, `usize`, `isize`).
   - Avoid `#4872` triangular pair loops (`for i in 0..n { for j in (i+1)..n { ... } }`); use explicit `while` counters.
   - Write release-compatible property tests as `test "name" (seed: u64)` with `let t = std.tape.fresh(seed)` inside the body.
   - Validate all untrusted JSON strictly with `std.json.Cursor` (single-pass field validation, recursive unescaped duplicate-key checks via `Field.key_str()`, lone UTF-16 surrogate checks, and RFC 8259 number validation rejecting `NaN`/`Infinity`).
   - Use overflow-safe integer arithmetic (`std.u64.checked_add`, `checked_sub`, `checked_mul`, `mul_wide`, `div_rem_wide`) with zero floating-point money math.
   - Never propagate `?` across a live linear `BudgetTicket`.
3. **Compile-time invariants & negative fixtures**:
   - Linear `BudgetTicket` values must be consumed exactly once via `settle_ticket` or `release_ticket` along all control-flow paths. Add or update negative compiler fixtures under `negative/` whenever compile-time safety invariants change.
4. **Python & Node helpers (`mcp_stdio.py`, `agensi/`, `bench/`)**:
   - Python 3.10+ standard library only; must execute cleanly under `python3 -I` with `PYTHONDONTWRITEBYTECODE=1`.
   - Node.js baselines must use built-in Node.js modules only with strict RFC 8259 JSON parsing.

## PR & Verification Expectations

Every pull request must pass the full local verification suite cleanly with zero lint warnings and updated tests/conformance/benchmarks where applicable:

```sh
export BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
make check
make lint
make test
make test-vm
make test-release
make build
make negative
make conformance
make mcp-test
make agensi
make recount
```
