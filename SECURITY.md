# Security Policy

## Supported Versions

Security fixes apply to the current `blood-meter` `0.1.x` release line and the `blood-meter/v1` wire contract.

## Threat Model & Architecture

`blood-meter` isolates budget accounting, `#1535` retry safety, and Draft 2020-12 JSON Schema validation from process I/O and editor bridges using Blood's capability system, linear types, and Python isolated execution:

- **Least-privilege capability boundaries**:
  - **`core/` (`caps: []`)**: Zero capabilities, zero `unsafe` blocks, and zero I/O. Cannot access the filesystem, network, stdio, environment, clock, randomness, databases, processes, or FFI. Uses Blood linear types (`BudgetTicket`) and encapsulated `BudgetLedger` fields so reservations cannot be leaked (`linear_not_consumed`), double-settled (`use_after_move`), or directly mutated across package boundaries.
  - **`cli/` (`caps: [.Stdio, .Env]`)**: Reads bounded stdin payloads and writes structured JSON to stdout. Strictly withholds `.Fs`, `.Net`, `.Process`, `.Clock`, `.Random`, `.Db`, `.Tty`, `.Scheduler`, and `.Ffi`.
- **Overflow-safe exact money accounting**:
  - All monetary amounts use integer `micro_usd: u64` (`$1 = 1_000_000` micro-USD) with `std.u64.mul_wide`, `div_rem_wide`, `checked_add`, `checked_sub`, and pre-commit conservation checks (`reserved + spent + remaining == cap`), eliminating floating-point rounding drift and silent wraparound.
- **Idempotent-safe retry guard (`#1535`)**:
  - Non-idempotent methods (`POST`, `PUT`, `PATCH`, `DELETE`) on indeterminate transport or HTTP failures (`broken_pipe`, `connection_reset`, `timeout_after_send`, `unexpected_eof`, `408`, `500`, `502`, `504`) are classified as `DO_NOT_RETRY_UNSAFE` unless `idempotency_key_present` is `true`.
- **Fail-closed Draft 2020-12 JSON Schema validator**:
  - Enforces a strict `MAX_SCHEMA_DEPTH` (`64`) and `(schema_node_id, instance_byte_offset)` cycle guard that fails closed (`MeterError.SchemaError`, exit `2`) and cannot be inverted by `not`, `anyOf`, `oneOf`, or `if`.
  - Rejects remote/URI `$ref`, `$dynamicRef`/`$dynamicAnchor`, and unresolved local pointers fail-closed with exit `2`.
  - Uses exact lexical decimal arithmetic (`DecimalRepr`) with bounded digit padding (`<= 1024`) to avoid IEEE-754 precision errors and exponential memory blowup.
- **Bounded input limits & zero filesystem paths in MCP**:
  - One-shot CLI payloads and `--session` NDJSON lines are strictly capped at **1 MiB (`1,048,576` bytes)**; oversized session lines are drained past `\n` without unbounded buffering.
  - `mcp_stdio.py` runs under `python3 -I`, enforces a **1 MiB** stdin line cap and a `60 calls / 10.0s` sliding-window rate limit, exposes zero filesystem path arguments (`additionalProperties: false`), and sanitizes errors so local paths, environment variables, and Python tracebacks are never leaked.
- **Strict RFC 8259 + surrogate JSON parsing**:
  - Rejects duplicate keys (including `\uXXXX` escapes) at all nesting levels, `NaN`/`Infinity`/`-Infinity`, trailing tokens, unknown request fields, nesting depth `> 128`, and lone/inverted UTF-16 surrogates.
- **Zero unaudited cryptography or TLS**:
  - `blood-meter` intentionally makes zero use of `std.crypto`, `pkg/tls`, `pkg/jwt`, `std.hash` BLAKE3, or `std.SecureMap.new()`.

## Explicit Non-Goals ("What This Does Not Prove")

- `blood-meter` evaluates supplied inline ledger operations, retry inputs, and JSON Schemas. It does not intercept live HTTP/LLM traffic, manage distributed consensus or persistent multi-process state across invocations, enforce server-side idempotency-key storage, or fetch remote `$ref` schemas over the network.

## Reporting a Vulnerability

If you discover a security issue (such as a parser panic, capability boundary bypass, linear-type soundness bypass, `u64` conservation overflow, `$ref` cycle inversion, input-bound bypass, or path/traceback leak in `mcp_stdio.py`):

1. **Do not** open a public issue with exploit details prior to coordination.
2. Report the issue privately to the repository maintainer (Lester Crafton) with:
   - Affected component (`core/`, `cli/`, `mcp_stdio.py`, or `agensi/`) and tested Blood/Python/Node version.
   - A minimal, redacted reproduction payload.
   - Expected vs. observed behavior.
3. Initial acknowledgement target: within 72 hours, followed by a coordinated fix and regression fixture in `negative/`, `bench/schema_conformance.py`, or `bench/test_mcp.py`.
