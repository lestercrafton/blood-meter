#!/usr/bin/env python3
"""Stdio MCP bridge for blood-meter (Python 3.10+ stdlib only, run with python3 -I)."""

from __future__ import annotations

import collections
import json
import os
import re
import selectors
import subprocess
import sys
import time
from typing import Any

SERVER_NAME = "blood-meter"
SERVER_VERSION = "0.2.0"
MAX_LINE_BYTES = 1_048_576
MAX_BACKEND_LINE_BYTES = 4_194_304
MAX_JSON_DEPTH = 128
RATE_LIMIT_MAX_CALLS = 60
RATE_LIMIT_WINDOW_SEC = 10.0
SUBPROCESS_TIMEOUT_SEC = 10.0
U64_MAX = (1 << 64) - 1

SUPPORTED_PROTOCOL_VERSIONS = (
    "2026-07-28",
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2025-11-25"

_PATH_LIKE_RE = re.compile(r"(?:[A-Za-z]:)?(?:[/\\][^/\s\"']+){2,}")

READ_ONLY_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_BUDGET_OP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["op"],
    "properties": {
        "op": {
            "type": "string",
            "enum": ["reserve", "settle", "release", "charge_direct"],
        },
        "ticket_key": {"type": ["string", "null"]},
        "model": {"type": ["string", "null"]},
        "max_input_tokens": {"type": ["integer", "null"], "minimum": 0},
        "max_output_tokens": {"type": ["integer", "null"], "minimum": 0},
        "max_cached_tokens": {"type": ["integer", "null"], "minimum": 0},
        "input_tokens": {"type": ["integer", "null"], "minimum": 0},
        "output_tokens": {"type": ["integer", "null"], "minimum": 0},
        "cached_tokens": {"type": ["integer", "null"], "minimum": 0},
        "actual_micro_usd_override": {"type": ["integer", "null"], "minimum": 0},
    },
}

_MODEL_PRICE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "model",
        "input_per_1m_micro_usd",
        "output_per_1m_micro_usd",
        "cached_input_per_1m_micro_usd",
    ],
    "properties": {
        "model": {"type": "string"},
        "input_per_1m_micro_usd": {"type": "integer", "minimum": 0},
        "output_per_1m_micro_usd": {"type": "integer", "minimum": 0},
        "cached_input_per_1m_micro_usd": {"type": "integer", "minimum": 0},
    },
}

_BUDGET_SIM_PROPS: dict[str, Any] = {
    "cap_micro_usd": {
        "type": "integer",
        "minimum": 0,
        "description": "Hard spending ceiling in exact integer micro-USD ($1 = 1_000_000).",
    },
    "max_steps": {
        "type": "integer",
        "minimum": 0,
        "description": "Maximum number of execution steps permitted.",
    },
    "ops": {
        "type": "array",
        "items": _BUDGET_OP_SCHEMA,
        "description": "Ordered sequence of reserve/settle/release/charge_direct operations.",
    },
    "auto_release_open": {
        "type": "boolean",
        "description": "If true, open reservations at end of simulation are released without failing.",
    },
    "pricing": {
        "type": "array",
        "items": _MODEL_PRICE_SCHEMA,
        "description": "Optional custom per-model micro-USD pricing table.",
    },
}

_CIRCUIT_STATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "state",
        "consecutive_failures",
        "failure_threshold",
        "half_open_successes",
        "half_open_target",
        "open_elapsed_ms",
        "open_cooldown_ms",
    ],
    "properties": {
        "state": {"type": "string", "enum": ["CLOSED", "OPEN", "HALF_OPEN"]},
        "consecutive_failures": {"type": "integer", "minimum": 0},
        "failure_threshold": {"type": "integer", "minimum": 1},
        "half_open_successes": {"type": "integer", "minimum": 0},
        "half_open_target": {"type": "integer", "minimum": 1},
        "open_elapsed_ms": {"type": "integer", "minimum": 0},
        "open_cooldown_ms": {"type": "integer", "minimum": 0},
    },
}

_RETRY_CHECK_PROPS: dict[str, Any] = {
    "http_method": {
        "type": "string",
        "enum": ["GET", "HEAD", "OPTIONS", "TRACE", "POST", "PUT", "PATCH", "DELETE"],
    },
    "idempotency_key_present": {"type": "boolean"},
    "failure_kind": {
        "type": "string",
        "enum": [
            "none",
            "http_status",
            "broken_pipe",
            "connection_reset",
            "timeout_after_send",
            "unexpected_eof",
            "unknown_transport",
            "connect_refused",
            "dns_error",
            "tls_handshake_failed",
            "pool_closed_before_send",
        ],
    },
    "http_status": {"type": "integer", "minimum": 0, "maximum": 599},
    "attempt": {"type": "integer", "minimum": 1},
    "retry_after_ms": {"type": "integer", "minimum": 0},
    "circuit_state": _CIRCUIT_STATE_SCHEMA,
    "max_attempts": {"type": ["integer", "null"], "minimum": 1},
    "base_backoff_ms": {"type": ["integer", "null"], "minimum": 0},
    "max_backoff_ms": {"type": ["integer", "null"], "minimum": 0},
}

_VALIDATE_SCHEMA_PROPS: dict[str, Any] = {
    "schema": {
        "type": ["object", "boolean"],
        "description": "Inline JSON Schema Draft 2020-12 object or boolean schema.",
    },
    "instance": {
        "description": "Inline JSON value to validate against schema.",
    },
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "meter_budget_sim",
        "description": (
            "Simulate overflow-safe micro-USD and step budget accounting using Blood's linear "
            "BudgetTicket reserve/settle/release invariants. Proves reserved + spent + remaining == cap."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["cap_micro_usd", "max_steps", "ops"],
            "properties": _BUDGET_SIM_PROPS,
        },
    },
    {
        "name": "meter_retry_check",
        "description": (
            "Evaluate idempotency-safe retry & circuit-breaker policy (mitigating anomalyco/blood#1535). "
            "Blocks indeterminate retries on POST/PUT/PATCH/DELETE unless an idempotency key is bound."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "http_method",
                "idempotency_key_present",
                "failure_kind",
                "http_status",
                "attempt",
                "retry_after_ms",
                "circuit_state",
            ],
            "properties": _RETRY_CHECK_PROPS,
        },
    },
    {
        "name": "meter_validate_schema",
        "description": (
            "Validate an inline JSON instance against an inline JSON Schema Draft 2020-12 schema "
            "with exact integer/decimal precision, UTF-8 scalar lengths, and fail-closed $ref cycle guard."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["schema", "instance"],
            "properties": _VALIDATE_SCHEMA_PROPS,
        },
    },
    {
        "name": "meter_gate",
        "description": (
            "Combined preflight/post-flight gate evaluating optional budget, retry/circuit-breaker, "
            "and Draft 2020-12 schema checks in a single deterministic receipt."
        ),
        "annotations": READ_ONLY_ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "budget": {
                    "type": ["object", "null"],
                    "additionalProperties": False,
                    "required": ["cap_micro_usd", "max_steps", "ops"],
                    "properties": _BUDGET_SIM_PROPS,
                },
                "retry": {
                    "type": ["object", "null"],
                    "additionalProperties": False,
                    "required": [
                        "http_method",
                        "idempotency_key_present",
                        "failure_kind",
                        "http_status",
                        "attempt",
                        "retry_after_ms",
                        "circuit_state",
                    ],
                    "properties": _RETRY_CHECK_PROPS,
                },
                "schema": {
                    "type": ["object", "null"],
                    "additionalProperties": False,
                    "required": ["schema", "instance"],
                    "properties": _VALIDATE_SCHEMA_PROPS,
                },
            },
        },
    },
]

TOOL_NAMES = frozenset(tool["name"] for tool in TOOLS)


class SessionBackendError(Exception):
    """Sanitized backend failure safe to surface in MCP tool error text."""


def _reject_constant(token: str) -> None:
    raise ValueError(f"Non-RFC-8259 numeric constant rejected: {token}")


def _assert_valid_utf8_str(s: str) -> None:
    try:
        s.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Lone UTF-16 surrogate in JSON string rejected.") from exc


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        _assert_valid_utf8_str(key)
        if key in out:
            raise ValueError("Duplicate JSON object key rejected.")
        out[key] = val
    return out


def _check_json_depth(value: Any, max_depth: int = MAX_JSON_DEPTH) -> None:
    if isinstance(value, str):
        _assert_valid_utf8_str(value)
        return
    if not isinstance(value, (dict, list)):
        return
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            raise ValueError(f"JSON nesting depth exceeds {max_depth}.")
        if isinstance(cur, dict):
            nxt = depth + 1
            for child in cur.values():
                if isinstance(child, (dict, list)):
                    stack.append((child, nxt))
                elif isinstance(child, str):
                    _assert_valid_utf8_str(child)
        else:
            nxt = depth + 1
            for child in cur:
                if isinstance(child, (dict, list)):
                    stack.append((child, nxt))
                elif isinstance(child, str):
                    _assert_valid_utf8_str(child)


def parse_strict_json_bytes(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid UTF-8 in JSON input.") from exc
    if not text.strip():
        raise ValueError("Empty JSON input.")
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
        )
    except RecursionError as exc:
        raise ValueError(f"JSON nesting depth exceeds {MAX_JSON_DEPTH}.") from exc
    _check_json_depth(parsed, MAX_JSON_DEPTH)
    return parsed


def sanitize_error_text(msg: object) -> str:
    if not isinstance(msg, str) or not msg.strip():
        return "Request rejected."
    clean = msg.replace("\r", " ").replace("\n", " ").strip()
    clean = _PATH_LIKE_RE.sub("[redacted]", clean)
    for forbidden in ("Traceback", 'File "', "os.environ", "BLOOD_", "mcp_stdio", ".py"):
        if forbidden in clean:
            return "Request failed due to internal validation error."
    if len(clean) > 240:
        clean = clean[:237] + "..."
    return clean


def read_bounded_line(stream: Any) -> tuple[bytes | None, bool]:
    """Read one newline-delimited line up to MAX_LINE_BYTES without unbounded buffering."""
    chunk = stream.readline(MAX_LINE_BYTES + 1)
    if not chunk:
        return None, False
    if not chunk.endswith(b"\n"):
        if len(chunk) > MAX_LINE_BYTES:
            while True:
                more = stream.readline(65536)
                if not more or more.endswith(b"\n"):
                    break
            return b"", True
        line = chunk[:-1] if chunk.endswith(b"\r") else chunk
        return line, False
    line = chunk[:-1]
    if line.endswith(b"\r"):
        line = line[:-1]
    if len(line) > MAX_LINE_BYTES:
        return b"", True
    return line, False


class SlidingWindowRateLimiter:
    def __init__(self, max_calls: int, window_sec: float) -> None:
        self._max_calls = max_calls
        self._window_sec = window_sec
        self._timestamps: collections.deque[float] = collections.deque()

    def allow(self) -> bool:
        now = time.monotonic()
        cutoff = now - self._window_sec
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()
        if len(self._timestamps) >= self._max_calls:
            return False
        self._timestamps.append(now)
        return True


class BloodSessionClient:
    def __init__(self, bin_path: str | None = None) -> None:
        if bin_path:
            self._bin_path = bin_path
        else:
            env_bin = os.environ.get("BLOOD_METER_BIN", "").strip()
            if env_bin:
                self._bin_path = env_bin
            else:
                base_dir = os.path.dirname(os.path.abspath(__file__))
                self._bin_path = os.path.join(base_dir, "cli", "blood-meter")
        self._proc: subprocess.Popen[bytes] | None = None
        self._rx_buf = bytearray()

    def close(self, force_kill: bool = False) -> None:
        proc = self._proc
        self._proc = None
        self._rx_buf.clear()
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass
        if force_kill:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=1.0)
            else:
                proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def _spawn_proc(self) -> subprocess.Popen[bytes]:
        if not os.path.isfile(self._bin_path) or not os.access(self._bin_path, os.X_OK):
            raise SessionBackendError("Meter backend unavailable.")
        try:
            self._proc = subprocess.Popen(
                [self._bin_path, "--session"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={
                    "BLOOD_TOOLCHAIN_AUTO": "0",
                    "BLOOD_OFFLINE": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                bufsize=0,
            )
        except OSError as exc:
            raise SessionBackendError("Failed to start meter backend.") from exc
        self._rx_buf.clear()
        return self._proc

    def _ensure_proc(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self.close()
        return self._spawn_proc()

    def _read_line(self, proc: subprocess.Popen[bytes], timeout_sec: float) -> bytes:
        if proc.stdout is None:
            raise SessionBackendError("Backend output stream unavailable.")
        fd = proc.stdout.fileno()
        deadline = time.monotonic() + timeout_sec
        sel = selectors.DefaultSelector()
        sel.register(fd, selectors.EVENT_READ)
        try:
            while True:
                nl_idx = self._rx_buf.find(b"\n")
                if nl_idx != -1:
                    line = bytes(self._rx_buf[:nl_idx])
                    del self._rx_buf[: nl_idx + 1]
                    return line
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    raise TimeoutError("Meter backend timed out.")
                events = sel.select(timeout=remaining)
                if not events:
                    raise TimeoutError("Meter backend timed out.")
                try:
                    chunk = os.read(fd, 65536)
                except OSError as exc:
                    raise SessionBackendError("Meter backend read failed.") from exc
                if not chunk:
                    raise SessionBackendError("Meter backend exited unexpectedly.")
                self._rx_buf.extend(chunk)
                if len(self._rx_buf) > MAX_BACKEND_LINE_BYTES:
                    raise SessionBackendError("Meter backend output exceeded size limit.")
        finally:
            sel.close()

    def _respawn_best_effort(self, force_kill: bool = False) -> None:
        self.close(force_kill=force_kill)
        try:
            self._spawn_proc()
        except SessionBackendError:
            pass

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            encoded = json.dumps(
                payload,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise SessionBackendError("Invalid JSON request payload.") from exc

        if len(encoded) > MAX_LINE_BYTES:
            raise SessionBackendError("Serialized request exceeds 1 MiB session line limit.")

        proc = self._ensure_proc()
        if proc.stdin is None:
            self._respawn_best_effort()
            raise SessionBackendError("Backend input stream unavailable.")

        try:
            proc.stdin.write(encoded + b"\n")
            proc.stdin.flush()
            resp_line = self._read_line(proc, SUBPROCESS_TIMEOUT_SEC)
        except TimeoutError as exc:
            self._respawn_best_effort(force_kill=True)
            raise SessionBackendError("Meter backend timed out.") from exc
        except SessionBackendError:
            self._respawn_best_effort()
            raise
        except OSError as exc:
            self._respawn_best_effort()
            raise SessionBackendError("Meter backend communication failed.") from exc

        try:
            resp = parse_strict_json_bytes(resp_line)
        except ValueError as exc:
            self._respawn_best_effort()
            raise SessionBackendError("Meter backend returned invalid JSON.") from exc

        if type(resp) is not dict:
            self._respawn_best_effort()
            raise SessionBackendError("Meter backend returned invalid envelope.")
        return resp


def _write_json_rpc(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    sys.stdout.buffer.write(line.encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": sanitize_error_text(message)},
    }


def _tool_error(message: str) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": sanitize_error_text(message)}],
        "isError": True,
    }


def _tool_success(result_obj: Any) -> dict[str, Any]:
    text = json.dumps(result_obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": False,
    }


def _is_u64(val: Any) -> bool:
    return type(val) is int and 0 <= val <= U64_MAX


def _validate_budget_args(arguments: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    allowed = {"cap_micro_usd", "max_steps", "ops", "auto_release_open", "pricing"}
    unknown = sorted(set(arguments.keys()) - allowed)
    if unknown:
        return None, "Unexpected argument(s) for budget simulation."
    for req in ("cap_micro_usd", "max_steps", "ops"):
        if req not in arguments:
            return None, f"Missing required argument '{req}'."
    if not _is_u64(arguments["cap_micro_usd"]):
        return None, "Argument 'cap_micro_usd' must be an unsigned 64-bit integer."
    if not _is_u64(arguments["max_steps"]):
        return None, "Argument 'max_steps' must be an unsigned 64-bit integer."
    ops = arguments["ops"]
    if type(ops) is not list:
        return None, "Argument 'ops' must be an array."

    op_allowed = {
        "op",
        "ticket_key",
        "model",
        "max_input_tokens",
        "max_output_tokens",
        "max_cached_tokens",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "actual_micro_usd_override",
    }
    for entry in ops:
        if type(entry) is not dict:
            return None, "Each budget op must be a JSON object."
        if set(entry.keys()) - op_allowed:
            return None, "Unexpected field in budget op."
        if type(entry.get("op")) is not str:
            return None, "Each budget op requires string field 'op'."
        for sk in ("ticket_key", "model"):
            if sk in entry and entry[sk] is not None and type(entry[sk]) is not str:
                return None, f"Budget op field '{sk}' must be a string or null."
        for uk in (
            "max_input_tokens",
            "max_output_tokens",
            "max_cached_tokens",
            "input_tokens",
            "output_tokens",
            "cached_tokens",
            "actual_micro_usd_override",
        ):
            if uk in entry and entry[uk] is not None and not _is_u64(entry[uk]):
                return None, f"Budget op field '{uk}' must be an unsigned 64-bit integer or null."

    out: dict[str, Any] = {
        "cap_micro_usd": arguments["cap_micro_usd"],
        "max_steps": arguments["max_steps"],
        "ops": ops,
    }
    if "auto_release_open" in arguments:
        if type(arguments["auto_release_open"]) is not bool:
            return None, "Argument 'auto_release_open' must be a boolean."
        out["auto_release_open"] = arguments["auto_release_open"]
    if "pricing" in arguments:
        pricing = arguments["pricing"]
        if type(pricing) is not list:
            return None, "Argument 'pricing' must be an array."
        price_keys = {
            "model",
            "input_per_1m_micro_usd",
            "output_per_1m_micro_usd",
            "cached_input_per_1m_micro_usd",
        }
        for item in pricing:
            if type(item) is not dict or set(item.keys()) != price_keys:
                return None, "Each pricing entry must contain exact ModelPrice fields."
            if type(item["model"]) is not str:
                return None, "ModelPrice 'model' must be a string."
            for pk in (
                "input_per_1m_micro_usd",
                "output_per_1m_micro_usd",
                "cached_input_per_1m_micro_usd",
            ):
                if not _is_u64(item[pk]):
                    return None, f"ModelPrice '{pk}' must be an unsigned 64-bit integer."
        out["pricing"] = pricing
    return out, ""


def _validate_retry_args(arguments: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    allowed = {
        "http_method",
        "idempotency_key_present",
        "failure_kind",
        "http_status",
        "attempt",
        "retry_after_ms",
        "circuit_state",
        "max_attempts",
        "base_backoff_ms",
        "max_backoff_ms",
    }
    if set(arguments.keys()) - allowed:
        return None, "Unexpected argument(s) for retry check."
    required = {
        "http_method",
        "idempotency_key_present",
        "failure_kind",
        "http_status",
        "attempt",
        "retry_after_ms",
        "circuit_state",
    }
    for req in sorted(required):
        if req not in arguments:
            return None, f"Missing required argument '{req}'."
    if type(arguments["http_method"]) is not str:
        return None, "Argument 'http_method' must be a string."
    if type(arguments["idempotency_key_present"]) is not bool:
        return None, "Argument 'idempotency_key_present' must be a boolean."
    if type(arguments["failure_kind"]) is not str:
        return None, "Argument 'failure_kind' must be a string."
    for uk in ("http_status", "attempt", "retry_after_ms"):
        if not _is_u64(arguments[uk]):
            return None, f"Argument '{uk}' must be an unsigned 64-bit integer."
    cs = arguments["circuit_state"]
    cs_keys = {
        "state",
        "consecutive_failures",
        "failure_threshold",
        "half_open_successes",
        "half_open_target",
        "open_elapsed_ms",
        "open_cooldown_ms",
    }
    if type(cs) is not dict or set(cs.keys()) != cs_keys:
        return None, "Argument 'circuit_state' must contain exact CircuitState fields."
    if type(cs["state"]) is not str:
        return None, "circuit_state.state must be a string."
    for csk in cs_keys - {"state"}:
        if not _is_u64(cs[csk]):
            return None, f"circuit_state.{csk} must be an unsigned 64-bit integer."

    out: dict[str, Any] = {
        "http_method": arguments["http_method"],
        "idempotency_key_present": arguments["idempotency_key_present"],
        "failure_kind": arguments["failure_kind"],
        "http_status": arguments["http_status"],
        "attempt": arguments["attempt"],
        "retry_after_ms": arguments["retry_after_ms"],
        "circuit_state": cs,
    }
    for opt in ("max_attempts", "base_backoff_ms", "max_backoff_ms"):
        if opt in arguments and arguments[opt] is not None:
            if not _is_u64(arguments[opt]):
                return None, f"Argument '{opt}' must be an unsigned 64-bit integer or null."
            out[opt] = arguments[opt]
    return out, ""


def _validate_schema_args(arguments: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    if set(arguments.keys()) != {"schema", "instance"}:
        return None, "meter_validate_schema requires exact arguments 'schema' and 'instance'."
    schema_val = arguments["schema"]
    if type(schema_val) not in (dict, bool):
        return None, "Argument 'schema' must be a JSON object or boolean."
    return {"schema": schema_val, "instance": arguments["instance"]}, ""


def _build_session_payload(tool_name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    if tool_name == "meter_budget_sim":
        body, err = _validate_budget_args(arguments)
        if body is None:
            return None, err
        body["op"] = "budget"
        return body, ""

    if tool_name == "meter_retry_check":
        body, err = _validate_retry_args(arguments)
        if body is None:
            return None, err
        body["op"] = "retry-check"
        return body, ""

    if tool_name == "meter_validate_schema":
        body, err = _validate_schema_args(arguments)
        if body is None:
            return None, err
        body["op"] = "validate-schema"
        return body, ""

    if tool_name == "meter_gate":
        allowed = {"budget", "retry", "schema"}
        if set(arguments.keys()) - allowed:
            return None, "Unexpected argument(s) for meter_gate."
        payload: dict[str, Any] = {"op": "gate", "budget": None, "retry": None, "schema": None}
        has_any = False
        if arguments.get("budget") is not None:
            if type(arguments["budget"]) is not dict:
                return None, "Gate 'budget' must be an object or null."
            b_body, b_err = _validate_budget_args(arguments["budget"])
            if b_body is None:
                return None, b_err
            payload["budget"] = b_body
            has_any = True
        if arguments.get("retry") is not None:
            if type(arguments["retry"]) is not dict:
                return None, "Gate 'retry' must be an object or null."
            r_body, r_err = _validate_retry_args(arguments["retry"])
            if r_body is None:
                return None, r_err
            payload["retry"] = r_body
            has_any = True
        if arguments.get("schema") is not None:
            if type(arguments["schema"]) is not dict:
                return None, "Gate 'schema' must be an object or null."
            s_body, s_err = _validate_schema_args(arguments["schema"])
            if s_body is None:
                return None, s_err
            payload["schema"] = s_body
            has_any = True
        if not has_any:
            return None, "meter_gate requires at least one non-null section (budget, retry, or schema)."
        return payload, ""

    return None, "Unknown tool requested."


def _handle_tools_call(
    params: Any,
    limiter: SlidingWindowRateLimiter,
    client: BloodSessionClient,
) -> dict[str, Any]:
    if not limiter.allow():
        return _tool_error("Rate limit exceeded; retry later.")

    if type(params) is not dict:
        return _tool_error("Invalid tool call parameters.")

    tool_name = params.get("name")
    if type(tool_name) is not str or tool_name not in TOOL_NAMES:
        return _tool_error("Unknown tool requested.")

    arguments = params.get("arguments")
    if type(arguments) is not dict:
        return _tool_error("Tool arguments must be a JSON object.")

    payload, arg_err = _build_session_payload(tool_name, arguments)
    if payload is None:
        return _tool_error(arg_err)

    try:
        resp = client.request(payload)
    except SessionBackendError as exc:
        return _tool_error(str(exc))

    exit_code = resp.get("exit_code")
    if exit_code in (0, 1):
        return _tool_success(resp)

    err_msg = resp.get("error", "Validation failed.")
    return _tool_error(sanitize_error_text(err_msg))


def _is_valid_rpc_id(val: Any) -> bool:
    return val is None or type(val) in (str, int)


def handle_request(
    req: Any,
    limiter: SlidingWindowRateLimiter,
    client: BloodSessionClient,
) -> dict[str, Any] | None:
    if type(req) is not dict:
        return _rpc_error(None, -32600, "Invalid Request: expected JSON object.")

    has_id = "id" in req
    req_id = req.get("id")
    if has_id and not _is_valid_rpc_id(req_id):
        return _rpc_error(None, -32600, "Invalid Request: invalid id.")

    if req.get("jsonrpc") != "2.0":
        return _rpc_error(req_id if has_id else None, -32600, "Invalid Request: jsonrpc must be '2.0'.")

    method = req.get("method")
    if type(method) is not str:
        return _rpc_error(req_id if has_id else None, -32600, "Invalid Request: method must be string.")

    if method == "notifications/initialized":
        if has_id and req_id is not None:
            return _rpc_result(req_id, {})
        return None

    if not has_id:
        return None

    if method == "initialize":
        params = req.get("params")
        client_proto = None
        if type(params) is dict:
            pv = params.get("protocolVersion")
            if type(pv) is str and pv in SUPPORTED_PROTOCOL_VERSIONS:
                client_proto = pv
        proto = client_proto or DEFAULT_PROTOCOL_VERSION
        return _rpc_result(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )

    if method == "ping":
        return _rpc_result(req_id, {})

    if method == "tools/list":
        return _rpc_result(req_id, {"tools": TOOLS})

    if method == "tools/call":
        result = _handle_tools_call(req.get("params"), limiter, client)
        return _rpc_result(req_id, result)

    return _rpc_error(req_id, -32601, "Method not found.")


def main() -> int:
    limiter = SlidingWindowRateLimiter(RATE_LIMIT_MAX_CALLS, RATE_LIMIT_WINDOW_SEC)
    client = BloodSessionClient()
    try:
        while True:
            raw_line, oversized = read_bounded_line(sys.stdin.buffer)
            if raw_line is None:
                break
            if oversized:
                _write_json_rpc(
                    _rpc_error(None, -32600, "Invalid Request: line exceeds 1 MiB limit.")
                )
                continue
            if not raw_line.strip():
                continue

            try:
                req = parse_strict_json_bytes(raw_line)
            except (ValueError, RecursionError):
                _write_json_rpc(_rpc_error(None, -32700, "Parse error: invalid JSON."))
                continue

            try:
                resp = handle_request(req, limiter, client)
            except Exception:
                req_id = req.get("id") if type(req) is dict and _is_valid_rpc_id(req.get("id")) else None
                resp = _rpc_error(req_id, -32603, "Internal error.")

            if resp is not None:
                _write_json_rpc(resp)
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
