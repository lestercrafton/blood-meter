#!/usr/bin/env python3
"""Black-box acceptance tests for mcp_stdio.py launched via `python3 -I mcp_stdio.py`."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_SCRIPT = REPO_ROOT / "mcp_stdio.py"
MAX_LINE_BYTES = 1_048_576
SENTINEL_ENV_KEY = "BLOOD_METER_TEST_SECRET"
SENTINEL_ENV_VAL = "SENTINEL_SECRET_VALUE_98765"

FORBIDDEN_LEAK_SUBSTRINGS = (
    "/Users/",
    "/private/",
    "/tmp/",
    "/var/",
    "/blood-meter",
    "scratch/blood-meter",
    "mcp_stdio",
    ".py",
    "Traceback",
    'File "',
    "os.environ",
    SENTINEL_ENV_KEY,
    SENTINEL_ENV_VAL,
)
ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:/[^/\s\"']+){2,}")


def assert_no_leaks(text: str, context: str) -> None:
    for forbidden in FORBIDDEN_LEAK_SUBSTRINGS:
        if forbidden in text:
            raise AssertionError(f"Leak ({forbidden!r}) in {context}: {text!r}")
    if ABS_PATH_RE.search(text):
        raise AssertionError(f"Filesystem-like path leaked in {context}: {text!r}")


def check_error_response_safety(resp: dict[str, Any], context: str) -> None:
    if "error" in resp:
        err = resp["error"]
        assert isinstance(err, dict), f"{context}: error must be object"
        msg = err.get("message", "")
        assert isinstance(msg, str) and msg.strip(), f"{context}: empty error.message"
        assert_no_leaks(msg, f"{context} JSON-RPC error.message")
        assert_no_leaks(json.dumps(err), f"{context} JSON-RPC error")
    result = resp.get("result")
    if isinstance(result, dict) and result.get("isError") is True:
        content = result.get("content", [])
        assert isinstance(content, list) and len(content) >= 1, f"{context}: missing error content"
        for item in content:
            assert isinstance(item, dict) and isinstance(item.get("text"), str)
            assert_no_leaks(item["text"], f"{context} isError content")


class McpClient:
    def __init__(self, extra_env: dict[str, str] | None = None) -> None:
        env = os.environ.copy()
        env["BLOOD_TOOLCHAIN_AUTO"] = "0"
        env["BLOOD_OFFLINE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env[SENTINEL_ENV_KEY] = SENTINEL_ENV_VAL
        if extra_env:
            env.update(extra_env)

        self.proc = subprocess.Popen(
            [sys.executable, "-I", str(MCP_SCRIPT)],
            cwd=str(REPO_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )

    def send_raw(self, raw_bytes: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw_bytes)
        self.proc.stdin.flush()

    def send_json(self, obj: dict[str, Any]) -> None:
        line = json.dumps(obj, separators=(",", ":"), ensure_ascii=True).encode("utf-8") + b"\n"
        self.send_raw(line)

    def recv_json(self) -> dict[str, Any]:
        assert self.proc.stdout is not None
        raw = self.proc.stdout.readline()
        if not raw:
            stderr = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
            raise AssertionError(f"Unexpected EOF from mcp_stdio.py (rc={self.proc.poll()}, stderr={stderr!r})")
        resp = json.loads(raw.decode("utf-8"))
        assert isinstance(resp, dict), f"Expected JSON object response, got {type(resp)}"
        check_error_response_safety(resp, "recv_json")
        return resp

    def request(self, obj: dict[str, Any]) -> dict[str, Any]:
        self.send_json(obj)
        return self.recv_json()

    def close(self) -> tuple[int, str]:
        if self.proc.stdin is not None and not self.proc.stdin.closed:
            self.proc.stdin.close()
        stdout_rem = self.proc.stdout.read() if self.proc.stdout is not None else b""
        stderr_rem = self.proc.stderr.read() if self.proc.stderr is not None else b""
        rc = self.proc.wait(timeout=10)
        assert stdout_rem == b"", f"Unexpected trailing stdout bytes after tests: {stdout_rem!r}"
        return rc, stderr_rem.decode("utf-8", errors="replace")


def parse_tool_result(resp: dict[str, Any], expected_id: Any) -> tuple[bool, Any]:
    assert resp.get("jsonrpc") == "2.0"
    assert resp.get("id") == expected_id
    assert "result" in resp, f"Expected result in response, got {resp!r}"
    res = resp["result"]
    assert isinstance(res, dict)
    is_err = bool(res.get("isError"))
    content = res.get("content")
    assert isinstance(content, list) and len(content) == 1
    assert content[0].get("type") == "text"
    text = content[0].get("text")
    assert isinstance(text, str)
    if is_err:
        return True, text
    return False, json.loads(text)


def base_circuit() -> dict[str, Any]:
    return {
        "state": "CLOSED",
        "consecutive_failures": 0,
        "failure_threshold": 3,
        "half_open_successes": 0,
        "half_open_target": 2,
        "open_elapsed_ms": 0,
        "open_cooldown_ms": 5000,
    }


def test_handshake_and_tools_list(client: McpClient) -> None:
    init_resp = client.request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test-mcp", "version": "0.1.0"},
            },
        }
    )
    assert init_resp["id"] == 1
    init_res = init_resp["result"]
    assert init_res["protocolVersion"] == "2025-11-25"
    assert init_res["serverInfo"]["name"] == "blood-meter"
    assert "tools" in init_res["capabilities"]

    client.send_json({"jsonrpc": "2.0", "method": "notifications/initialized"})

    ping_resp = client.request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

    list_resp = client.request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert list_resp["id"] == 3
    tools = list_resp["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    expected_tools = {
        "meter_budget_sim",
        "meter_retry_check",
        "meter_validate_schema",
        "meter_gate",
    }
    assert set(by_name.keys()) == expected_tools

    for name, tool in by_name.items():
        ann = tool.get("annotations")
        assert isinstance(ann, dict), f"{name}: missing annotations"
        assert ann.get("readOnlyHint") is True, f"{name}: readOnlyHint must be True"
        assert ann.get("destructiveHint") is False, f"{name}: destructiveHint must be False"
        assert ann.get("idempotentHint") is True, f"{name}: idempotentHint must be True"
        assert ann.get("openWorldHint") is False, f"{name}: openWorldHint must be False"

        schema = tool["inputSchema"]
        assert schema["type"] == "object", f"{name}: schema type must be object"
        assert schema["additionalProperties"] is False, f"{name}: additionalProperties must be False"
        prop_keys = set(schema["properties"].keys())
        for forbidden_path_param in ("path", "file_path", "dir", "directory", "cwd", "workspace"):
            assert forbidden_path_param not in prop_keys, f"{name}: unexpected path param {forbidden_path_param}"


def test_meter_budget_sim(client: McpClient) -> None:
    is_err, data = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "meter_budget_sim",
                    "arguments": {
                        "cap_micro_usd": 10000,
                        "max_steps": 4,
                        "ops": [
                            {
                                "op": "reserve",
                                "ticket_key": "t1",
                                "model": "dispatch-meter-v1",
                                "max_input_tokens": 1000,
                                "max_output_tokens": 500,
                            },
                            {
                                "op": "settle",
                                "ticket_key": "t1",
                                "input_tokens": 600,
                                "output_tokens": 200,
                            },
                        ],
                    },
                },
            }
        ),
        10,
    )
    assert not is_err
    assert data["ok"] is True and data["exit_code"] == 0
    res = data["result"]
    assert res["version"] == "blood-meter/v1"
    assert res["allowed"] is True
    assert res["conservation_ok"] is True
    assert res["spent_micro_usd"] == 700
    assert res["remaining_micro_usd"] == 9300

    # Budget ceiling exceeded -> exit_code 1, conservation still true
    is_err, data2 = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "meter_budget_sim",
                    "arguments": {
                        "cap_micro_usd": 100,
                        "max_steps": 2,
                        "ops": [
                            {
                                "op": "reserve",
                                "ticket_key": "t2",
                                "model": "claude-opus-4-6",
                                "max_input_tokens": 10000,
                                "max_output_tokens": 1000,
                            }
                        ],
                    },
                },
            }
        ),
        11,
    )
    assert not is_err
    assert data2["ok"] is False and data2["exit_code"] == 1
    assert data2["result"]["conservation_ok"] is True


def test_meter_retry_check_1535(client: McpClient) -> None:
    # PUT + broken_pipe without idempotency key -> DO_NOT_RETRY_UNSAFE (exit_code 1)
    is_err, d_unsafe = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "meter_retry_check",
                    "arguments": {
                        "http_method": "PUT",
                        "idempotency_key_present": False,
                        "failure_kind": "broken_pipe",
                        "http_status": 0,
                        "attempt": 1,
                        "retry_after_ms": 0,
                        "circuit_state": base_circuit(),
                    },
                },
            }
        ),
        12,
    )
    assert not is_err
    assert d_unsafe["ok"] is False and d_unsafe["exit_code"] == 1
    assert d_unsafe["result"]["decision"] == "DO_NOT_RETRY_UNSAFE"
    assert d_unsafe["result"]["allow_retry"] is False

    # PUT + broken_pipe WITH idempotency key -> RETRY_WITH_BACKOFF (exit_code 0)
    is_err, d_safe = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "meter_retry_check",
                    "arguments": {
                        "http_method": "PUT",
                        "idempotency_key_present": True,
                        "failure_kind": "broken_pipe",
                        "http_status": 0,
                        "attempt": 2,
                        "retry_after_ms": 900,
                        "circuit_state": base_circuit(),
                    },
                },
            }
        ),
        13,
    )
    assert not is_err
    assert d_safe["ok"] is True and d_safe["exit_code"] == 0
    assert d_safe["result"]["decision"] == "RETRY_WITH_BACKOFF"
    assert d_safe["result"]["backoff_ms"] == 900


def test_meter_validate_schema(client: McpClient) -> None:
    schema = {
        "$defs": {
            "telemetry": {
                "type": "object",
                "required": ["kw"],
                "properties": {"kw": {"type": "number", "multipleOf": 0.25}},
                "additionalProperties": False,
            }
        },
        "type": "object",
        "required": ["site", "telemetry"],
        "properties": {
            "site": {"type": "string", "minLength": 2, "maxLength": 20},
            "telemetry": {"$ref": "#/$defs/telemetry"},
        },
    }
    is_err, d_ok = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {
                    "name": "meter_validate_schema",
                    "arguments": {"schema": schema, "instance": {"site": "café", "telemetry": {"kw": 12.5}}},
                },
            }
        ),
        14,
    )
    assert not is_err and d_ok["ok"] is True and d_ok["exit_code"] == 0
    assert d_ok["result"]["valid"] is True

    is_err, d_bad = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {
                    "name": "meter_validate_schema",
                    "arguments": {"schema": schema, "instance": {"site": "café", "telemetry": {"kw": 12.1}}},
                },
            }
        ),
        15,
    )
    assert not is_err and d_bad["ok"] is False and d_bad["exit_code"] == 1
    assert d_bad["result"]["valid"] is False
    assert d_bad["result"]["error_count"] >= 1


def test_meter_gate(client: McpClient) -> None:
    is_err, d_pass = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 16,
                "method": "tools/call",
                "params": {
                    "name": "meter_gate",
                    "arguments": {
                        "budget": {
                            "cap_micro_usd": 5000,
                            "max_steps": 2,
                            "ops": [
                                {
                                    "op": "charge_direct",
                                    "model": "dispatch-meter-v1",
                                    "input_tokens": 1000,
                                    "output_tokens": 500,
                                }
                            ],
                        },
                        "retry": {
                            "http_method": "POST",
                            "idempotency_key_present": False,
                            "failure_kind": "none",
                            "http_status": 0,
                            "attempt": 1,
                            "retry_after_ms": 0,
                            "circuit_state": base_circuit(),
                        },
                        "schema": {
                            "schema": {"type": "integer"},
                            "instance": 42.0,
                        },
                    },
                },
            }
        ),
        16,
    )
    assert not is_err and d_pass["ok"] is True and d_pass["exit_code"] == 0
    assert d_pass["result"]["passed"] is True
    assert d_pass["result"]["budget_passed"] is True
    assert d_pass["result"]["retry_passed"] is True
    assert d_pass["result"]["schema_passed"] is True

    # Open circuit blocks gate preflight
    open_cs = base_circuit()
    open_cs["state"] = "OPEN"
    open_cs["open_elapsed_ms"] = 100
    is_err, d_fail = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 17,
                "method": "tools/call",
                "params": {
                    "name": "meter_gate",
                    "arguments": {
                        "retry": {
                            "http_method": "POST",
                            "idempotency_key_present": False,
                            "failure_kind": "none",
                            "http_status": 0,
                            "attempt": 1,
                            "retry_after_ms": 0,
                            "circuit_state": open_cs,
                        }
                    },
                },
            }
        ),
        17,
    )
    assert not is_err and d_fail["ok"] is False and d_fail["exit_code"] == 1
    assert d_fail["result"]["passed"] is False
    assert d_fail["result"]["retry_passed"] is False


def test_strict_json_rejections(client: McpClient) -> None:
    bad_raw_lines = [
        b'{"jsonrpc":"2.0","id":20,"id":21,"method":"ping"}\n',
        b'{"jsonrpc":"2.0","\\u0069d":22,"id":23,"method":"ping"}\n',
        b'{"jsonrpc":"2.0","id":24,"method":"ping","extra":{"\\u0061":1,"a":2}}\n',
        b'{"jsonrpc":"2.0","id":25,"method":"ping","nan":NaN}\n',
        b'{"jsonrpc":"2.0","id":26,"method":"ping","inf":Infinity}\n',
        b'{"jsonrpc":"2.0","id":27,"method":"ping","ninf":-Infinity}\n',
        b'{"jsonrpc":"2.0","id":28,"method":\n',
        b'\xff\xfe{"jsonrpc":"2.0","id":29,"method":"ping"}\n',
        b'{"jsonrpc":"2.0","id":101,"method":"tools/call","params":{"name":"meter_validate_schema","arguments":{"schema":true,"instance":"\\uD800"}}}\n',
        b'{"jsonrpc":"2.0","id":102,"method":"ping","\\uDFFF":1}\n',
        b'{"jsonrpc":"2.0","id":103,"method":"ping","arr":["\\uDC00"]}\n',
    ]
    for idx, line in enumerate(bad_raw_lines):
        client.send_raw(line)
        resp = client.recv_json()
        assert "error" in resp, f"Case {idx}: expected JSON-RPC error, got {resp!r}"
        assert resp["error"]["code"] == -32700, f"Case {idx}: expected -32700, got {resp!r}"

    ping_resp = client.request({"jsonrpc": "2.0", "id": 30, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 30, "result": {}}


def test_oversized_line_and_recovery(client: McpClient) -> None:
    prefix = b'{"jsonrpc":"2.0","id":40,"method":"ping","pad":"'
    suffix = b'"}\n'
    pad_len = (MAX_LINE_BYTES + 256) - len(prefix) - len(suffix)
    oversized = prefix + (b"x" * pad_len) + suffix
    assert len(oversized) > MAX_LINE_BYTES

    client.send_raw(oversized)
    resp = client.recv_json()
    assert "error" in resp, f"Expected JSON-RPC error on oversized line, got {resp!r}"
    assert resp["error"]["code"] == -32600

    ping_resp = client.request({"jsonrpc": "2.0", "id": 41, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 41, "result": {}}


def test_schema_violations_and_errors(client: McpClient) -> None:
    violation_calls = [
        # additionalProperties violation (path smuggling attempt)
        (
            50,
            {
                "name": "meter_validate_schema",
                "arguments": {
                    "schema": True,
                    "instance": 1,
                    "path": "/Users/lestercrafton/.ssh/id_rsa",
                },
            },
        ),
        # missing required key 'ops'
        (
            51,
            {
                "name": "meter_budget_sim",
                "arguments": {"cap_micro_usd": 100, "max_steps": 1},
            },
        ),
        # unknown tool
        (
            52,
            {
                "name": "read_local_file",
                "arguments": {"path": "/etc/passwd"},
            },
        ),
        # all-null gate
        (
            53,
            {
                "name": "meter_gate",
                "arguments": {"budget": None, "retry": None, "schema": None},
            },
        ),
        # backend exit_code == 2 (remote $ref fails closed)
        (
            54,
            {
                "name": "meter_validate_schema",
                "arguments": {
                    "schema": {"$ref": "https://example.com/secret.json"},
                    "instance": {},
                },
            },
        ),
        # bool passed where u64 expected
        (
            55,
            {
                "name": "meter_budget_sim",
                "arguments": {"cap_micro_usd": True, "max_steps": 1, "ops": []},
            },
        ),
    ]

    for req_id, params in violation_calls:
        resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": params,
            }
        )
        is_err, err_text = parse_tool_result(resp, req_id)
        assert is_err is True, f"req_id={req_id}: expected isError=True, got {resp!r}"
        assert_no_leaks(err_text, f"schema violation req_id={req_id}")

    unknown_method = client.request({"jsonrpc": "2.0", "id": 56, "method": "nonexistent/method"})
    assert unknown_method["error"]["code"] == -32601


def test_backend_unavailable_no_path_leak() -> None:
    client = McpClient(extra_env={"BLOOD_METER_BIN": "/Users/lestercrafton/missing/blood-meter"})
    try:
        resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "meter_validate_schema",
                    "arguments": {"schema": True, "instance": 1},
                },
            }
        )
        is_err, err_text = parse_tool_result(resp, 1)
        assert is_err is True
        assert_no_leaks(err_text, "backend unavailable")
    finally:
        rc, stderr = client.close()
        assert rc == 0, f"mcp_stdio exited with {rc}, stderr={stderr!r}"
        assert_no_leaks(stderr, "backend unavailable stderr")


def test_rate_limit_exhaustion() -> None:
    client = McpClient()
    try:
        start = time.monotonic()
        for i in range(60):
            resp = client.request(
                {
                    "jsonrpc": "2.0",
                    "id": 1000 + i,
                    "method": "tools/call",
                    "params": {
                        "name": "meter_validate_schema",
                        "arguments": {"schema": {"type": "integer"}, "instance": i},
                    },
                }
            )
            is_err, data = parse_tool_result(resp, 1000 + i)
            assert not is_err, f"Call {i + 1}/60 unexpectedly failed: {data!r}"
            assert data["result"]["valid"] is True

        elapsed = time.monotonic() - start
        assert elapsed < 9.5, f"60 calls took {elapsed:.2f}s (exceeded 10s sliding window)"

        denied_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 1060,
                "method": "tools/call",
                "params": {
                    "name": "meter_validate_schema",
                    "arguments": {"schema": {"type": "integer"}, "instance": 60},
                },
            }
        )
        is_err, err_text = parse_tool_result(denied_resp, 1060)
        assert is_err is True, f"61st call should be rate-limited, got {denied_resp!r}"
        assert "rate limit" in err_text.lower()
        assert_no_leaks(err_text, "rate limit denial")
    finally:
        rc, stderr = client.close()
        assert rc == 0, f"mcp_stdio exited with {rc}, stderr={stderr!r}"
        assert_no_leaks(stderr, "rate limit stderr")


def test_no_pycache_created() -> None:
    pycache_dirs = list(REPO_ROOT.rglob("__pycache__"))
    pyc_files = list(REPO_ROOT.rglob("*.pyc"))
    assert not pycache_dirs, f"Unexpected __pycache__ directories found: {pycache_dirs}"
    assert not pyc_files, f"Unexpected .pyc files found: {pyc_files}"


def main() -> int:
    tests_passed = 0
    client = McpClient()
    try:
        test_handshake_and_tools_list(client)
        print("[PASS] handshake + tools/list schema invariants & annotations (4 bounded inline tools)")
        tests_passed += 1

        test_meter_budget_sim(client)
        print("[PASS] meter_budget_sim allow (exit_code=0) & ceiling denial (exit_code=1)")
        tests_passed += 1

        test_meter_retry_check_1535(client)
        print("[PASS] meter_retry_check #1535 unsafe PUT block (exit_code=1) & idempotent key allow (exit_code=0)")
        tests_passed += 1

        test_meter_validate_schema(client)
        print("[PASS] meter_validate_schema Draft 2020-12 valid & invalid receipts")
        tests_passed += 1

        test_meter_gate(client)
        print("[PASS] meter_gate combined budget + retry + schema pass & OPEN circuit block")
        tests_passed += 1

        test_strict_json_rejections(client)
        print("[PASS] strict JSON rejections (duplicate keys, \\u0061 vs a, NaN/Infinity/-Infinity, truncated, lone surrogates, non-UTF-8)")
        tests_passed += 1

        test_oversized_line_and_recovery(client)
        print("[PASS] >1 MiB line rejection + subsequent valid line recovery on same stdio stream")
        tests_passed += 1

        test_schema_violations_and_errors(client)
        print("[PASS] schema violations (additionalProperties, missing required, unknown tool, remote $ref) -> isError: true")
        tests_passed += 1
    finally:
        rc, stderr = client.close()
        assert rc == 0, f"mcp_stdio exited with {rc}, stderr={stderr!r}"
        assert_no_leaks(stderr, "main client stderr")

    test_backend_unavailable_no_path_leak()
    print("[PASS] backend error leak check (zero paths, tracebacks, or env vars)")
    tests_passed += 1

    test_rate_limit_exhaustion()
    print("[PASS] sliding-window rate limit (>60 calls / 10s) -> isError: true denial")
    tests_passed += 1

    test_no_pycache_created()
    print("[PASS] zero __pycache__ or *.pyc artifacts in workspace")
    tests_passed += 1

    print(f"\nALL {tests_passed} MCP BLACK-BOX ACCEPTANCE SUITES PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
