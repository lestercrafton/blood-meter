#!/usr/bin/env python3
"""JSON Schema Draft 2020-12 conformance suite (>= 60 canonical cases).

Tests strict Draft 2020-12 semantics across:
  - ./cli/blood-meter (when built)
  - bench/baseline.py
  - bench/baseline.mjs

Supports --baselines-only to test Python & Node baselines before M2 builds ./cli/blood-meter.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BLOOD_BIN = ROOT / "cli" / "blood-meter"
BASELINE_PY = ROOT / "bench" / "baseline.py"
BASELINE_MJS = ROOT / "bench" / "baseline.mjs"


@dataclass(frozen=True)
class ConformanceCase:
    case_id: str
    category: str
    description: str
    raw_payload: str
    expected_exit: int  # 0 = valid, 1 = invalid instance, 2 = schema/json/cycle error


def make_case(case_id: str, category: str, description: str, schema: Any, instance: Any, expected_exit: int) -> ConformanceCase:
    payload = json.dumps({"op": "validate-schema", "schema": schema, "instance": instance}, separators=(",", ":"), ensure_ascii=False)
    return ConformanceCase(case_id, category, description, payload, expected_exit)


def make_raw_case(case_id: str, category: str, description: str, raw_inner_json: str, expected_exit: int) -> ConformanceCase:
    # Wrap validate-schema fields into a SessionRequest envelope without re-parsing raw_inner_json
    stripped = raw_inner_json.strip()
    assert stripped.startswith("{") and stripped.endswith("}")
    raw_payload = '{"op":"validate-schema",' + stripped[1:]
    return ConformanceCase(case_id, category, description, raw_payload, expected_exit)


def build_cases() -> list[ConformanceCase]:
    cases: list[ConformanceCase] = []

    # 1. Boolean schemas (2)
    cases.append(make_case("bool_true", "boolean_schema", "boolean schema true accepts any value", True, {"a": 1}, 0))
    cases.append(make_case("bool_false", "boolean_schema", "boolean schema false rejects any value", False, 42, 1))

    # 2. Type & integer/float/bool separation (12)
    cases.append(make_case("type_int_plain", "type", "integer accepts plain integer", {"type": "integer"}, 42, 0))
    cases.append(make_case("type_int_1_0", "type", "Draft 2020-12: 1.0 is an integer", {"type": "integer"}, 1.0, 0))
    cases.append(make_raw_case("type_int_neg_zero", "type", "Draft 2020-12: -0.0 is an integer", '{"schema":{"type":"integer"},"instance":-0.0}', 0))
    cases.append(make_raw_case("type_int_1e20", "type", "Draft 2020-12: 1e20 is an integer", '{"schema":{"type":"integer"},"instance":1e20}', 0))
    cases.append(make_raw_case("type_int_1_5e1", "type", "Draft 2020-12: 1.5e1 == 15 is an integer", '{"schema":{"type":"integer"},"instance":1.5e1}', 0))
    cases.append(make_case("type_int_rejects_1_5", "type", "integer rejects 1.5", {"type": "integer"}, 1.5, 1))
    cases.append(make_raw_case("type_int_rejects_1e_1", "type", "integer rejects 1e-1", '{"schema":{"type":"integer"},"instance":1e-1}', 1))
    cases.append(make_case("type_int_rejects_false", "type", "false is boolean, NOT integer", {"type": "integer"}, False, 1))
    cases.append(make_case("type_num_rejects_true", "type", "true is boolean, NOT number", {"type": "number"}, True, 1))
    cases.append(make_case("type_bool_rejects_0", "type", "0 is integer/number, NOT boolean", {"type": "boolean"}, 0, 1))
    cases.append(make_case("type_union_accepts_null", "type", "union type [string, null] accepts null", {"type": ["string", "null"]}, None, 0))
    cases.append(make_case("type_union_rejects_bool", "type", "union type [string, integer] rejects false", {"type": ["string", "integer"]}, False, 1))

    # 3. enum & const canonical equality
    cases.append(make_case("enum_empty", "enum_const", "empty enum never matches", {"enum": []}, None, 1))
    cases.append(make_case("enum_empty_not", "enum_const", "not of empty enum matches", {"not": {"enum": []}}, [], 0))
    cases.append(make_case("enum_not_array", "fail_closed", "enum requires an array", {"enum": {}}, {}, 2))
    cases.append(make_case("enum_canonical_num", "enum_const", "enum [1] matches 1.0 canonically", {"enum": [1, "ok"]}, 1.0, 0))
    cases.append(make_case("enum_bool_zero_sep", "enum_const", "enum [0] rejects false", {"enum": [0]}, False, 1))
    cases.append(make_case("enum_obj_key_order", "enum_const", "enum object matches regardless of key order", {"enum": [{"a": 1, "b": 2}]}, {"b": 2, "a": 1}, 0))
    cases.append(make_raw_case("const_neg_zero_eq", "enum_const", "const 0 matches -0.0", '{"schema":{"const":0},"instance":-0.0}', 0))
    cases.append(make_case("const_false_ne_0", "enum_const", "const false rejects 0", {"const": False}, 0, 1))
    cases.append(make_case("const_str_ne_num", "enum_const", "const '1' rejects 1", {"const": "1"}, 1, 1))

    # 4. Object keywords (8)
    cases.append(make_case("obj_required_pass", "object", "required passes when all present", {"type": "object", "required": ["a", "b"]}, {"a": 1, "b": 2, "c": 3}, 0))
    cases.append(make_case("obj_required_fail", "object", "required fails when missing key", {"type": "object", "required": ["a", "b"]}, {"a": 1}, 1))
    cases.append(make_case("obj_addl_false_reject", "object", "additionalProperties: false rejects unknown key", {"type": "object", "properties": {"x": {"type": "integer"}}, "additionalProperties": False}, {"x": 1, "y": 2}, 1))
    cases.append(make_case("obj_addl_schema_pass", "object", "additionalProperties subschema validates extra keys", {"type": "object", "properties": {"id": {"type": "string"}}, "additionalProperties": {"type": "integer"}}, {"id": "k1", "a": 10, "b": 20}, 0))
    cases.append(make_case("obj_addl_schema_fail", "object", "additionalProperties subschema rejects bad extra key", {"type": "object", "properties": {"id": {"type": "string"}}, "additionalProperties": {"type": "integer"}}, {"id": "k1", "a": "bad"}, 1))
    cases.append(make_case("obj_min_max_props_pass", "object", "minProperties/maxProperties inclusive pass", {"type": "object", "minProperties": 2, "maxProperties": 3}, {"a": 1, "b": 2}, 0))
    cases.append(make_case("obj_min_props_fail", "object", "minProperties rejects fewer keys", {"type": "object", "minProperties": 2}, {"a": 1}, 1))
    cases.append(make_case("obj_non_obj_ignored", "object", "object keywords ignored for non-object", {"required": ["a"], "minProperties": 2}, "hello", 0))

    # 5. Array keywords: prefixItems, items, minItems, maxItems, uniqueItems (9)
    cases.append(make_case("arr_prefix_items_false_pass", "array", "prefixItems + items:false accepts exact tuple", {"prefixItems": [{"type": "integer"}, {"type": "string"}], "items": False}, [1, "two"], 0))
    cases.append(make_case("arr_prefix_items_false_fail_extra", "array", "prefixItems + items:false rejects extra element", {"prefixItems": [{"type": "integer"}, {"type": "string"}], "items": False}, [1, "two", 3], 1))
    cases.append(make_case("arr_prefix_items_short_pass", "array", "prefixItems allows shorter array when minItems unset", {"prefixItems": [{"type": "integer"}, {"type": "string"}], "items": False}, [1], 0))
    cases.append(make_case("arr_prefix_plus_items_schema", "array", "prefixItems + items subschema validates tail", {"prefixItems": [{"type": "string"}], "items": {"type": "integer"}}, ["head", 1, 2], 0))
    cases.append(make_case("arr_prefix_plus_items_fail_tail", "array", "prefixItems + items subschema rejects bad tail", {"prefixItems": [{"type": "string"}], "items": {"type": "integer"}}, ["head", 1, "bad"], 1))
    cases.append(make_case("arr_min_max_items", "array", "minItems/maxItems bounds check", {"type": "array", "minItems": 2, "maxItems": 3}, [1, 2, 3, 4], 1))
    cases.append(make_raw_case("arr_unique_canonical_1_1_0", "array", "uniqueItems rejects [1, 1.0] canonically", '{"schema":{"uniqueItems":true},"instance":[1,1.0]}', 1))
    cases.append(make_case("arr_unique_0_false_distinct", "array", "uniqueItems treats [0, false] as distinct", {"uniqueItems": True}, [0, False], 0))
    cases.append(make_case("arr_unique_obj_key_order", "array", "uniqueItems detects equal objects in different key order", {"uniqueItems": True}, [{"a": 1, "b": 2}, {"b": 2, "a": 1}], 1))

    # 6. Numeric keywords & decimal precision (9)
    cases.append(make_case("num_bounds_inclusive", "number", "minimum and maximum are inclusive", {"type": "number", "minimum": 0, "maximum": 10}, 10, 0))
    cases.append(make_case("num_excl_min_boundary", "number", "exclusiveMinimum rejects equal value", {"type": "number", "exclusiveMinimum": 0}, 0, 1))
    cases.append(make_case("num_excl_max_boundary", "number", "exclusiveMaximum rejects equal value", {"type": "number", "exclusiveMaximum": 10}, 10, 1))
    cases.append(make_raw_case("num_big_int_precision", "number", "exclusiveMinimum distinguishes 2^53+1 from 2^53", '{"schema":{"type":"integer","exclusiveMinimum":9007199254740992},"instance":9007199254740993}', 0))
    cases.append(make_raw_case("num_multiple_0_0075", "number", "decimal multipleOf: 0.0075 % 0.0001 == 0", '{"schema":{"type":"number","multipleOf":0.0001},"instance":0.0075}', 0))
    cases.append(make_raw_case("num_multiple_0_03_0_01", "number", "decimal multipleOf: 0.03 % 0.01 == 0 (avoids IEEE-754 drift)", '{"schema":{"type":"number","multipleOf":0.01},"instance":0.03}', 0))
    cases.append(make_raw_case("num_multiple_0_035_fail", "number", "decimal multipleOf: 0.035 % 0.01 != 0", '{"schema":{"type":"number","multipleOf":0.01},"instance":0.035}', 1))
    cases.append(make_raw_case("num_multiple_sci_pass", "number", "scientific notation multipleOf: 1.5e2 % 75 == 0", '{"schema":{"multipleOf":75},"instance":1.5e2}', 0))
    cases.append(make_case("num_ignored_for_string", "number", "numeric keywords ignored for non-numbers", {"minimum": 10, "multipleOf": 2}, "abc", 0))

    # 7. String UTF-8 scalar lengths (4)
    cases.append(make_case("str_utf8_emoji_1", "string", "UTF-8 4-byte emoji counts as 1 scalar", {"type": "string", "minLength": 1, "maxLength": 1}, "😀", 0))
    cases.append(make_case("str_utf8_cafe_4", "string", "UTF-8 'café' counts as 4 scalars (5 bytes)", {"type": "string", "minLength": 4, "maxLength": 4}, "café", 0))
    cases.append(make_case("str_utf8_too_long", "string", "UTF-8 multi-char exceeds maxLength", {"type": "string", "maxLength": 2}, "😀😀😀", 1))
    cases.append(make_case("str_ignored_for_int", "string", "string keywords ignored for non-strings", {"minLength": 10}, 5, 0))

    # 8. Combinators & conditionals (10)
    cases.append(make_case("comb_allof_pass", "combinator", "allOf requires all subschemas", {"allOf": [{"type": "integer"}, {"minimum": 5}]}, 7, 0))
    cases.append(make_case("comb_allof_fail", "combinator", "allOf fails if any subschema fails", {"allOf": [{"type": "integer"}, {"minimum": 5}]}, 3, 1))
    cases.append(make_case("comb_anyof_pass", "combinator", "anyOf passes when at least one matches", {"anyOf": [{"type": "string"}, {"type": "integer", "minimum": 10}]}, 15, 0))
    cases.append(make_case("comb_anyof_fail", "combinator", "anyOf fails when none match", {"anyOf": [{"type": "string"}, {"minimum": 10}]}, 5, 1))
    cases.append(make_case("comb_oneof_exact1_pass", "combinator", "oneOf passes when exactly 1 matches", {"oneOf": [{"type": "integer"}, {"minimum": 10}]}, 5, 0))
    cases.append(make_case("comb_oneof_2_matches_fail", "combinator", "oneOf fails when 2 match", {"oneOf": [{"type": "integer"}, {"minimum": 10}]}, 15, 1))
    cases.append(make_case("comb_oneof_0_matches_fail", "combinator", "oneOf fails when 0 match", {"oneOf": [{"type": "integer"}, {"type": "number", "minimum": 10}]}, "x", 1))
    cases.append(make_case("comb_not_pass", "combinator", "not passes when subschema fails", {"not": {"type": "string"}}, 123, 0))
    cases.append(make_case("comb_if_then_else_then", "combinator", "if matches -> then branch enforced", {"if": {"type": "integer"}, "then": {"minimum": 10}, "else": {"minLength": 3}}, 12, 0))
    cases.append(make_case("comb_if_then_else_else_fail", "combinator", "if fails -> else branch fails short string", {"if": {"type": "integer"}, "then": {"minimum": 10}, "else": {"minLength": 3}}, "no", 1))
    cases.append(make_case("comb_then_without_if_ignored", "combinator", "then/else ignored when if is absent", {"then": False, "else": False}, 42, 0))

    # 9. $defs / $ref & JSON Pointer escaping
    for suffix, key, fragment in [
        ("utf8_plus", "café+x", "#/$defs/caf%c3%A9+x"),
        ("quote_percent", 'a"%b', "#/$defs/a%22%25b"),
        ("separators", "a/b~", "#%2F$defs%2fa%7E1b%7e0"),
    ]:
        schema = {"$defs": {key: {"type": "boolean"}}, "$ref": fragment}
        cases.append(make_case(f"ref_{suffix}_valid", "defs_ref", "decoded reference matches", schema, True, 0))
        cases.append(make_case(f"ref_{suffix}_invalid", "defs_ref", "decoded target applies", schema, 1, 1))
    cases.append(make_case(
        "ref_once", "defs_ref", "decode exactly one layer of percent escapes",
        {"$defs": {"%41": True, "A": False}, "$ref": "#/$defs/%2541"}, 0, 0,
    ))
    for suffix, token in [
        ("short", "%A"), ("bad_hex", "%xx"), ("bad_utf8", "%C0%80"),
        ("bad_tilde", "%7E2"), ("surrogate", "%ED%A0%80"),
    ]:
        cases.append(make_case(
            f"ref_{suffix}", "fail_closed", "invalid fragment cannot match a literal key",
            {"$defs": {token: True}, "$ref": "#/$defs/" + token}, 0, 2,
        ))
    cases.append(make_case(
        "ref_no_encoded_hash", "fail_closed", "fragment delimiter must be literal",
        {"$defs": {"a": True}, "$ref": "%23/$defs/a"}, 0, 2,
    ))
    cases.append(make_case(
        "ref_defs_pass", "defs_ref", "$defs/$ref resolves local definition",
        {"$defs": {"pos": {"type": "integer", "minimum": 1}}, "type": "object", "required": ["qty"], "properties": {"qty": {"$ref": "#/$defs/pos"}}},
        {"qty": 5}, 0,
    ))
    cases.append(make_case(
        "ref_defs_sibling_keywords", "defs_ref", "Draft 2020-12: sibling keywords evaluated alongside $ref",
        {"$defs": {"num": {"type": "integer", "minimum": 0}}, "$ref": "#/$defs/num", "maximum": 10},
        15, 1,
    ))
    cases.append(make_case(
        "ref_pointer_escaping", "defs_ref", "JSON pointer ~1 (/) and ~0 (~) unescaping in $ref",
        {"$defs": {"a/b~c": {"type": "string", "minLength": 2}}, "$ref": "#/$defs/a~1b~0c"},
        "ok", 0,
    ))
    cases.append(make_case(
        "ref_nested_defs", "defs_ref", "nested $defs/$ref chain resolves",
        {"$defs": {"outer": {"$defs": {"inner": {"type": "boolean"}}, "$ref": "#/$defs/outer/$defs/inner"}}, "$ref": "#/$defs/outer"},
        True, 0,
    ))
    cases.append(make_case(
        "ref_finite_linked_list", "defs_ref", "recursive $defs/$ref succeeds on finite nested object",
        {"$defs": {"node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/node"}}, "additionalProperties": False}}, "$ref": "#/$defs/node"},
        {"next": {"next": {}}}, 0,
    ))
    cases.append(make_case(
        "ref_root_hash_pass", "defs_ref", "root '#' $ref works in finite array",
        {"anyOf": [{"type": "integer"}, {"type": "array", "items": {"$ref": "#"}}]},
        [1, [2, 3]], 0,
    ))

    # 10. Fail-closed errors (exit code 2): cycles, remote $ref, invalid schema, bad JSON (12)
    cases.append(make_case("err_cycle_direct", "fail_closed", "direct $ref cycle fails closed with exit 2", {"$defs": {"loop": {"$ref": "#/$defs/loop"}}, "$ref": "#/$defs/loop"}, 1, 2))
    cases.append(make_case("err_cycle_under_not", "fail_closed", "cycle under 'not' MUST fail closed (exit 2), never invert to valid", {"$defs": {"loop": {"$ref": "#/$defs/loop"}}, "not": {"$ref": "#/$defs/loop"}}, 1, 2))
    cases.append(make_case("err_remote_ref", "fail_closed", "remote https:// $ref fails closed with exit 2", {"$ref": "https://example.com/schema.json"}, 1, 2))
    cases.append(make_case("err_dynamic_ref", "fail_closed", "$dynamicRef fails closed with exit 2", {"$dynamicRef": "#meta"}, 1, 2))
    cases.append(make_case("err_unresolved_ref", "fail_closed", "unresolved local #/$defs/missing fails closed with exit 2", {"$ref": "#/$defs/missing"}, 1, 2))
    cases.append(make_case("err_bad_type_kw", "fail_closed", "unknown type keyword fails schema compile with exit 2", {"type": "bogus"}, 1, 2))
    cases.append(make_case("err_bad_multiple_of_zero", "fail_closed", "multipleOf: 0 fails schema compile with exit 2", {"multipleOf": 0}, 1, 2))
    cases.append(make_case("err_bad_min_length_str", "fail_closed", "non-integer minLength fails schema compile with exit 2", {"minLength": "3"}, "abc", 2))
    cases.append(make_raw_case("err_dup_key_escape", "fail_closed", "duplicate key via \\u0061 escape rejected with exit 2", '{"schema":{"type":"object"},"instance":{"a":1,"\\u0061":2}}', 2))
    cases.append(make_raw_case("err_nan", "fail_closed", "non-RFC-8259 NaN rejected with exit 2", '{"schema":true,"instance":NaN}', 2))
    cases.append(make_raw_case("err_infinity", "fail_closed", "non-RFC-8259 Infinity rejected with exit 2", '{"schema":true,"instance":Infinity}', 2))
    cases.append(make_raw_case("err_lone_surrogate", "fail_closed", "lone UTF-16 surrogate \\ud800 rejected with exit 2", '{"schema":true,"instance":"\\ud800"}', 2))

    # 11. Synthetic energy-dispatch / compute-metering schema (2)
    dispatch_schema = {
        "$defs": {
            "telemetry": {
                "type": "object",
                "required": ["kw", "soc_pct"],
                "properties": {
                    "kw": {"type": "number", "minimum": -500, "maximum": 500, "multipleOf": 0.25},
                    "soc_pct": {"type": "integer", "minimum": 0, "maximum": 100},
                },
                "additionalProperties": False,
            }
        },
        "type": "object",
        "required": ["site_id", "window_hour", "telemetry"],
        "properties": {
            "site_id": {"type": "string", "minLength": 3, "maxLength": 40},
            "window_hour": {"type": "integer", "minimum": 0, "maximum": 23},
            "telemetry": {"$ref": "#/$defs/telemetry"},
        },
        "additionalProperties": False,
    }
    cases.append(make_case(
        "domain_dispatch_valid", "domain", "synthetic energy-dispatch telemetry payload passes",
        dispatch_schema, {"site_id": "microgrid-east-04", "window_hour": 14.0, "telemetry": {"kw": 125.75, "soc_pct": 82}}, 0,
    ))
    cases.append(make_case(
        "domain_dispatch_bad_kw_step", "domain", "synthetic energy-dispatch rejects non-0.25 kW step",
        dispatch_schema, {"site_id": "microgrid-east-04", "window_hour": 14, "telemetry": {"kw": 125.1, "soc_pct": 82}}, 1,
    ))

    return cases


def run_target_session(cmd: list[str], cases: list[ConformanceCase]) -> list[dict[str, Any]]:
    stdin_blob = "\n".join(c.raw_payload for c in cases) + "\n"
    proc = subprocess.run(
        cmd,
        input=stdin_blob.encode("utf-8"),
        capture_output=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd} exited {proc.returncode}: {proc.stderr.decode('utf-8', 'replace')}")
    lines = proc.stdout.decode("utf-8").splitlines()
    if len(lines) != len(cases):
        raise RuntimeError(f"{cmd} returned {len(lines)} lines for {len(cases)} cases")

    outcomes: list[dict[str, Any]] = []
    for case, line in zip(cases, lines):
        resp = json.loads(line)
        actual_exit = int(resp["exit_code"])
        passed = actual_exit == case.expected_exit
        if passed and actual_exit in (0, 1):
            res = resp["result"]
            expected_valid = actual_exit == 0
            if res.get("valid") is not expected_valid:
                passed = False
            if expected_valid and res.get("error_count") != 0:
                passed = False
            if (not expected_valid) and int(res.get("error_count", 0)) < 1:
                passed = False
        outcomes.append({
            "case_id": case.case_id,
            "category": case.category,
            "expected_exit": case.expected_exit,
            "actual_exit": actual_exit,
            "passed": passed,
            "resp": resp,
        })
    return outcomes


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Draft 2020-12 JSON Schema conformance suite.")
    parser.add_argument("--baselines-only", action="store_true", help="Test only Python and Node baselines (skip ./cli/blood-meter).")
    parser.add_argument("--blood-bin", type=Path, default=DEFAULT_BLOOD_BIN, help="Path to compiled blood-meter binary.")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary.")
    args = parser.parse_args()

    cases = build_cases()
    assert len(cases) >= 60, f"Expected >= 60 conformance cases, got {len(cases)}"

    targets: list[tuple[str, list[str]]] = [
        ("python_baseline", ["python3", "-I", str(BASELINE_PY), "--session"]),
        ("node_baseline", ["node", str(BASELINE_MJS), "--session"]),
    ]
    if not args.baselines_only:
        if not args.blood_bin.is_file():
            sys.stderr.write(f"ERROR: Blood binary not found at {args.blood_bin}. Pass --baselines-only or build cli/blood-meter first.\n")
            return 2
        targets.insert(0, ("blood_meter", [str(args.blood_bin), "--session"]))

    summary: dict[str, Any] = {"total_cases": len(cases), "targets": {}}
    all_ok = True

    for name, cmd in targets:
        outcomes = run_target_session(cmd, cases)
        passed = sum(1 for o in outcomes if o["passed"])
        failed = [o for o in outcomes if not o["passed"]]
        if failed:
            all_ok = False
        summary["targets"][name] = {
            "passed": passed,
            "total": len(outcomes),
            "pass_rate_pct": round(100.0 * passed / len(outcomes), 2),
            "failures": [
                {"case_id": f["case_id"], "expected_exit": f["expected_exit"], "actual_exit": f["actual_exit"], "resp": f["resp"]}
                for f in failed
            ],
        }

    if args.json:
        sys.stdout.write(json.dumps(summary, indent=2) + "\n")
    else:
        print(f"Draft 2020-12 Conformance Suite ({len(cases)} canonical cases):")
        for name, t in summary["targets"].items():
            print(f"  - {name:16s}: {t['passed']}/{t['total']} ({t['pass_rate_pct']:.2f}%)")
            for f in t["failures"]:
                print(f"      FAIL {f['case_id']}: expected exit={f['expected_exit']}, got exit={f['actual_exit']} -> {f['resp']}")

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
