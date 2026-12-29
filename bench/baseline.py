#!/usr/bin/env python3
"""Python 3 stdlib parity baseline for blood-meter (oneshot + --session)."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

SCHEMA_VERSION = "blood-meter/v1"
MAX_INPUT_BYTES = 1_048_576
MAX_JSON_DEPTH = 128
MAX_SCHEMA_DEPTH = 64
MAX_MULTIPLE_OF_DIGITS = 1024
U64_MAX = 0xFFFFFFFFFFFFFFFF

DEFAULT_PRICING: dict[str, tuple[int, int, int]] = {
    "claude-sonnet-4-6": (3_000_000, 15_000_000, 300_000),
    "claude-opus-4-6": (15_000_000, 75_000_000, 1_500_000),
    "claude-haiku-4-5": (800_000, 4_000_000, 80_000),
    "gpt-4o": (2_500_000, 10_000_000, 1_250_000),
    "gpt-4o-mini": (150_000, 600_000, 75_000),
    "dispatch-meter-v1": (500_000, 2_000_000, 100_000),
}

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ALL_METHODS = SAFE_METHODS | UNSAFE_METHODS

INDETERMINATE_TRANSPORT = frozenset({
    "broken_pipe",
    "connection_reset",
    "timeout_after_send",
    "unexpected_eof",
    "unknown_transport",
})
PRESEND_SAFE_TRANSPORT = frozenset({
    "connect_refused",
    "dns_error",
    "tls_handshake_failed",
    "pool_closed_before_send",
})
ALL_FAILURE_KINDS = INDETERMINATE_TRANSPORT | PRESEND_SAFE_TRANSPORT | frozenset({"http_status", "none"})
CIRCUIT_STATES = frozenset({"CLOSED", "OPEN", "HALF_OPEN"})
SCHEMA_TYPES = frozenset({"null", "boolean", "object", "array", "number", "string", "integer"})


class InputError(Exception):
    """Maps to CLI exit code 2 (malformed input / invalid schema / overflow)."""


@dataclass(frozen=True)
class DecimalRepr:
    neg: bool
    digits: str  # ASCII digits with leading & trailing '0' stripped; "" for 0
    exp10: int

    @staticmethod
    def from_lexeme(raw: str) -> "DecimalRepr":
        i = 0
        n = len(raw)
        neg = False
        if i < n and raw[i] == "-":
            neg = True
            i += 1
        int_start = i
        while i < n and "0" <= raw[i] <= "9":
            i += 1
        int_part = raw[int_start:i]
        frac_part = ""
        if i < n and raw[i] == ".":
            i += 1
            frac_start = i
            while i < n and "0" <= raw[i] <= "9":
                i += 1
            frac_part = raw[frac_start:i]
        exp_val = 0
        if i < n and raw[i] in ("e", "E"):
            i += 1
            exp_neg = False
            if i < n and raw[i] in ("+", "-"):
                exp_neg = raw[i] == "-"
                i += 1
            exp_start = i
            while i < n and "0" <= raw[i] <= "9":
                i += 1
            exp_digits = raw[exp_start:i]
            if len(exp_digits) > 12:
                # Clamp huge exponent only if digits are non-zero; handled in arithmetic
                exp_val = int(exp_digits[:12]) * (-1 if exp_neg else 1)
            else:
                exp_val = int(exp_digits) * (-1 if exp_neg else 1)

        combined = int_part + frac_part
        exp10 = exp_val - len(frac_part)
        # Strip leading zeros
        stripped_lead = combined.lstrip("0")
        if not stripped_lead:
            return DecimalRepr(neg=False, digits="", exp10=0)
        # Strip trailing zeros
        stripped = stripped_lead.rstrip("0")
        tz = len(stripped_lead) - len(stripped)
        return DecimalRepr(neg=neg, digits=stripped, exp10=exp10 + tz)

    def is_zero(self) -> bool:
        return self.digits == ""

    def is_integer(self) -> bool:
        return self.digits == "" or self.exp10 >= 0

    def to_int_exact(self) -> int | None:
        if self.digits == "":
            return 0
        if self.exp10 < 0:
            return None
        if self.exp10 > 64:
            return None
        val = int(self.digits + ("0" * self.exp10))
        return -val if self.neg else val


def cmp_decimal(a: DecimalRepr, b: DecimalRepr) -> int:
    if a.digits == "" and b.digits == "":
        return 0
    if a.digits == "":
        return 1 if b.neg else -1
    if b.digits == "":
        return -1 if a.neg else 1
    if a.neg != b.neg:
        return -1 if a.neg else 1
    # Same non-zero sign; compare magnitudes
    mag_a = a.exp10 + len(a.digits)
    mag_b = b.exp10 + len(b.digits)
    if mag_a != mag_b:
        c = -1 if mag_a < mag_b else 1
    else:
        # Compare aligned digit strings
        max_len = max(len(a.digits), len(b.digits))
        da = a.digits.ljust(max_len, "0")
        db = b.digits.ljust(max_len, "0")
        c = -1 if da < db else (1 if da > db else 0)
    return -c if a.neg else c


def is_multiple_of(val: DecimalRepr, div: DecimalRepr) -> bool:
    if div.digits == "" or div.neg:
        raise InputError("multipleOf divisor must be strictly positive")
    if val.digits == "":
        return True
    min_exp = min(val.exp10, div.exp10)
    shift_v = val.exp10 - min_exp
    shift_d = div.exp10 - min_exp
    if len(val.digits) + shift_v > MAX_MULTIPLE_OF_DIGITS or len(div.digits) + shift_d > MAX_MULTIPLE_OF_DIGITS:
        raise InputError("multipleOf precision scale exceeds 1024-digit bound")
    iv = int(val.digits) * (10 ** shift_v)
    idiv = int(div.digits) * (10 ** shift_d)
    return (iv % idiv) == 0


# ---------------------------------------------------------------------------
# Strict RFC 8259 + Lone-Surrogate JSON Parser preserving DecimalRepr numbers
# ---------------------------------------------------------------------------

def _assert_valid_utf8_str(s: str) -> None:
    try:
        s.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InputError("Lone UTF-16 surrogate rejected") from exc


def parse_strict_json_value(raw_str: str) -> Any:
    """Parse strict RFC 8259 JSON, rejecting dup keys, NaN/Inf, lone surrogates, depth > 128."""
    if not isinstance(raw_str, str) or not raw_str.strip():
        raise InputError("Empty JSON input")
    try:
        raw_bytes = raw_str.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InputError("Lone UTF-16 surrogate rejected") from exc
    if len(raw_bytes) > MAX_INPUT_BYTES:
        raise InputError(f"Input exceeds {MAX_INPUT_BYTES} byte limit")

    n = len(raw_str)
    pos = 0

    def skip_ws() -> None:
        nonlocal pos
        while pos < n and raw_str[pos] in (" ", "\t", "\n", "\r"):
            pos += 1

    def parse_str() -> str:
        nonlocal pos
        start = pos
        pos += 1  # skip opening '"'
        while pos < n:
            ch = raw_str[pos]
            if ch == '"':
                pos += 1
                try:
                    s = json.loads(raw_str[start:pos])
                except Exception as exc:
                    raise InputError("Malformed JSON string") from exc
                _assert_valid_utf8_str(s)
                return s
            if ord(ch) < 0x20:
                raise InputError("Unescaped control character in JSON string")
            if ch == "\\":
                pos += 1
                if pos >= n:
                    raise InputError("Unterminated escape sequence")
                esc = raw_str[pos]
                if esc == "u":
                    if pos + 4 >= n:
                        raise InputError("Truncated \\u escape")
                    pos += 5
                else:
                    pos += 1
            else:
                pos += 1
        raise InputError("Unterminated JSON string")

    def parse_num() -> DecimalRepr:
        nonlocal pos
        start = pos
        if raw_str[pos] == "-":
            pos += 1
        if pos >= n:
            raise InputError("Invalid JSON number")
        if raw_str[pos] == "0":
            pos += 1
            if pos < n and "0" <= raw_str[pos] <= "9":
                raise InputError("Leading zero in JSON number")
        elif "1" <= raw_str[pos] <= "9":
            while pos < n and "0" <= raw_str[pos] <= "9":
                pos += 1
        else:
            raise InputError("Invalid JSON number")
        if pos < n and raw_str[pos] == ".":
            pos += 1
            if pos >= n or not ("0" <= raw_str[pos] <= "9"):
                raise InputError("Invalid fractional JSON number")
            while pos < n and "0" <= raw_str[pos] <= "9":
                pos += 1
        if pos < n and raw_str[pos] in ("e", "E"):
            pos += 1
            if pos < n and raw_str[pos] in ("+", "-"):
                pos += 1
            if pos >= n or not ("0" <= raw_str[pos] <= "9"):
                raise InputError("Invalid exponent in JSON number")
            while pos < n and "0" <= raw_str[pos] <= "9":
                pos += 1
        return DecimalRepr.from_lexeme(raw_str[start:pos])

    def parse_val(depth: int) -> Any:
        nonlocal pos
        skip_ws()
        if pos >= n:
            raise InputError("Unexpected end of JSON input")
        ch = raw_str[pos]
        if ch == "{":
            if depth + 1 > MAX_JSON_DEPTH:
                raise InputError(f"JSON nesting depth exceeds {MAX_JSON_DEPTH}")
            pos += 1
            skip_ws()
            obj: dict[str, Any] = {}
            if pos < n and raw_str[pos] == "}":
                pos += 1
                return obj
            while True:
                skip_ws()
                if pos >= n or raw_str[pos] != '"':
                    raise InputError("Expected string key in JSON object")
                key = parse_str()
                if key in obj:
                    raise InputError(f"Duplicate JSON object key rejected: {key}")
                skip_ws()
                if pos >= n or raw_str[pos] != ":":
                    raise InputError("Expected ':' after object key")
                pos += 1
                obj[key] = parse_val(depth + 1)
                skip_ws()
                if pos < n and raw_str[pos] == ",":
                    pos += 1
                    continue
                if pos < n and raw_str[pos] == "}":
                    pos += 1
                    return obj
                raise InputError("Expected ',' or '}' in JSON object")
        if ch == "[":
            if depth + 1 > MAX_JSON_DEPTH:
                raise InputError(f"JSON nesting depth exceeds {MAX_JSON_DEPTH}")
            pos += 1
            skip_ws()
            arr: list[Any] = []
            if pos < n and raw_str[pos] == "]":
                pos += 1
                return arr
            while True:
                arr.append(parse_val(depth + 1))
                skip_ws()
                if pos < n and raw_str[pos] == ",":
                    pos += 1
                    continue
                if pos < n and raw_str[pos] == "]":
                    pos += 1
                    return arr
                raise InputError("Expected ',' or ']' in JSON array")
        if ch == '"':
            return parse_str()
        if ch == "t":
            if raw_str.startswith("true", pos):
                pos += 4
                return True
            raise InputError("Invalid JSON literal")
        if ch == "f":
            if raw_str.startswith("false", pos):
                pos += 5
                return False
            raise InputError("Invalid JSON literal")
        if ch == "n":
            if raw_str.startswith("null", pos):
                pos += 4
                return None
            raise InputError("Invalid JSON literal")
        if ch == "-" or ("0" <= ch <= "9"):
            return parse_num()
        raise InputError(f"Unexpected JSON token at offset {pos}")

    val = parse_val(0)
    skip_ws()
    if pos != n:
        raise InputError(f"Trailing tokens at offset {pos}")
    return val


def expect_obj(v: Any, ctx: str, allowed_keys: frozenset[str], required_keys: frozenset[str] = frozenset()) -> dict[str, Any]:
    if type(v) is not dict:
        raise InputError(f"{ctx} must be a JSON object")
    for k in v:
        if k not in allowed_keys:
            raise InputError(f"Unknown field '{k}' in {ctx}")
    for k in required_keys:
        if k not in v:
            raise InputError(f"Missing required field '{k}' in {ctx}")
    return v


def expect_u64(v: Any, name: str) -> int:
    if type(v) is not DecimalRepr:
        raise InputError(f"{name} must be an unsigned 64-bit integer")
    if v.neg or not v.is_integer():
        raise InputError(f"{name} must be an unsigned 64-bit integer")
    iv = v.to_int_exact()
    if iv is None or iv < 0 or iv > U64_MAX:
        raise InputError(f"{name} exceeds u64 range")
    return iv


def expect_bool(v: Any, name: str) -> bool:
    if type(v) is not bool:
        raise InputError(f"{name} must be a boolean")
    return v


def expect_str(v: Any, name: str, non_empty: bool = False) -> str:
    if type(v) is not str:
        raise InputError(f"{name} must be a string")
    if non_empty and v == "":
        raise InputError(f"{name} must not be empty")
    return v


# ---------------------------------------------------------------------------
# Budget Ledger Engine
# ---------------------------------------------------------------------------

def ceil_div_1m(tokens: int, rate_per_1m: int) -> int:
    if tokens == 0 or rate_per_1m == 0:
        return 0
    cost = (tokens * rate_per_1m + 999_999) // 1_000_000
    if cost > U64_MAX:
        raise InputError("micro-USD cost calculation overflows u64")
    return cost


def checked_add_u64(a: int, b: int, ctx: str) -> int:
    res = a + b
    if res > U64_MAX:
        raise InputError(f"u64 overflow in {ctx}")
    return res


def compute_cost_micro_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    pricing_map: dict[str, tuple[int, int, int]],
) -> int:
    if model not in pricing_map:
        raise InputError(f"Unknown model: {model}")
    in_rate, out_rate, cached_rate = pricing_map[model]
    c_in = ceil_div_1m(input_tokens, in_rate)
    c_out = ceil_div_1m(output_tokens, out_rate)
    c_cached = ceil_div_1m(cached_tokens, cached_rate)
    return checked_add_u64(checked_add_u64(c_in, c_out, "cost_in_out"), c_cached, "cost_total")


BUDGET_REQ_KEYS = frozenset({"cap_micro_usd", "max_steps", "ops", "auto_release_open", "pricing"})
BUDGET_REQ_REQUIRED = frozenset({"cap_micro_usd", "max_steps", "ops"})
PRICE_KEYS = frozenset({"model", "input_per_1m_micro_usd", "output_per_1m_micro_usd", "cached_input_per_1m_micro_usd"})
OP_KEYS = frozenset({
    "op", "ticket_key", "model", "max_input_tokens", "max_output_tokens",
    "max_cached_tokens", "input_tokens", "output_tokens", "cached_tokens",
    "actual_micro_usd_override",
})


def run_budget(raw_req: Any) -> tuple[dict[str, Any], int]:
    req = expect_obj(raw_req, "BudgetSimRequest", BUDGET_REQ_KEYS, BUDGET_REQ_REQUIRED)
    cap_micro_usd = expect_u64(req["cap_micro_usd"], "cap_micro_usd")
    max_steps = expect_u64(req["max_steps"], "max_steps")
    if type(req["ops"]) is not list:
        raise InputError("ops must be a JSON array")
    auto_release_open = False
    if "auto_release_open" in req and req["auto_release_open"] is not None:
        auto_release_open = expect_bool(req["auto_release_open"], "auto_release_open")

    pricing_map = dict(DEFAULT_PRICING)
    if "pricing" in req and req["pricing"] is not None:
        if type(req["pricing"]) is not list:
            raise InputError("pricing must be a JSON array")
        for idx, p_item in enumerate(req["pricing"]):
            po = expect_obj(p_item, f"pricing[{idx}]", PRICE_KEYS, PRICE_KEYS)
            mname = expect_str(po["model"], f"pricing[{idx}].model", non_empty=True)
            r_in = expect_u64(po["input_per_1m_micro_usd"], "input_per_1m_micro_usd")
            r_out = expect_u64(po["output_per_1m_micro_usd"], "output_per_1m_micro_usd")
            r_cached = expect_u64(po["cached_input_per_1m_micro_usd"], "cached_input_per_1m_micro_usd")
            pricing_map[mname] = (r_in, r_out, r_cached)

    # Pre-validate all op schemas so malformed ops always exit 2 cleanly
    parsed_ops: list[dict[str, Any]] = []
    for idx, raw_op in enumerate(req["ops"]):
        op_obj = expect_obj(raw_op, f"ops[{idx}]", OP_KEYS, frozenset({"op"}))
        op_name = expect_str(op_obj["op"], f"ops[{idx}].op", non_empty=True)
        if op_name not in ("reserve", "settle", "release", "charge_direct"):
            raise InputError(f"Unknown budget op: {op_name}")
        tkey: str | None = None
        if "ticket_key" in op_obj and op_obj["ticket_key"] is not None:
            tkey = expect_str(op_obj["ticket_key"], f"ops[{idx}].ticket_key", non_empty=True)
        if op_name in ("reserve", "settle", "release") and tkey is None:
            raise InputError(f"ops[{idx}] ({op_name}) requires ticket_key")
        model: str | None = None
        if "model" in op_obj and op_obj["model"] is not None:
            model = expect_str(op_obj["model"], f"ops[{idx}].model", non_empty=True)
        if op_name in ("reserve", "charge_direct") and model is None:
            raise InputError(f"ops[{idx}] ({op_name}) requires model")

        def opt_u64(k: str) -> int:
            if k in op_obj and op_obj[k] is not None:
                return expect_u64(op_obj[k], f"ops[{idx}].{k}")
            return 0

        override: int | None = None
        if "actual_micro_usd_override" in op_obj and op_obj["actual_micro_usd_override"] is not None:
            override = expect_u64(op_obj["actual_micro_usd_override"], f"ops[{idx}].actual_micro_usd_override")

        parsed_ops.append({
            "op": op_name,
            "ticket_key": tkey,
            "model": model,
            "max_input_tokens": opt_u64("max_input_tokens"),
            "max_output_tokens": opt_u64("max_output_tokens"),
            "max_cached_tokens": opt_u64("max_cached_tokens"),
            "input_tokens": opt_u64("input_tokens"),
            "output_tokens": opt_u64("output_tokens"),
            "cached_tokens": opt_u64("cached_tokens"),
            "actual_micro_usd_override": override,
        })

    reserved_micro_usd = 0
    spent_micro_usd = 0
    remaining_micro_usd = cap_micro_usd
    reserved_steps = 0
    used_steps = 0
    remaining_steps = max_steps
    total_input_tokens = 0
    total_output_tokens = 0
    total_cached_tokens = 0

    # ticket_key -> (model, reserved_micro_usd, step_reserved)
    open_tickets: dict[str, tuple[str, int, int]] = {}
    allowed = True
    denied_reason: str | None = None
    op_results: list[dict[str, Any]] = []

    for idx, op in enumerate(parsed_ops):
        kind = op["op"]
        tkey = op["ticket_key"]
        if kind == "reserve":
            est_cost = compute_cost_micro_usd(
                op["model"], op["max_input_tokens"], op["max_output_tokens"], op["max_cached_tokens"], pricing_map
            )
            if tkey in open_tickets:
                msg = f"duplicate active ticket_key: {tkey}"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": False, "micro_usd": 0, "message": msg})
                break
            if est_cost > remaining_micro_usd:
                msg = f"budget exceeded: need {est_cost} micro_usd, remaining {remaining_micro_usd}"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": False, "micro_usd": est_cost, "message": msg})
                break
            if remaining_steps < 1:
                msg = "step cap exceeded on reserve"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": False, "micro_usd": est_cost, "message": msg})
                break
            remaining_micro_usd -= est_cost
            reserved_micro_usd += est_cost
            remaining_steps -= 1
            reserved_steps += 1
            open_tickets[tkey] = (op["model"], est_cost, 1)
            op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": True, "micro_usd": est_cost, "message": "reserved"})

        elif kind == "settle":
            if tkey not in open_tickets:
                msg = f"missing or already consumed ticket_key: {tkey}"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": False, "micro_usd": 0, "message": msg})
                break
            t_model, t_res, t_steps = open_tickets.pop(tkey)
            new_res = reserved_micro_usd - t_res
            avail = remaining_micro_usd + t_res
            new_res_steps = reserved_steps - t_steps
            avail_steps = remaining_steps + t_steps
            try:
                if op["actual_micro_usd_override"] is not None:
                    actual_cost = op["actual_micro_usd_override"]
                else:
                    actual_cost = compute_cost_micro_usd(
                        t_model, op["input_tokens"], op["output_tokens"], op["cached_tokens"], pricing_map
                    )
            except InputError:
                # Release reservation cleanly to preserve conservation
                reserved_micro_usd = new_res
                remaining_micro_usd = avail
                reserved_steps = new_res_steps
                remaining_steps = avail_steps
                raise
            if actual_cost > avail:
                reserved_micro_usd = new_res
                remaining_micro_usd = avail
                reserved_steps = new_res_steps
                remaining_steps = avail_steps
                msg = f"budget exceeded on settle: actual {actual_cost} > available {avail}"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": False, "micro_usd": actual_cost, "message": msg})
                break
            if avail_steps < 1:
                reserved_micro_usd = new_res
                remaining_micro_usd = avail
                reserved_steps = new_res_steps
                remaining_steps = avail_steps
                msg = "step cap exceeded on settle"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": False, "micro_usd": actual_cost, "message": msg})
                break
            try:
                new_rem = avail - actual_cost
                new_spent = checked_add_u64(spent_micro_usd, actual_cost, "spent_micro_usd")
                new_used_steps = checked_add_u64(used_steps, 1, "used_steps")
                new_rem_steps = avail_steps - 1
                new_in = checked_add_u64(total_input_tokens, op["input_tokens"], "total_input_tokens")
                new_out = checked_add_u64(total_output_tokens, op["output_tokens"], "total_output_tokens")
                new_cached = checked_add_u64(total_cached_tokens, op["cached_tokens"], "total_cached_tokens")
            except InputError:
                reserved_micro_usd = new_res
                remaining_micro_usd = avail
                reserved_steps = new_res_steps
                remaining_steps = avail_steps
                raise
            reserved_micro_usd = new_res
            remaining_micro_usd = new_rem
            spent_micro_usd = new_spent
            reserved_steps = new_res_steps
            used_steps = new_used_steps
            remaining_steps = new_rem_steps
            total_input_tokens = new_in
            total_output_tokens = new_out
            total_cached_tokens = new_cached
            op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": True, "micro_usd": actual_cost, "message": "settled"})

        elif kind == "release":
            if tkey not in open_tickets:
                msg = f"missing or already consumed ticket_key: {tkey}"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": False, "micro_usd": 0, "message": msg})
                break
            _, t_res, t_steps = open_tickets.pop(tkey)
            reserved_micro_usd -= t_res
            remaining_micro_usd += t_res
            reserved_steps -= t_steps
            remaining_steps += t_steps
            op_results.append({"index": idx, "op": kind, "ticket_key": tkey, "ok": True, "micro_usd": t_res, "message": "released"})

        elif kind == "charge_direct":
            if op["actual_micro_usd_override"] is not None:
                actual_cost = op["actual_micro_usd_override"]
            else:
                actual_cost = compute_cost_micro_usd(
                    op["model"], op["input_tokens"], op["output_tokens"], op["cached_tokens"], pricing_map
                )
            if remaining_steps < 1:
                msg = "step cap exceeded on charge_direct"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": None, "ok": False, "micro_usd": actual_cost, "message": msg})
                break
            if actual_cost > remaining_micro_usd:
                msg = f"budget exceeded on charge_direct: need {actual_cost}, remaining {remaining_micro_usd}"
                if allowed:
                    allowed = False
                    denied_reason = msg
                op_results.append({"index": idx, "op": kind, "ticket_key": None, "ok": False, "micro_usd": actual_cost, "message": msg})
                break
            new_rem = remaining_micro_usd - actual_cost
            new_spent = checked_add_u64(spent_micro_usd, actual_cost, "spent_micro_usd")
            new_used_steps = checked_add_u64(used_steps, 1, "used_steps")
            new_rem_steps = remaining_steps - 1
            new_in = checked_add_u64(total_input_tokens, op["input_tokens"], "total_input_tokens")
            new_out = checked_add_u64(total_output_tokens, op["output_tokens"], "total_output_tokens")
            new_cached = checked_add_u64(total_cached_tokens, op["cached_tokens"], "total_cached_tokens")
            remaining_micro_usd = new_rem
            spent_micro_usd = new_spent
            used_steps = new_used_steps
            remaining_steps = new_rem_steps
            total_input_tokens = new_in
            total_output_tokens = new_out
            total_cached_tokens = new_cached
            op_results.append({"index": idx, "op": kind, "ticket_key": None, "ok": True, "micro_usd": actual_cost, "message": "charged"})

    unsettled_tickets = len(open_tickets)
    # Cleanly release any remaining open tickets (linear drain invariant)
    for _, (_, t_res, t_steps) in list(open_tickets.items()):
        reserved_micro_usd -= t_res
        remaining_micro_usd += t_res
        reserved_steps -= t_steps
        remaining_steps += t_steps
    open_tickets.clear()

    if unsettled_tickets > 0 and not auto_release_open and allowed:
        allowed = False
        denied_reason = "unsettled budget tickets remain at end of simulation"

    conservation_ok = (
        reserved_micro_usd + spent_micro_usd + remaining_micro_usd == cap_micro_usd
        and reserved_steps + used_steps + remaining_steps == max_steps
    )
    report = {
        "version": SCHEMA_VERSION,
        "allowed": allowed,
        "cap_micro_usd": cap_micro_usd,
        "reserved_micro_usd": reserved_micro_usd,
        "spent_micro_usd": spent_micro_usd,
        "remaining_micro_usd": remaining_micro_usd,
        "max_steps": max_steps,
        "reserved_steps": reserved_steps,
        "used_steps": used_steps,
        "remaining_steps": remaining_steps,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_cached_tokens": total_cached_tokens,
        "unsettled_tickets": unsettled_tickets,
        "conservation_ok": conservation_ok,
        "denied_reason": denied_reason,
        "op_results": op_results,
    }
    return report, (0 if allowed else 1)


# ---------------------------------------------------------------------------
# #1535 Idempotent-Safe Retry & Circuit-Breaker Engine
# ---------------------------------------------------------------------------

RETRY_KEYS = frozenset({
    "http_method", "idempotency_key_present", "failure_kind", "http_status",
    "attempt", "retry_after_ms", "circuit_state", "max_attempts",
    "base_backoff_ms", "max_backoff_ms",
})
RETRY_REQUIRED = frozenset({
    "http_method", "idempotency_key_present", "failure_kind", "http_status",
    "attempt", "retry_after_ms", "circuit_state",
})
CIRCUIT_KEYS = frozenset({
    "state", "consecutive_failures", "failure_threshold",
    "half_open_successes", "half_open_target",
    "open_elapsed_ms", "open_cooldown_ms",
})


def run_retry_check(raw_req: Any) -> tuple[dict[str, Any], int]:
    req = expect_obj(raw_req, "RetryCheckInput", RETRY_KEYS, RETRY_REQUIRED)
    method = expect_str(req["http_method"], "http_method")
    if method not in ALL_METHODS:
        raise InputError(f"Unknown http_method: {method}")
    idem_key = expect_bool(req["idempotency_key_present"], "idempotency_key_present")
    failure_kind = expect_str(req["failure_kind"], "failure_kind")
    if failure_kind not in ALL_FAILURE_KINDS:
        raise InputError(f"Unknown failure_kind: {failure_kind}")
    http_status = expect_u64(req["http_status"], "http_status")
    if http_status != 0 and (http_status < 100 or http_status > 599):
        raise InputError(f"Invalid http_status: {http_status}")
    attempt = expect_u64(req["attempt"], "attempt")
    if attempt < 1:
        raise InputError("attempt must be >= 1")
    retry_after_ms = expect_u64(req["retry_after_ms"], "retry_after_ms")

    # Pairing checks
    if failure_kind == "http_status":
        if http_status < 100 or http_status > 599:
            raise InputError("failure_kind='http_status' requires 100 <= http_status <= 599")
    elif failure_kind == "none":
        if not (http_status == 0 or (200 <= http_status <= 299)):
            raise InputError("failure_kind='none' requires http_status == 0 or 200..299")
    else:
        if http_status != 0:
            raise InputError("transport failure_kind requires http_status == 0")

    cs_raw = expect_obj(req["circuit_state"], "circuit_state", CIRCUIT_KEYS, CIRCUIT_KEYS)
    c_state = expect_str(cs_raw["state"], "circuit_state.state")
    if c_state not in CIRCUIT_STATES:
        raise InputError(f"Unknown circuit_state.state: {c_state}")
    c_fail = expect_u64(cs_raw["consecutive_failures"], "consecutive_failures")
    c_thresh = expect_u64(cs_raw["failure_threshold"], "failure_threshold")
    if c_thresh < 1:
        raise InputError("failure_threshold must be >= 1")
    c_ho_succ = expect_u64(cs_raw["half_open_successes"], "half_open_successes")
    c_ho_target = expect_u64(cs_raw["half_open_target"], "half_open_target")
    if c_ho_target < 1:
        raise InputError("half_open_target must be >= 1")
    c_elapsed = expect_u64(cs_raw["open_elapsed_ms"], "open_elapsed_ms")
    c_cooldown = expect_u64(cs_raw["open_cooldown_ms"], "open_cooldown_ms")

    max_attempts = 3
    if "max_attempts" in req and req["max_attempts"] is not None:
        max_attempts = expect_u64(req["max_attempts"], "max_attempts")
        if max_attempts < 1:
            raise InputError("max_attempts must be >= 1")
    base_backoff_ms = 250
    if "base_backoff_ms" in req and req["base_backoff_ms"] is not None:
        base_backoff_ms = expect_u64(req["base_backoff_ms"], "base_backoff_ms")
    max_backoff_ms = 30_000
    if "max_backoff_ms" in req and req["max_backoff_ms"] is not None:
        max_backoff_ms = expect_u64(req["max_backoff_ms"], "max_backoff_ms")
    if max_backoff_ms < base_backoff_ms:
        raise InputError("max_backoff_ms must be >= base_backoff_ms")

    idempotent_safe = (method in SAFE_METHODS) or idem_key
    next_cs = {
        "state": c_state,
        "consecutive_failures": c_fail,
        "failure_threshold": c_thresh,
        "half_open_successes": c_ho_succ,
        "half_open_target": c_ho_target,
        "open_elapsed_ms": c_elapsed,
        "open_cooldown_ms": c_cooldown,
    }

    def make_dec(dec: str, reason: str, backoff: int = 0) -> tuple[dict[str, Any], int]:
        allow = dec == "RETRY_WITH_BACKOFF"
        return (
            {
                "version": SCHEMA_VERSION,
                "decision": dec,
                "allow_retry": allow,
                "backoff_ms": backoff if allow else 0,
                "reason": reason,
                "idempotent_safe": idempotent_safe,
                "next_circuit_state": next_cs,
            },
            0 if allow else 1,
        )

    # 3. Success / Preflight path
    if failure_kind == "none":
        if c_state == "CLOSED":
            next_cs["consecutive_failures"] = 0
            return make_dec("ABORT_PERMANENT", "no retry needed: request succeeded or preflight healthy")
        if c_state == "HALF_OPEN":
            new_succ = min(U64_MAX, c_ho_succ + 1)
            if new_succ >= c_ho_target:
                next_cs["state"] = "CLOSED"
                next_cs["consecutive_failures"] = 0
                next_cs["half_open_successes"] = 0
            else:
                next_cs["half_open_successes"] = new_succ
            return make_dec("ABORT_PERMANENT", "half-open probe succeeded")
        # OPEN
        if c_elapsed < c_cooldown:
            return make_dec("CIRCUIT_OPEN", "circuit breaker is OPEN within cooldown window")
        next_cs["state"] = "HALF_OPEN"
        next_cs["consecutive_failures"] = 0
        next_cs["half_open_successes"] = 0
        return make_dec("ABORT_PERMANENT", "circuit cooled down to HALF_OPEN; probe ready")

    # 4. Permanent / Non-Transient HTTP Statuses
    is_permanent_http = (
        failure_kind == "http_status"
        and (
            (100 <= http_status <= 199)
            or (300 <= http_status <= 399)
            or (400 <= http_status <= 499 and http_status not in (408, 429))
            or http_status in (501, 505)
        )
    )
    if is_permanent_http:
        if c_state == "OPEN":
            if c_elapsed < c_cooldown:
                return make_dec("CIRCUIT_OPEN", "circuit breaker is OPEN within cooldown window")
            next_cs["state"] = "HALF_OPEN"
            next_cs["consecutive_failures"] = 0
            next_cs["half_open_successes"] = 0
        return make_dec("ABORT_PERMANENT", f"permanent HTTP status {http_status} is not retryable")

    # Transient failure -> update circuit state
    if c_state == "CLOSED":
        new_fail = min(U64_MAX, c_fail + 1)
        next_cs["consecutive_failures"] = new_fail
        if new_fail >= c_thresh:
            next_cs["state"] = "OPEN"
            next_cs["open_elapsed_ms"] = 0
            next_cs["half_open_successes"] = 0
            return make_dec("CIRCUIT_OPEN", "failure threshold reached; circuit transitioned CLOSED -> OPEN")
    elif c_state == "HALF_OPEN":
        next_cs["state"] = "OPEN"
        next_cs["open_elapsed_ms"] = 0
        next_cs["half_open_successes"] = 0
        next_cs["consecutive_failures"] = c_thresh
        return make_dec("CIRCUIT_OPEN", "half-open probe failed; circuit transitioned HALF_OPEN -> OPEN")
    else:  # OPEN
        if c_elapsed < c_cooldown:
            return make_dec("CIRCUIT_OPEN", "circuit breaker is OPEN within cooldown window")
        next_cs["state"] = "HALF_OPEN"
        next_cs["consecutive_failures"] = 0
        next_cs["half_open_successes"] = 0

    # 5. Idempotency & Attempt Guard
    presend_or_backpressure = (
        failure_kind in PRESEND_SAFE_TRANSPORT
        or (failure_kind == "http_status" and http_status in (429, 503))
    )
    if not presend_or_backpressure and not idempotent_safe:
        return make_dec(
            "DO_NOT_RETRY_UNSAFE",
            f"blocked unsafe retry for {method} on indeterminate failure '{failure_kind}' without idempotency key (#1535)",
        )
    if attempt >= max_attempts:
        return make_dec("ABORT_PERMANENT", f"retry budget exhausted at attempt {attempt}/{max_attempts}")

    shift = min(attempt - 1, 20)
    exp_ms = min(min(U64_MAX, base_backoff_ms * (1 << shift)), max_backoff_ms)
    backoff_ms = min(max(exp_ms, retry_after_ms), max_backoff_ms)
    return make_dec("RETRY_WITH_BACKOFF", f"safe to retry {method} after {backoff_ms}ms deterministic backoff", backoff_ms)


# ---------------------------------------------------------------------------
# Draft 2020-12 JSON Schema Conformance Engine
# ---------------------------------------------------------------------------

def json_type_of(val: Any) -> str:
    if val is None:
        return "null"
    if type(val) is bool:
        return "boolean"
    if type(val) is DecimalRepr:
        return "integer" if val.is_integer() else "number"
    if type(val) is str:
        return "string"
    if type(val) is list:
        return "array"
    if type(val) is dict:
        return "object"
    raise InputError("Unsupported JSON value type")


def json_equal(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if type(a) is bool or type(b) is bool:
        return type(a) is bool and type(b) is bool and a is b
    if type(a) is DecimalRepr or type(b) is DecimalRepr:
        return type(a) is DecimalRepr and type(b) is DecimalRepr and cmp_decimal(a, b) == 0
    if type(a) is str or type(b) is str:
        return type(a) is str and type(b) is str and a == b
    if type(a) is list or type(b) is list:
        if type(a) is not list or type(b) is not list or len(a) != len(b):
            return False
        return all(json_equal(x, y) for x, y in zip(a, b))
    if type(a) is dict or type(b) is dict:
        if type(a) is not dict or type(b) is not dict or len(a) != len(b):
            return False
        for k, va in a.items():
            if k not in b or not json_equal(va, b[k]):
                return False
        return True
    return False


def escape_pointer_seg(seg: str) -> str:
    return seg.replace("~", "~0").replace("/", "~1")


def unescape_pointer_seg(seg: str) -> str:
    # Validate ~ escapes
    i = 0
    out: list[str] = []
    while i < len(seg):
        if seg[i] == "~":
            if i + 1 >= len(seg) or seg[i + 1] not in ("0", "1"):
                raise InputError(f"Invalid JSON Pointer escape in $ref segment: {seg}")
            out.append("~" if seg[i + 1] == "0" else "/")
            i += 2
        else:
            out.append(seg[i])
            i += 1
    return "".join(out)


def expect_schema_nonneg_int(v: Any, kw: str) -> int:
    if type(v) is not DecimalRepr or v.neg or not v.is_integer():
        raise InputError(f"Schema keyword '{kw}' must be a non-negative integer")
    iv = v.to_int_exact()
    if iv is None or iv < 0 or iv > U64_MAX:
        raise InputError(f"Schema keyword '{kw}' integer out of range")
    return iv


@dataclass
class CompiledSchemaNode:
    node_id: int
    raw: bool | dict[str, Any]
    type_set: frozenset[str] | None = None
    enum_vals: list[Any] | None = None
    has_const: bool = False
    const_val: Any = None
    required: list[str] | None = None
    properties: dict[str, int] | None = None
    additional_properties: int | None = None
    min_properties: int | None = None
    max_properties: int | None = None
    prefix_items: list[int] | None = None
    items: int | None = None
    min_items: int | None = None
    max_items: int | None = None
    unique_items: bool | None = None
    minimum: DecimalRepr | None = None
    maximum: DecimalRepr | None = None
    exclusive_minimum: DecimalRepr | None = None
    exclusive_maximum: DecimalRepr | None = None
    multiple_of: DecimalRepr | None = None
    min_length: int | None = None
    max_length: int | None = None
    all_of: list[int] | None = None
    any_of: list[int] | None = None
    one_of: list[int] | None = None
    not_node: int | None = None
    if_node: int | None = None
    then_node: int | None = None
    else_node: int | None = None
    ref_str: str | None = None
    ref_target: int | None = None
    defs: dict[str, int] | None = None


class CompiledSchema:
    def __init__(self, root_raw: Any) -> None:
        self.nodes: list[CompiledSchemaNode] = []
        self.root_id = self._compile_node(root_raw, "")
        self._resolve_refs(self.root_id)

    def _compile_node(self, raw: Any, path: str) -> int:
        if type(raw) is bool:
            nid = len(self.nodes)
            self.nodes.append(CompiledSchemaNode(node_id=nid, raw=raw))
            return nid
        if type(raw) is not dict:
            raise InputError(f"Schema at '{path or '#'}' must be a boolean or object")

        if "$dynamicRef" in raw or "$dynamicAnchor" in raw:
            raise InputError("Unsupported $dynamicRef/$dynamicAnchor rejected fail-closed")

        nid = len(self.nodes)
        node = CompiledSchemaNode(node_id=nid, raw=raw)
        self.nodes.append(node)

        if "$defs" in raw:
            defs_raw = raw["$defs"]
            if type(defs_raw) is not dict:
                raise InputError("$defs must be an object")
            node.defs = {}
            for dk, dv in defs_raw.items():
                node.defs[dk] = self._compile_node(dv, f"{path}/$defs/{escape_pointer_seg(dk)}")

        if "$ref" in raw:
            r = raw["$ref"]
            if type(r) is not str:
                raise InputError("$ref must be a string")
            if not r.startswith("#"):
                raise InputError("Only local $ref fragments are supported")
            if "%" in r:
                if re.search(r"%(?![0-9a-fA-F]{2})", r):
                    raise InputError("Invalid percent escape in $ref")
                try:
                    r = unquote(r, errors="strict")
                except UnicodeDecodeError as exc:
                    raise InputError("Invalid UTF-8 in $ref") from exc
            if r != "#" and not r.startswith("#/"):
                raise InputError(f"Unsupported non-local $ref rejected fail-closed: {r}")
            node.ref_str = r

        if "type" in raw:
            tv = raw["type"]
            if type(tv) is str:
                if tv not in SCHEMA_TYPES:
                    raise InputError(f"Invalid type keyword: {tv}")
                node.type_set = frozenset({tv})
            elif type(tv) is list:
                if not tv:
                    raise InputError("type array must not be empty")
                tset: set[str] = set()
                for elem in tv:
                    if type(elem) is not str or elem not in SCHEMA_TYPES:
                        raise InputError(f"Invalid type array element: {elem}")
                    if elem in tset:
                        raise InputError(f"Duplicate type in type array: {elem}")
                    tset.add(elem)
                node.type_set = frozenset(tset)
            else:
                raise InputError("type must be a string or array of strings")

        if "enum" in raw:
            ev = raw["enum"]
            if type(ev) is not list:
                raise InputError("enum must be an array")
            node.enum_vals = ev

        if "const" in raw:
            node.has_const = True
            node.const_val = raw["const"]

        if "required" in raw:
            rv = raw["required"]
            if type(rv) is not list:
                raise InputError("required must be an array of strings")
            seen_r: set[str] = set()
            for item in rv:
                if type(item) is not str:
                    raise InputError("required elements must be strings")
                if item in seen_r:
                    raise InputError(f"Duplicate required key: {item}")
                seen_r.add(item)
            node.required = rv

        if "properties" in raw:
            pv = raw["properties"]
            if type(pv) is not dict:
                raise InputError("properties must be an object")
            node.properties = {}
            for pk, ps in pv.items():
                node.properties[pk] = self._compile_node(ps, f"{path}/properties/{escape_pointer_seg(pk)}")

        if "additionalProperties" in raw:
            node.additional_properties = self._compile_node(raw["additionalProperties"], f"{path}/additionalProperties")

        if "minProperties" in raw:
            node.min_properties = expect_schema_nonneg_int(raw["minProperties"], "minProperties")
        if "maxProperties" in raw:
            node.max_properties = expect_schema_nonneg_int(raw["maxProperties"], "maxProperties")

        if "prefixItems" in raw:
            piv = raw["prefixItems"]
            if type(piv) is not list or not piv:
                raise InputError("prefixItems must be a non-empty array")
            node.prefix_items = [self._compile_node(sub, f"{path}/prefixItems/{i}") for i, sub in enumerate(piv)]

        if "items" in raw:
            node.items = self._compile_node(raw["items"], f"{path}/items")

        if "minItems" in raw:
            node.min_items = expect_schema_nonneg_int(raw["minItems"], "minItems")
        if "maxItems" in raw:
            node.max_items = expect_schema_nonneg_int(raw["maxItems"], "maxItems")
        if "uniqueItems" in raw:
            if type(raw["uniqueItems"]) is not bool:
                raise InputError("uniqueItems must be a boolean")
            node.unique_items = raw["uniqueItems"]

        for num_kw, attr in [
            ("minimum", "minimum"),
            ("maximum", "maximum"),
            ("exclusiveMinimum", "exclusive_minimum"),
            ("exclusiveMaximum", "exclusive_maximum"),
        ]:
            if num_kw in raw:
                nv = raw[num_kw]
                if type(nv) is not DecimalRepr:
                    raise InputError(f"{num_kw} must be a number")
                setattr(node, attr, nv)

        if "multipleOf" in raw:
            mv = raw["multipleOf"]
            if type(mv) is not DecimalRepr or mv.neg or mv.is_zero():
                raise InputError("multipleOf must be a strictly positive number")
            node.multiple_of = mv

        if "minLength" in raw:
            node.min_length = expect_schema_nonneg_int(raw["minLength"], "minLength")
        if "maxLength" in raw:
            node.max_length = expect_schema_nonneg_int(raw["maxLength"], "maxLength")

        for comb_kw, attr in [("allOf", "all_of"), ("anyOf", "any_of"), ("oneOf", "one_of")]:
            if comb_kw in raw:
                cv = raw[comb_kw]
                if type(cv) is not list or not cv:
                    raise InputError(f"{comb_kw} must be a non-empty array")
                setattr(node, attr, [self._compile_node(sub, f"{path}/{comb_kw}/{i}") for i, sub in enumerate(cv)])

        if "not" in raw:
            node.not_node = self._compile_node(raw["not"], f"{path}/not")
        if "if" in raw:
            node.if_node = self._compile_node(raw["if"], f"{path}/if")
        if "then" in raw:
            node.then_node = self._compile_node(raw["then"], f"{path}/then")
        if "else" in raw:
            node.else_node = self._compile_node(raw["else"], f"{path}/else")

        return nid

    def _resolve_pointer(self, ref_str: str) -> int:
        if ref_str == "#":
            return self.root_id
        if not ref_str.startswith("#/"):
            raise InputError(f"Unsupported $ref rejected fail-closed: {ref_str}")
        segs = [unescape_pointer_seg(s) for s in ref_str[2:].split("/")]
        cur_id = self.root_id
        i = 0
        while i < len(segs):
            node = self.nodes[cur_id]
            seg = segs[i]
            if seg == "$defs":
                if i + 1 >= len(segs) or node.defs is None or segs[i + 1] not in node.defs:
                    raise InputError(f"Unresolved $ref target: {ref_str}")
                cur_id = node.defs[segs[i + 1]]
                i += 2
            elif seg == "properties":
                if i + 1 >= len(segs) or node.properties is None or segs[i + 1] not in node.properties:
                    raise InputError(f"Unresolved $ref target: {ref_str}")
                cur_id = node.properties[segs[i + 1]]
                i += 2
            elif seg == "additionalProperties" and node.additional_properties is not None:
                cur_id = node.additional_properties
                i += 1
            elif seg == "items" and node.items is not None:
                cur_id = node.items
                i += 1
            elif seg == "not" and node.not_node is not None:
                cur_id = node.not_node
                i += 1
            elif seg == "if" and node.if_node is not None:
                cur_id = node.if_node
                i += 1
            elif seg == "then" and node.then_node is not None:
                cur_id = node.then_node
                i += 1
            elif seg == "else" and node.else_node is not None:
                cur_id = node.else_node
                i += 1
            elif seg in ("prefixItems", "allOf", "anyOf", "oneOf"):
                lst = getattr(node, {"prefixItems": "prefix_items", "allOf": "all_of", "anyOf": "any_of", "oneOf": "one_of"}[seg])
                if i + 1 >= len(segs) or lst is None or not segs[i + 1].isdigit():
                    raise InputError(f"Unresolved $ref target: {ref_str}")
                idx = int(segs[i + 1])
                if idx < 0 or idx >= len(lst):
                    raise InputError(f"Unresolved $ref target: {ref_str}")
                cur_id = lst[idx]
                i += 2
            else:
                raise InputError(f"Unresolved $ref target: {ref_str}")
        return cur_id

    def _resolve_refs(self, node_id: int) -> None:
        node = self.nodes[node_id]
        if node.ref_str is not None:
            node.ref_target = self._resolve_pointer(node.ref_str)

    def _resolve_all(self) -> None:
        for node in self.nodes:
            if node.ref_str is not None:
                node.ref_target = self._resolve_pointer(node.ref_str)


def compile_schema(root_raw: Any) -> CompiledSchema:
    cs = CompiledSchema(root_raw)
    cs._resolve_all()
    return cs


def validate_instance(
    cs: CompiledSchema,
    node_id: int,
    inst: Any,
    inst_id: int,
    inst_path: str,
    schema_path: str,
    depth: int,
    active: set[tuple[int, int]],
    errors: list[dict[str, str]],
) -> bool:
    if depth > MAX_SCHEMA_DEPTH:
        raise InputError(f"Schema evaluation recursion depth exceeds {MAX_SCHEMA_DEPTH}")
    state_key = (node_id, inst_id)
    if state_key in active:
        raise InputError("Cyclic $ref evaluation detected")
    active.add(state_key)
    try:
        node = cs.nodes[node_id]
        if type(node.raw) is bool:
            if node.raw:
                return True
            errors.append({
                "instance_path": inst_path or "/",
                "schema_path": schema_path or "#",
                "keyword": "false",
                "message": "boolean schema false rejects all instances",
            })
            return False

        ok = True

        def add_err(kw: str, msg: str) -> None:
            nonlocal ok
            ok = False
            errors.append({
                "instance_path": inst_path or "/",
                "schema_path": f"{schema_path or '#'}/{kw}",
                "keyword": kw,
                "message": msg,
            })

        # $ref (Draft 2020-12 evaluates sibling keywords too)
        if node.ref_target is not None:
            if not validate_instance(
                cs, node.ref_target, inst, inst_id, inst_path,
                node.ref_str or "#", depth + 1, active, errors,
            ):
                ok = False

        # type
        if node.type_set is not None:
            actual_t = json_type_of(inst)
            matched = actual_t in node.type_set or (actual_t == "integer" and "number" in node.type_set)
            if not matched:
                add_err("type", f"expected type {json.dumps(sorted(node.type_set))}, got {actual_t}")

        # enum
        if node.enum_vals is not None:
            if not any(json_equal(inst, ev) for ev in node.enum_vals):
                add_err("enum", "instance does not match any allowed enum value")

        # const
        if node.has_const:
            if not json_equal(inst, node.const_val):
                add_err("const", "instance does not match const value")

        # Numeric keywords
        if type(inst) is DecimalRepr:
            if node.minimum is not None and cmp_decimal(inst, node.minimum) < 0:
                add_err("minimum", "number is less than minimum")
            if node.maximum is not None and cmp_decimal(inst, node.maximum) > 0:
                add_err("maximum", "number exceeds maximum")
            if node.exclusive_minimum is not None and cmp_decimal(inst, node.exclusive_minimum) <= 0:
                add_err("exclusiveMinimum", "number must be strictly greater than exclusiveMinimum")
            if node.exclusive_maximum is not None and cmp_decimal(inst, node.exclusive_maximum) >= 0:
                add_err("exclusiveMaximum", "number must be strictly less than exclusiveMaximum")
            if node.multiple_of is not None and not is_multiple_of(inst, node.multiple_of):
                add_err("multipleOf", "number is not a multiple of multipleOf")

        # String keywords (UTF-8 Unicode scalar count)
        if type(inst) is str:
            slen = len(inst)
            if node.min_length is not None and slen < node.min_length:
                add_err("minLength", f"string length {slen} < minLength {node.min_length}")
            if node.max_length is not None and slen > node.max_length:
                add_err("maxLength", f"string length {slen} > maxLength {node.max_length}")

        # Array keywords
        if type(inst) is list:
            alen = len(inst)
            if node.min_items is not None and alen < node.min_items:
                add_err("minItems", f"array length {alen} < minItems {node.min_items}")
            if node.max_items is not None and alen > node.max_items:
                add_err("maxItems", f"array length {alen} > maxItems {node.max_items}")
            if node.unique_items:
                dup_found = False
                for i in range(alen):
                    j = i + 1
                    while j < alen:
                        if json_equal(inst[i], inst[j]):
                            dup_found = True
                            break
                        j += 1
                    if dup_found:
                        break
                if dup_found:
                    add_err("uniqueItems", "array items are not unique")
            prefix_len = len(node.prefix_items) if node.prefix_items is not None else 0
            if node.prefix_items is not None:
                for idx, sub_id in enumerate(node.prefix_items):
                    if idx >= alen:
                        break
                    child_path = f"{inst_path}/{idx}"
                    if not validate_instance(
                        cs, sub_id, inst[idx], id(inst[idx]), child_path,
                        f"{schema_path or '#'}/prefixItems/{idx}", depth + 1, active, errors,
                    ):
                        ok = False
            if node.items is not None:
                for idx in range(prefix_len, alen):
                    child_path = f"{inst_path}/{idx}"
                    if not validate_instance(
                        cs, node.items, inst[idx], id(inst[idx]), child_path,
                        f"{schema_path or '#'}/items", depth + 1, active, errors,
                    ):
                        ok = False

        # Object keywords
        if type(inst) is dict:
            olen = len(inst)
            if node.min_properties is not None and olen < node.min_properties:
                add_err("minProperties", f"object has {olen} properties < minProperties {node.min_properties}")
            if node.max_properties is not None and olen > node.max_properties:
                add_err("maxProperties", f"object has {olen} properties > maxProperties {node.max_properties}")
            if node.required is not None:
                for rk in node.required:
                    if rk not in inst:
                        add_err("required", f"missing required property '{rk}'")
            if node.properties is not None:
                for pk, sub_id in node.properties.items():
                    if pk in inst:
                        child_path = f"{inst_path}/{escape_pointer_seg(pk)}"
                        if not validate_instance(
                            cs, sub_id, inst[pk], id(inst[pk]), child_path,
                            f"{schema_path or '#'}/properties/{escape_pointer_seg(pk)}", depth + 1, active, errors,
                        ):
                            ok = False
            if node.additional_properties is not None:
                known_props = node.properties or {}
                for k, v in inst.items():
                    if k not in known_props:
                        child_path = f"{inst_path}/{escape_pointer_seg(k)}"
                        if not validate_instance(
                            cs, node.additional_properties, v, id(v), child_path,
                            f"{schema_path or '#'}/additionalProperties", depth + 1, active, errors,
                        ):
                            ok = False

        # Combinators with isolated error tracking
        if node.all_of is not None:
            for idx, sub_id in enumerate(node.all_of):
                if not validate_instance(
                    cs, sub_id, inst, inst_id, inst_path,
                    f"{schema_path or '#'}/allOf/{idx}", depth + 1, active, errors,
                ):
                    ok = False

        if node.any_of is not None:
            any_matched = False
            for idx, sub_id in enumerate(node.any_of):
                branch_errs: list[dict[str, str]] = []
                if validate_instance(
                    cs, sub_id, inst, inst_id, inst_path,
                    f"{schema_path or '#'}/anyOf/{idx}", depth + 1, active, branch_errs,
                ):
                    any_matched = True
                    break
            if not any_matched:
                add_err("anyOf", "instance did not match any schema in anyOf")

        if node.one_of is not None:
            match_count = 0
            for idx, sub_id in enumerate(node.one_of):
                branch_errs = []
                if validate_instance(
                    cs, sub_id, inst, inst_id, inst_path,
                    f"{schema_path or '#'}/oneOf/{idx}", depth + 1, active, branch_errs,
                ):
                    match_count += 1
            if match_count != 1:
                add_err("oneOf", f"expected exactly 1 matching schema in oneOf, matched {match_count}")

        if node.not_node is not None:
            not_errs: list[dict[str, str]] = []
            if validate_instance(
                cs, node.not_node, inst, inst_id, inst_path,
                f"{schema_path or '#'}/not", depth + 1, active, not_errs,
            ):
                add_err("not", "instance matched forbidden schema under 'not'")

        if node.if_node is not None:
            if_errs: list[dict[str, str]] = []
            if_ok = validate_instance(
                cs, node.if_node, inst, inst_id, inst_path,
                f"{schema_path or '#'}/if", depth + 1, active, if_errs,
            )
            if if_ok and node.then_node is not None:
                if not validate_instance(
                    cs, node.then_node, inst, inst_id, inst_path,
                    f"{schema_path or '#'}/then", depth + 1, active, errors,
                ):
                    ok = False
            elif (not if_ok) and node.else_node is not None:
                if not validate_instance(
                    cs, node.else_node, inst, inst_id, inst_path,
                    f"{schema_path or '#'}/else", depth + 1, active, errors,
                ):
                    ok = False

        return ok
    finally:
        active.discard(state_key)


VALIDATE_KEYS = frozenset({"schema", "instance"})


def run_validate_schema(raw_req: Any) -> tuple[dict[str, Any], int]:
    req = expect_obj(raw_req, "ValidateSchemaRequest", VALIDATE_KEYS, VALIDATE_KEYS)
    cs = compile_schema(req["schema"])
    errors: list[dict[str, str]] = []
    valid = validate_instance(cs, cs.root_id, req["instance"], id(req["instance"]), "", "#", 0, set(), errors)
    report = {
        "version": SCHEMA_VERSION,
        "valid": valid,
        "error_count": len(errors),
        "errors": errors,
    }
    return report, (0 if valid else 1)


# ---------------------------------------------------------------------------
# Combined Gate
# ---------------------------------------------------------------------------

GATE_KEYS = frozenset({"budget", "retry", "schema"})


def run_gate(raw_req: Any) -> tuple[dict[str, Any], int]:
    req = expect_obj(raw_req, "GateRequest", GATE_KEYS)
    b_raw = req.get("budget")
    r_raw = req.get("retry")
    s_raw = req.get("schema")
    if b_raw is None and r_raw is None and s_raw is None:
        raise InputError("GateRequest requires at least one non-null section (budget, retry, or schema)")

    reasons: list[str] = []

    budget_report = None
    budget_passed = True
    if b_raw is not None:
        budget_report, _ = run_budget(b_raw)
        budget_passed = bool(budget_report["allowed"])
        if not budget_passed and budget_report.get("denied_reason"):
            reasons.append(f"budget: {budget_report['denied_reason']}")

    retry_decision = None
    retry_passed = True
    if r_raw is not None:
        retry_decision, _ = run_retry_check(r_raw)
        fk = r_raw.get("failure_kind")
        hs = r_raw.get("http_status")
        hs_int = hs.to_int_exact() if type(hs) is DecimalRepr else -1
        if fk == "none" and hs_int == 0:
            retry_passed = retry_decision["next_circuit_state"]["state"] != "OPEN"
        else:
            retry_passed = bool(retry_decision["allow_retry"])
        if not retry_passed:
            reasons.append(f"retry: {retry_decision['reason']}")

    schema_report = None
    schema_passed = True
    if s_raw is not None:
        schema_report, _ = run_validate_schema(s_raw)
        schema_passed = bool(schema_report["valid"])
        if not schema_passed:
            reasons.append(f"schema: {schema_report['error_count']} validation error(s)")

    passed = budget_passed and retry_passed and schema_passed
    report = {
        "version": SCHEMA_VERSION,
        "passed": passed,
        "budget_passed": budget_passed,
        "retry_passed": retry_passed,
        "schema_passed": schema_passed,
        "budget_report": budget_report,
        "retry_decision": retry_decision,
        "schema_report": schema_report,
        "reasons": reasons,
    }
    return report, (0 if passed else 1)


# ---------------------------------------------------------------------------
# Session & CLI Entrypoint
# ---------------------------------------------------------------------------

def dispatch_session_request(raw_req: Any) -> tuple[dict[str, Any], int, Any]:
    if type(raw_req) is not dict:
        raise InputError("SessionRequest must be a JSON object")
    if "op" not in raw_req:
        raise InputError("SessionRequest missing required field 'op'")
    op = expect_str(raw_req["op"], "op")
    req_id = raw_req.get("id")
    if req_id is not None:
        if type(req_id) is str:
            pass
        elif type(req_id) is DecimalRepr and req_id.is_integer():
            iv = req_id.to_int_exact()
            if iv is None:
                raise InputError("SessionRequest.id integer out of range")
            req_id = iv
        else:
            raise InputError("SessionRequest.id must be string, integer, or null")

    inner = {k: v for k, v in raw_req.items() if k not in ("op", "id")}
    if op == "budget":
        res, code = run_budget(inner)
    elif op == "retry-check":
        res, code = run_retry_check(inner)
    elif op == "validate-schema":
        res, code = run_validate_schema(inner)
    elif op == "gate":
        res, code = run_gate(inner)
    else:
        raise InputError(f"Unknown session op: {op}")
    return res, code, req_id


def run_oneshot(subcmd: str | None) -> int:
    raw_bytes = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(raw_bytes) > MAX_INPUT_BYTES:
        err = {"ok": False, "exit_code": 2, "error": f"input exceeds {MAX_INPUT_BYTES} byte limit"}
        sys.stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
        return 2
    try:
        raw_str = raw_bytes.decode("utf-8")
        val = parse_strict_json_value(raw_str)
        if subcmd is None:
            res, code, _ = dispatch_session_request(val)
        elif subcmd == "budget":
            res, code = run_budget(val)
        elif subcmd == "retry-check":
            res, code = run_retry_check(val)
        elif subcmd == "validate-schema":
            res, code = run_validate_schema(val)
        elif subcmd == "gate":
            res, code = run_gate(val)
        else:
            raise InputError(f"Unknown subcommand: {subcmd}")
        sys.stdout.write(json.dumps(res, separators=(",", ":")) + "\n")
        return code
    except UnicodeDecodeError:
        err = {"ok": False, "exit_code": 2, "error": "invalid UTF-8 input"}
        sys.stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
        return 2
    except InputError as exc:
        err = {"ok": False, "exit_code": 2, "error": str(exc)}
        sys.stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
        return 2


def run_session() -> int:
    while True:
        raw_line = sys.stdin.buffer.readline(MAX_INPUT_BYTES + 2)
        if not raw_line:
            break
        # Strip trailing \r\n or \n
        has_nl = raw_line.endswith(b"\n")
        line_bytes = raw_line[:-1] if has_nl else raw_line
        if line_bytes.endswith(b"\r"):
            line_bytes = line_bytes[:-1]
        if len(line_bytes) > MAX_INPUT_BYTES:
            if not has_nl:
                # Drain until newline or EOF without buffering
                while True:
                    chunk = sys.stdin.buffer.read(65536)
                    if not chunk or b"\n" in chunk:
                        break
            resp = {"ok": False, "exit_code": 2, "error": f"session line exceeds {MAX_INPUT_BYTES} byte limit"}
            sys.stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
            sys.stdout.flush()
            continue
        try:
            line_str = line_bytes.decode("utf-8")
            val = parse_strict_json_value(line_str)
            res, code, req_id = dispatch_session_request(val)
            env: dict[str, Any] = {"ok": code == 0, "exit_code": code, "result": res}
            if req_id is not None:
                env["id"] = req_id
        except UnicodeDecodeError:
            env = {"ok": False, "exit_code": 2, "error": "invalid UTF-8 input"}
        except InputError as exc:
            env = {"ok": False, "exit_code": 2, "error": str(exc)}
        sys.stdout.write(json.dumps(env, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    return 0


def main() -> int:
    args = sys.argv[1:]
    if len(args) == 1 and args[0] == "--session":
        return run_session()
    if len(args) == 0:
        return run_oneshot(None)
    if len(args) == 1 and args[0] in ("budget", "retry-check", "validate-schema", "gate"):
        return run_oneshot(args[0])
    err = {"ok": False, "exit_code": 2, "error": "usage: baseline.py [--session | budget | retry-check | validate-schema | gate]"}
    sys.stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
