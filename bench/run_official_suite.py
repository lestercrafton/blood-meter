#!/usr/bin/env python3
"""Run the official json-schema-org/JSON-Schema-Test-Suite (Draft 2020-12)
against blood-meter (--session), plus optional real peers: Node ajv (Ajv2020)
and Python jsonschema (Draft202012Validator).

Zero third-party dependencies in this script itself.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BIN = REPO_ROOT / "cli" / "blood-meter"


def is_compatible(compat: str | None, version_under_test: int = 2020) -> bool:
    if not compat:
        return True
    is_valid = True
    for raw in compat.split(","):
        token = raw.strip()
        if token.startswith("<="):
            op, ver = "<=", int(token[2:])
        elif token.startswith("="):
            op, ver = "=", int(token[1:])
        else:
            op, ver = "", int(token)
        if op == "":
            is_valid = version_under_test >= ver
        elif op == "<=":
            is_valid = version_under_test <= ver
        elif op == "=":
            is_valid = version_under_test == ver
        if version_under_test <= ver:
            break
    return is_valid


def file_bucket(filename: str) -> str:
    if filename.startswith("format-"):
        return "format"
    if filename.endswith("-legacy.json"):
        return "legacy"
    return "core"


def load_suite_cases(suite_dir: Path) -> list[dict[str, Any]]:
    tests_dir = suite_dir / "validation" / "tests"
    if not tests_dir.is_dir():
        raise SystemExit(f"Missing {tests_dir}")
    cases: list[dict[str, Any]] = []
    for path in sorted(tests_dir.glob("*.json")):
        bucket = file_bucket(path.name)
        if bucket == "legacy":
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        for tc_idx, tc in enumerate(doc.get("tests", [])):
            if not is_compatible(tc.get("compatibility"), 2020):
                continue
            schema = tc["schema"]
            for t_idx, t in enumerate(tc.get("tests", [])):
                if not is_compatible(t.get("compatibility"), 2020):
                    continue
                cases.append(
                    {
                        "id": f"{path.name}#{tc_idx}.{t_idx}",
                        "file": path.name,
                        "bucket": bucket,
                        "group": tc.get("description", ""),
                        "description": t.get("description", ""),
                        "schema": schema,
                        "external_schemas": tc.get("externalSchemas") or {},
                        "data": t["data"],
                        "expected": bool(t["valid"]),
                    }
                )
    return cases


def run_blood_meter(binary: Path, cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    env = os.environ.copy()
    env["BLOOD_TOOLCHAIN_AUTO"] = "0"
    env["BLOOD_OFFLINE"] = "1"
    proc = subprocess.Popen(
        [str(binary), "--session"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    results: list[dict[str, Any]] = []
    for i, c in enumerate(cases):
        req = {
            "op": "validate-schema",
            "id": i,
            "schema": c["schema"],
            "instance": c["data"],
        }
        if c.get("external_schemas"):
            req["external_schemas"] = c["external_schemas"]
        line = json.dumps(req, separators=(",", ":"), ensure_ascii=False)
        if len(line.encode("utf-8")) > 1_000_000:
            results.append(
                {
                    "status": "UNSUPPORTED_FAIL_CLOSED",
                    "actual": None,
                    "detail": "request_over_1mib",
                }
            )
            continue
        proc.stdin.write(line + "\n")
        proc.stdin.flush()
        raw = proc.stdout.readline()
        if not raw:
            results.append({"status": "CRASH", "actual": None, "detail": "eof"})
            break
        resp = json.loads(raw)
        exit_code = resp.get("exit_code")
        if exit_code in (0, 1) and isinstance(resp.get("result"), dict):
            actual = bool(resp["result"].get("valid"))
            status = "PASS" if actual == c["expected"] else "FAIL"
            detail = ""
            if status == "FAIL":
                errs = resp["result"].get("errors") or []
                detail = errs[0].get("message", "") if errs else f"expected={c['expected']} actual={actual}"
            results.append({"status": status, "actual": actual, "detail": detail})
        else:
            err = resp.get("error") or {}
            msg = err.get("message", str(resp)) if isinstance(err, dict) else str(err)
            results.append(
                {
                    "status": "UNSUPPORTED_FAIL_CLOSED",
                    "actual": None,
                    "detail": msg[:160],
                }
            )
    proc.stdin.close()
    proc.wait(timeout=10)
    return results


def run_ajv(ajv_dir: Path, cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    driver = r"""
const fs = require("fs");
const path = require("path");
const Ajv2020 = require(path.join(process.argv[1], "node_modules", "ajv", "dist", "2020")).default;
const lines = fs.readFileSync(0, "utf8").split("\n").filter(Boolean);
const out = [];
for (const line of lines) {
  const c = JSON.parse(line);
  try {
    const ajv = new Ajv2020({ strict: false, validateFormats: false, allErrors: false });
    if (c.external_schemas && typeof c.external_schemas === "object") {
      for (const [uri, extSchema] of Object.entries(c.external_schemas)) {
        ajv.addSchema(extSchema, uri);
      }
    }
    const validate = ajv.compile(c.schema);
    const actual = Boolean(validate(c.data));
    out.push({ status: actual === c.expected ? "PASS" : "FAIL", actual, detail: actual === c.expected ? "" : `expected=${c.expected} actual=${actual}` });
  } catch (e) {
    out.push({ status: "UNSUPPORTED_FAIL_CLOSED", actual: null, detail: String(e.message || e).slice(0, 160) });
  }
}
process.stdout.write(JSON.stringify(out));
"""
    payload = "\n".join(json.dumps(c, separators=(",", ":")) for c in cases) + "\n"
    proc = subprocess.run(
        ["node", "-e", driver, str(ajv_dir)],
        input=payload,
        text=True,
        capture_output=True,
        timeout=60,
        check=True,
    )
    return json.loads(proc.stdout)


def run_py_jsonschema(py_venv: Path, cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    py_bin = py_venv / "bin" / "python"
    driver = r"""
import json, sys
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
out = []
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    c = json.loads(line)
    try:
        ext = c.get("external_schemas") or {}
        if ext:
            resources = [(uri, Resource.from_contents(schema, default_specification=DRAFT202012)) for uri, schema in ext.items()]
            registry = Registry().with_resources(resources)
            v = Draft202012Validator(c["schema"], registry=registry)
        else:
            v = Draft202012Validator(c["schema"])
        actual = bool(v.is_valid(c["data"]))
        out.append({"status": "PASS" if actual == c["expected"] else "FAIL", "actual": actual, "detail": "" if actual == c["expected"] else f"expected={c['expected']} actual={actual}"})
    except Exception as e:
        out.append({"status": "UNSUPPORTED_FAIL_CLOSED", "actual": None, "detail": str(e)[:160]})
sys.stdout.write(json.dumps(out))
"""
    payload = "\n".join(json.dumps(c, separators=(",", ":")) for c in cases) + "\n"
    proc = subprocess.run(
        [str(py_bin), "-c", driver],
        input=payload,
        text=True,
        capture_output=True,
        timeout=60,
        check=True,
    )
    return json.loads(proc.stdout)


def summarize(name: str, cases: list[dict[str, Any]], results: list[dict[str, Any]], bucket: str) -> dict[str, Any]:
    pass_n = fail_n = unsup_n = crash_n = 0
    by_file: dict[str, dict[str, int]] = {}
    sample_fails: list[dict[str, Any]] = []
    sample_unsup: list[dict[str, Any]] = []
    for c, r in zip(cases, results):
        if c["bucket"] != bucket:
            continue
        f = by_file.setdefault(c["file"], {"pass": 0, "fail": 0, "unsupported": 0, "total": 0})
        f["total"] += 1
        st = r["status"]
        if st == "PASS":
            pass_n += 1
            f["pass"] += 1
        elif st == "FAIL":
            fail_n += 1
            f["fail"] += 1
            if len(sample_fails) < 40:
                sample_fails.append({"id": c["id"], "group": c["group"], "desc": c["description"], "detail": r["detail"]})
        elif st == "UNSUPPORTED_FAIL_CLOSED":
            unsup_n += 1
            f["unsupported"] += 1
            if len(sample_unsup) < 40:
                sample_unsup.append({"id": c["id"], "group": c["group"], "detail": r["detail"]})
        else:
            crash_n += 1
    total = pass_n + fail_n + unsup_n + crash_n
    decided = pass_n + fail_n
    return {
        "runner": name,
        "bucket": bucket,
        "total": total,
        "pass": pass_n,
        "fail": fail_n,
        "unsupported_fail_closed": unsup_n,
        "crash": crash_n,
        "overall_pass_pct": round(100.0 * pass_n / total, 2) if total else 0.0,
        "supported_accuracy_pct": round(100.0 * pass_n / decided, 2) if decided else 0.0,
        "by_file": by_file,
        "sample_fails": sample_fails,
        "sample_unsupported": sample_unsup,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite-dir", type=Path, required=True)
    ap.add_argument("--binary", type=Path, default=DEFAULT_BIN)
    ap.add_argument("--label", default="blood_meter")
    ap.add_argument("--ajv-dir", type=Path, default=None)
    ap.add_argument("--py-venv", type=Path, default=None)
    ap.add_argument("--out-json", type=Path, required=True)
    ap.add_argument("--out-csv", type=Path, required=True)
    args = ap.parse_args()

    cases = load_suite_cases(args.suite_dir)
    suite_sha = subprocess.check_output(
        ["git", "-C", str(args.suite_dir), "rev-parse", "HEAD"], text=True
    ).strip()
    core_count = sum(1 for c in cases if c["bucket"] == "core")
    fmt_count = sum(1 for c in cases if c["bucket"] == "format")
    print(f"Loaded official Draft 2020-12 cases: core={core_count}, format={fmt_count}, sha={suite_sha[:12]}")

    runners: list[tuple[str, list[dict[str, Any]]]] = [
        (args.label, run_blood_meter(args.binary, cases))
    ]
    if args.ajv_dir:
        runners.append(("ajv_2020", run_ajv(args.ajv_dir, cases)))
    if args.py_venv:
        runners.append(("python_jsonschema_2020", run_py_jsonschema(args.py_venv, cases)))

    summaries = []
    for name, res in runners:
        s_core = summarize(name, cases, res, "core")
        summaries.append(s_core)
        print(
            f"[{name}] core: PASS={s_core['pass']}/{s_core['total']} ({s_core['overall_pass_pct']:.2f}%), "
            f"FAIL={s_core['fail']}, UNSUPPORTED_FAIL_CLOSED={s_core['unsupported_fail_closed']}, "
            f"supported_acc={s_core['supported_accuracy_pct']:.2f}%"
        )

    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(
        json.dumps(
            {
                "suite_sha": suite_sha,
                "core_total": core_count,
                "format_total": fmt_count,
                "summaries": summaries,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with args.out_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["runner", "file", "pass", "fail", "unsupported", "total"])
        for s in summaries:
            for fname, counts in sorted(s["by_file"].items()):
                w.writerow([s["runner"], fname, counts["pass"], counts["fail"], counts["unsupported"], counts["total"]])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
