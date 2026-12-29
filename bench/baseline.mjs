#!/usr/bin/env node
/**
 * Node.js stdlib parity baseline for blood-meter (oneshot + --session).
 * Implements strict RFC 8259 + lone-surrogate JSON parsing, exact DecimalRepr
 * numbers, u64 BigInt overflow-safe budget accounting, #1535 retry/circuit-breaker
 * engine, and Draft 2020-12 JSON Schema validation.
 */

import fs from "node:fs";

const SCHEMA_VERSION = "blood-meter/v1";
const MAX_INPUT_BYTES = 1048576;
const MAX_JSON_DEPTH = 128;
const MAX_SCHEMA_DEPTH = 64;
const MAX_MULTIPLE_OF_DIGITS = 1024;
const U64_MAX = 0xffffffffffffffffn;

const DEFAULT_PRICING = new Map([
  ["claude-sonnet-4-6", [3000000n, 15000000n, 300000n]],
  ["claude-opus-4-6", [15000000n, 75000000n, 1500000n]],
  ["claude-haiku-4-5", [800000n, 4000000n, 80000n]],
  ["gpt-4o", [2500000n, 10000000n, 1250000n]],
  ["gpt-4o-mini", [150000n, 600000n, 75000n]],
  ["dispatch-meter-v1", [500000n, 2000000n, 100000n]],
]);

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS", "TRACE"]);
const ALL_METHODS = new Set(["GET", "HEAD", "OPTIONS", "TRACE", "POST", "PUT", "PATCH", "DELETE"]);
const INDETERMINATE_TRANSPORT = new Set([
  "broken_pipe",
  "connection_reset",
  "timeout_after_send",
  "unexpected_eof",
  "unknown_transport",
]);
const PRESEND_SAFE_TRANSPORT = new Set([
  "connect_refused",
  "dns_error",
  "tls_handshake_failed",
  "pool_closed_before_send",
]);
const ALL_FAILURE_KINDS = new Set([
  ...INDETERMINATE_TRANSPORT,
  ...PRESEND_SAFE_TRANSPORT,
  "http_status",
  "none",
]);
const CIRCUIT_STATES = new Set(["CLOSED", "OPEN", "HALF_OPEN"]);
const SCHEMA_TYPES = new Set(["null", "boolean", "object", "array", "number", "string", "integer"]);

class InputError extends Error {
  constructor(msg) {
    super(msg);
    this.name = "InputError";
  }
}

class DecimalRepr {
  constructor(neg, digits, exp10) {
    this.neg = neg;
    this.digits = digits;
    this.exp10 = exp10;
  }

  static fromLexeme(raw) {
    let i = 0;
    const n = raw.length;
    let neg = false;
    if (i < n && raw[i] === "-") {
      neg = true;
      i++;
    }
    const intStart = i;
    while (i < n && raw[i] >= "0" && raw[i] <= "9") i++;
    const intPart = raw.slice(intStart, i);
    let fracPart = "";
    if (i < n && raw[i] === ".") {
      i++;
      const fracStart = i;
      while (i < n && raw[i] >= "0" && raw[i] <= "9") i++;
      fracPart = raw.slice(fracStart, i);
    }
    let expVal = 0;
    if (i < n && (raw[i] === "e" || raw[i] === "E")) {
      i++;
      let expNeg = false;
      if (i < n && (raw[i] === "+" || raw[i] === "-")) {
        expNeg = raw[i] === "-";
        i++;
      }
      const expStart = i;
      while (i < n && raw[i] >= "0" && raw[i] <= "9") i++;
      const expDigits = raw.slice(expStart, i);
      const parsed = Number.parseInt(expDigits.slice(0, 12), 10);
      expVal = expNeg ? -parsed : parsed;
    }
    const combined = intPart + fracPart;
    const exp10 = expVal - fracPart.length;
    let lead = 0;
    while (lead < combined.length && combined[lead] === "0") lead++;
    if (lead === combined.length) {
      return new DecimalRepr(false, "", 0);
    }
    let tail = combined.length;
    while (tail > lead && combined[tail - 1] === "0") tail--;
    const tz = combined.length - tail;
    return new DecimalRepr(neg, combined.slice(lead, tail), exp10 + tz);
  }

  isZero() {
    return this.digits === "";
  }

  isInteger() {
    return this.digits === "" || this.exp10 >= 0;
  }

  toBigIntExact() {
    if (this.digits === "") return 0n;
    if (this.exp10 < 0 || this.exp10 > 64) return null;
    const v = BigInt(this.digits + "0".repeat(this.exp10));
    return this.neg ? -v : v;
  }
}

function cmpDecimal(a, b) {
  if (a.digits === "" && b.digits === "") return 0;
  if (a.digits === "") return b.neg ? 1 : -1;
  if (b.digits === "") return a.neg ? -1 : 1;
  if (a.neg !== b.neg) return a.neg ? -1 : 1;
  const magA = a.exp10 + a.digits.length;
  const magB = b.exp10 + b.digits.length;
  let c;
  if (magA !== magB) {
    c = magA < magB ? -1 : 1;
  } else {
    const maxLen = Math.max(a.digits.length, b.digits.length);
    const da = a.digits.padEnd(maxLen, "0");
    const db = b.digits.padEnd(maxLen, "0");
    c = da < db ? -1 : da > db ? 1 : 0;
  }
  return a.neg ? -c : c;
}

function isMultipleOf(val, div) {
  if (div.digits === "" || div.neg) {
    throw new InputError("multipleOf divisor must be strictly positive");
  }
  if (val.digits === "") return true;
  const minExp = Math.min(val.exp10, div.exp10);
  const shiftV = val.exp10 - minExp;
  const shiftD = div.exp10 - minExp;
  if (val.digits.length + shiftV > MAX_MULTIPLE_OF_DIGITS || div.digits.length + shiftD > MAX_MULTIPLE_OF_DIGITS) {
    throw new InputError("multipleOf precision scale exceeds 1024-digit bound");
  }
  const iv = BigInt(val.digits + "0".repeat(shiftV));
  const idiv = BigInt(div.digits + "0".repeat(shiftD));
  return iv % idiv === 0n;
}

function hasLoneSurrogate(str) {
  for (let i = 0; i < str.length; i++) {
    const code = str.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff) {
      if (i + 1 >= str.length) return true;
      const next = str.charCodeAt(i + 1);
      if (next < 0xdc00 || next > 0xdfff) return true;
      i++;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      return true;
    }
  }
  return false;
}

function parseStrictJsonValue(rawStr) {
  if (typeof rawStr !== "string" || !rawStr.trim()) {
    throw new InputError("Empty JSON input");
  }
  if (Buffer.byteLength(rawStr, "utf8") > MAX_INPUT_BYTES) {
    throw new InputError(`Input exceeds ${MAX_INPUT_BYTES} byte limit`);
  }
  const n = rawStr.length;
  let pos = 0;

  function skipWs() {
    while (pos < n) {
      const c = rawStr.charCodeAt(pos);
      if (c === 32 || c === 9 || c === 10 || c === 13) pos++;
      else break;
    }
  }

  function parseStr() {
    const start = pos;
    pos++; // '"'
    while (pos < n) {
      const ch = rawStr.charCodeAt(pos);
      if (ch === 34) {
        pos++;
        let s;
        try {
          s = JSON.parse(rawStr.slice(start, pos));
        } catch {
          throw new InputError("Malformed JSON string");
        }
        if (hasLoneSurrogate(s)) {
          throw new InputError("Lone UTF-16 surrogate rejected");
        }
        return s;
      }
      if (ch < 0x20) {
        throw new InputError("Unescaped control character in JSON string");
      }
      if (ch === 92) {
        pos++;
        if (pos >= n) throw new InputError("Unterminated escape sequence");
        if (rawStr.charCodeAt(pos) === 117) {
          if (pos + 4 >= n) throw new InputError("Truncated \\u escape");
          pos += 5;
        } else {
          pos++;
        }
      } else {
        pos++;
      }
    }
    throw new InputError("Unterminated JSON string");
  }

  function parseNum() {
    const start = pos;
    if (rawStr[pos] === "-") pos++;
    if (pos >= n) throw new InputError("Invalid JSON number");
    if (rawStr[pos] === "0") {
      pos++;
      if (pos < n && rawStr[pos] >= "0" && rawStr[pos] <= "9") {
        throw new InputError("Leading zero in JSON number");
      }
    } else if (rawStr[pos] >= "1" && rawStr[pos] <= "9") {
      while (pos < n && rawStr[pos] >= "0" && rawStr[pos] <= "9") pos++;
    } else {
      throw new InputError("Invalid JSON number");
    }
    if (pos < n && rawStr[pos] === ".") {
      pos++;
      if (pos >= n || rawStr[pos] < "0" || rawStr[pos] > "9") {
        throw new InputError("Invalid fractional JSON number");
      }
      while (pos < n && rawStr[pos] >= "0" && rawStr[pos] <= "9") pos++;
    }
    if (pos < n && (rawStr[pos] === "e" || rawStr[pos] === "E")) {
      pos++;
      if (pos < n && (rawStr[pos] === "+" || rawStr[pos] === "-")) pos++;
      if (pos >= n || rawStr[pos] < "0" || rawStr[pos] > "9") {
        throw new InputError("Invalid exponent in JSON number");
      }
      while (pos < n && rawStr[pos] >= "0" && rawStr[pos] <= "9") pos++;
    }
    return DecimalRepr.fromLexeme(rawStr.slice(start, pos));
  }

  function parseVal(depth) {
    skipWs();
    if (pos >= n) throw new InputError("Unexpected end of JSON input");
    const ch = rawStr[pos];
    if (ch === "{") {
      if (depth + 1 > MAX_JSON_DEPTH) {
        throw new InputError(`JSON nesting depth exceeds ${MAX_JSON_DEPTH}`);
      }
      pos++;
      skipWs();
      const obj = Object.create(null);
      if (pos < n && rawStr[pos] === "}") {
        pos++;
        return obj;
      }
      while (true) {
        skipWs();
        if (pos >= n || rawStr[pos] !== '"') {
          throw new InputError("Expected string key in JSON object");
        }
        const key = parseStr();
        if (Object.prototype.hasOwnProperty.call(obj, key)) {
          throw new InputError(`Duplicate JSON object key rejected: ${key}`);
        }
        skipWs();
        if (pos >= n || rawStr[pos] !== ":") {
          throw new InputError("Expected ':' after object key");
        }
        pos++;
        obj[key] = parseVal(depth + 1);
        skipWs();
        if (pos < n && rawStr[pos] === ",") {
          pos++;
          continue;
        }
        if (pos < n && rawStr[pos] === "}") {
          pos++;
          return obj;
        }
        throw new InputError("Expected ',' or '}' in JSON object");
      }
    }
    if (ch === "[") {
      if (depth + 1 > MAX_JSON_DEPTH) {
        throw new InputError(`JSON nesting depth exceeds ${MAX_JSON_DEPTH}`);
      }
      pos++;
      skipWs();
      const arr = [];
      if (pos < n && rawStr[pos] === "]") {
        pos++;
        return arr;
      }
      while (true) {
        arr.push(parseVal(depth + 1));
        skipWs();
        if (pos < n && rawStr[pos] === ",") {
          pos++;
          continue;
        }
        if (pos < n && rawStr[pos] === "]") {
          pos++;
          return arr;
        }
        throw new InputError("Expected ',' or ']' in JSON array");
      }
    }
    if (ch === '"') return parseStr();
    if (ch === "t") {
      if (rawStr.startsWith("true", pos)) {
        pos += 4;
        return true;
      }
      throw new InputError("Invalid JSON literal");
    }
    if (ch === "f") {
      if (rawStr.startsWith("false", pos)) {
        pos += 5;
        return false;
      }
      throw new InputError("Invalid JSON literal");
    }
    if (ch === "n") {
      if (rawStr.startsWith("null", pos)) {
        pos += 4;
        return null;
      }
      throw new InputError("Invalid JSON literal");
    }
    if (ch === "-" || (ch >= "0" && ch <= "9")) return parseNum();
    throw new InputError(`Unexpected JSON token at offset ${pos}`);
  }

  const val = parseVal(0);
  skipWs();
  if (pos !== n) throw new InputError(`Trailing tokens at offset ${pos}`);
  return val;
}

function isPlainObj(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v) && !(v instanceof DecimalRepr);
}

function expectObj(v, ctx, allowedKeys, requiredKeys = null) {
  if (!isPlainObj(v)) throw new InputError(`${ctx} must be a JSON object`);
  for (const k of Object.keys(v)) {
    if (!allowedKeys.has(k)) throw new InputError(`Unknown field '${k}' in ${ctx}`);
  }
  if (requiredKeys) {
    for (const k of requiredKeys) {
      if (!Object.prototype.hasOwnProperty.call(v, k)) {
        throw new InputError(`Missing required field '${k}' in ${ctx}`);
      }
    }
  }
  return v;
}

function expectU64(v, name) {
  if (!(v instanceof DecimalRepr) || v.neg || !v.isInteger()) {
    throw new InputError(`${name} must be an unsigned 64-bit integer`);
  }
  const bv = v.toBigIntExact();
  if (bv === null || bv < 0n || bv > U64_MAX) {
    throw new InputError(`${name} exceeds u64 range`);
  }
  return bv;
}

function expectBool(v, name) {
  if (typeof v !== "boolean") throw new InputError(`${name} must be a boolean`);
  return v;
}

function expectStr(v, name, nonEmpty = false) {
  if (typeof v !== "string") throw new InputError(`${name} must be a string`);
  if (nonEmpty && v === "") throw new InputError(`${name} must not be empty`);
  return v;
}

function jsonStringifySafe(val) {
  if (val === null) return "null";
  const t = typeof val;
  if (t === "boolean") return val ? "true" : "false";
  if (t === "number") return Number.isFinite(val) ? String(val) : "null";
  if (t === "bigint") return val.toString(10);
  if (t === "string") return JSON.stringify(val);
  if (Array.isArray(val)) {
    return "[" + val.map((x) => jsonStringifySafe(x)).join(",") + "]";
  }
  if (t === "object") {
    const keys = Object.keys(val);
    const parts = [];
    for (const k of keys) {
      if (val[k] !== undefined) {
        parts.push(JSON.stringify(k) + ":" + jsonStringifySafe(val[k]));
      }
    }
    return "{" + parts.join(",") + "}";
  }
  return "null";
}

// ---------------------------------------------------------------------------
// Budget Ledger Engine
// ---------------------------------------------------------------------------

function ceilDiv1m(tokens, ratePer1m) {
  if (tokens === 0n || ratePer1m === 0n) return 0n;
  const cost = (tokens * ratePer1m + 999999n) / 1000000n;
  if (cost > U64_MAX) throw new InputError("micro-USD cost calculation overflows u64");
  return cost;
}

function checkedAddU64(a, b, ctx) {
  const res = a + b;
  if (res > U64_MAX) throw new InputError(`u64 overflow in ${ctx}`);
  return res;
}

function computeCostMicroUsd(model, inTok, outTok, cachedTok, pricingMap) {
  const rates = pricingMap.get(model);
  if (!rates) throw new InputError(`Unknown model: ${model}`);
  const [inR, outR, cachedR] = rates;
  const cIn = ceilDiv1m(inTok, inR);
  const cOut = ceilDiv1m(outTok, outR);
  const cCached = ceilDiv1m(cachedTok, cachedR);
  return checkedAddU64(checkedAddU64(cIn, cOut, "cost_in_out"), cCached, "cost_total");
}

const BUDGET_REQ_KEYS = new Set(["cap_micro_usd", "max_steps", "ops", "auto_release_open", "pricing"]);
const BUDGET_REQ_REQUIRED = new Set(["cap_micro_usd", "max_steps", "ops"]);
const PRICE_KEYS = new Set(["model", "input_per_1m_micro_usd", "output_per_1m_micro_usd", "cached_input_per_1m_micro_usd"]);
const OP_KEYS = new Set([
  "op", "ticket_key", "model", "max_input_tokens", "max_output_tokens",
  "max_cached_tokens", "input_tokens", "output_tokens", "cached_tokens",
  "actual_micro_usd_override",
]);

function runBudget(rawReq) {
  const req = expectObj(rawReq, "BudgetSimRequest", BUDGET_REQ_KEYS, BUDGET_REQ_REQUIRED);
  const capMicroUsd = expectU64(req.cap_micro_usd, "cap_micro_usd");
  const maxSteps = expectU64(req.max_steps, "max_steps");
  if (!Array.isArray(req.ops)) throw new InputError("ops must be a JSON array");
  let autoReleaseOpen = false;
  if (req.auto_release_open !== undefined && req.auto_release_open !== null) {
    autoReleaseOpen = expectBool(req.auto_release_open, "auto_release_open");
  }

  const pricingMap = new Map(DEFAULT_PRICING);
  if (req.pricing !== undefined && req.pricing !== null) {
    if (!Array.isArray(req.pricing)) throw new InputError("pricing must be a JSON array");
    for (let idx = 0; idx < req.pricing.length; idx++) {
      const po = expectObj(req.pricing[idx], `pricing[${idx}]`, PRICE_KEYS, PRICE_KEYS);
      const mname = expectStr(po.model, `pricing[${idx}].model`, true);
      const rIn = expectU64(po.input_per_1m_micro_usd, "input_per_1m_micro_usd");
      const rOut = expectU64(po.output_per_1m_micro_usd, "output_per_1m_micro_usd");
      const rCached = expectU64(po.cached_input_per_1m_micro_usd, "cached_input_per_1m_micro_usd");
      pricingMap.set(mname, [rIn, rOut, rCached]);
    }
  }

  const parsedOps = [];
  for (let idx = 0; idx < req.ops.length; idx++) {
    const opObj = expectObj(req.ops[idx], `ops[${idx}]`, OP_KEYS, new Set(["op"]));
    const opName = expectStr(opObj.op, `ops[${idx}].op`, true);
    if (!["reserve", "settle", "release", "charge_direct"].includes(opName)) {
      throw new InputError(`Unknown budget op: ${opName}`);
    }
    let tkey = null;
    if (opObj.ticket_key !== undefined && opObj.ticket_key !== null) {
      tkey = expectStr(opObj.ticket_key, `ops[${idx}].ticket_key`, true);
    }
    if (["reserve", "settle", "release"].includes(opName) && tkey === null) {
      throw new InputError(`ops[${idx}] (${opName}) requires ticket_key`);
    }
    let model = null;
    if (opObj.model !== undefined && opObj.model !== null) {
      model = expectStr(opObj.model, `ops[${idx}].model`, true);
    }
    if (["reserve", "charge_direct"].includes(opName) && model === null) {
      throw new InputError(`ops[${idx}] (${opName}) requires model`);
    }
    const optU64 = (k) => (opObj[k] !== undefined && opObj[k] !== null ? expectU64(opObj[k], `ops[${idx}].${k}`) : 0n);
    const override =
      opObj.actual_micro_usd_override !== undefined && opObj.actual_micro_usd_override !== null
        ? expectU64(opObj.actual_micro_usd_override, `ops[${idx}].actual_micro_usd_override`)
        : null;
    parsedOps.push({
      op: opName,
      ticket_key: tkey,
      model,
      max_input_tokens: optU64("max_input_tokens"),
      max_output_tokens: optU64("max_output_tokens"),
      max_cached_tokens: optU64("max_cached_tokens"),
      input_tokens: optU64("input_tokens"),
      output_tokens: optU64("output_tokens"),
      cached_tokens: optU64("cached_tokens"),
      actual_micro_usd_override: override,
    });
  }

  let reservedMicroUsd = 0n;
  let spentMicroUsd = 0n;
  let remainingMicroUsd = capMicroUsd;
  let reservedSteps = 0n;
  let usedSteps = 0n;
  let remainingSteps = maxSteps;
  let totalInputTokens = 0n;
  let totalOutputTokens = 0n;
  let totalCachedTokens = 0n;

  const openTickets = new Map();
  let allowed = true;
  let deniedReason = null;
  const opResults = [];

  for (let idx = 0; idx < parsedOps.length; idx++) {
    const op = parsedOps[idx];
    const kind = op.op;
    const tkey = op.ticket_key;
    if (kind === "reserve") {
      const estCost = computeCostMicroUsd(
        op.model,
        op.max_input_tokens,
        op.max_output_tokens,
        op.max_cached_tokens,
        pricingMap
      );
      if (openTickets.has(tkey)) {
        const msg = `duplicate active ticket_key: ${tkey}`;
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: false, micro_usd: 0n, message: msg });
        break;
      }
      if (estCost > remainingMicroUsd) {
        const msg = `budget exceeded: need ${estCost} micro_usd, remaining ${remainingMicroUsd}`;
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: false, micro_usd: estCost, message: msg });
        break;
      }
      if (remainingSteps < 1n) {
        const msg = "step cap exceeded on reserve";
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: false, micro_usd: estCost, message: msg });
        break;
      }
      remainingMicroUsd -= estCost;
      reservedMicroUsd += estCost;
      remainingSteps -= 1n;
      reservedSteps += 1n;
      openTickets.set(tkey, [op.model, estCost, 1n]);
      opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: true, micro_usd: estCost, message: "reserved" });
    } else if (kind === "settle") {
      if (!openTickets.has(tkey)) {
        const msg = `missing or already consumed ticket_key: ${tkey}`;
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: false, micro_usd: 0n, message: msg });
        break;
      }
      const [tModel, tRes, tSteps] = openTickets.get(tkey);
      openTickets.delete(tkey);
      const newRes = reservedMicroUsd - tRes;
      const avail = remainingMicroUsd + tRes;
      const newResSteps = reservedSteps - tSteps;
      const availSteps = remainingSteps + tSteps;
      let actualCost;
      try {
        actualCost =
          op.actual_micro_usd_override !== null
            ? op.actual_micro_usd_override
            : computeCostMicroUsd(tModel, op.input_tokens, op.output_tokens, op.cached_tokens, pricingMap);
      } catch (err) {
        reservedMicroUsd = newRes;
        remainingMicroUsd = avail;
        reservedSteps = newResSteps;
        remainingSteps = availSteps;
        throw err;
      }
      if (actualCost > avail) {
        reservedMicroUsd = newRes;
        remainingMicroUsd = avail;
        reservedSteps = newResSteps;
        remainingSteps = availSteps;
        const msg = `budget exceeded on settle: actual ${actualCost} > available ${avail}`;
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: false, micro_usd: actualCost, message: msg });
        break;
      }
      if (availSteps < 1n) {
        reservedMicroUsd = newRes;
        remainingMicroUsd = avail;
        reservedSteps = newResSteps;
        remainingSteps = availSteps;
        const msg = "step cap exceeded on settle";
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: false, micro_usd: actualCost, message: msg });
        break;
      }
      let newRem, newSpent, newUsedSteps, newRemSteps, newIn, newOut, newCached;
      try {
        newRem = avail - actualCost;
        newSpent = checkedAddU64(spentMicroUsd, actualCost, "spent_micro_usd");
        newUsedSteps = checkedAddU64(usedSteps, 1n, "used_steps");
        newRemSteps = availSteps - 1n;
        newIn = checkedAddU64(totalInputTokens, op.input_tokens, "total_input_tokens");
        newOut = checkedAddU64(totalOutputTokens, op.output_tokens, "total_output_tokens");
        newCached = checkedAddU64(totalCachedTokens, op.cached_tokens, "total_cached_tokens");
      } catch (err) {
        reservedMicroUsd = newRes;
        remainingMicroUsd = avail;
        reservedSteps = newResSteps;
        remainingSteps = availSteps;
        throw err;
      }
      reservedMicroUsd = newRes;
      remainingMicroUsd = newRem;
      spentMicroUsd = newSpent;
      reservedSteps = newResSteps;
      usedSteps = newUsedSteps;
      remainingSteps = newRemSteps;
      totalInputTokens = newIn;
      totalOutputTokens = newOut;
      totalCachedTokens = newCached;
      opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: true, micro_usd: actualCost, message: "settled" });
    } else if (kind === "release") {
      if (!openTickets.has(tkey)) {
        const msg = `missing or already consumed ticket_key: ${tkey}`;
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: false, micro_usd: 0n, message: msg });
        break;
      }
      const [, tRes, tSteps] = openTickets.get(tkey);
      openTickets.delete(tkey);
      reservedMicroUsd -= tRes;
      remainingMicroUsd += tRes;
      reservedSteps -= tSteps;
      remainingSteps += tSteps;
      opResults.push({ index: idx, op: kind, ticket_key: tkey, ok: true, micro_usd: tRes, message: "released" });
    } else if (kind === "charge_direct") {
      const actualCost =
        op.actual_micro_usd_override !== null
          ? op.actual_micro_usd_override
          : computeCostMicroUsd(op.model, op.input_tokens, op.output_tokens, op.cached_tokens, pricingMap);
      if (remainingSteps < 1n) {
        const msg = "step cap exceeded on charge_direct";
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: null, ok: false, micro_usd: actualCost, message: msg });
        break;
      }
      if (actualCost > remainingMicroUsd) {
        const msg = `budget exceeded on charge_direct: need ${actualCost}, remaining ${remainingMicroUsd}`;
        allowed = false;
        deniedReason = msg;
        opResults.push({ index: idx, op: kind, ticket_key: null, ok: false, micro_usd: actualCost, message: msg });
        break;
      }
      const newRem = remainingMicroUsd - actualCost;
      const newSpent = checkedAddU64(spentMicroUsd, actualCost, "spent_micro_usd");
      const newUsedSteps = checkedAddU64(usedSteps, 1n, "used_steps");
      const newRemSteps = remainingSteps - 1n;
      const newIn = checkedAddU64(totalInputTokens, op.input_tokens, "total_input_tokens");
      const newOut = checkedAddU64(totalOutputTokens, op.output_tokens, "total_output_tokens");
      const newCached = checkedAddU64(totalCachedTokens, op.cached_tokens, "total_cached_tokens");
      remainingMicroUsd = newRem;
      spentMicroUsd = newSpent;
      usedSteps = newUsedSteps;
      remainingSteps = newRemSteps;
      totalInputTokens = newIn;
      totalOutputTokens = newOut;
      totalCachedTokens = newCached;
      opResults.push({ index: idx, op: kind, ticket_key: null, ok: true, micro_usd: actualCost, message: "charged" });
    }
  }

  const unsettledTickets = BigInt(openTickets.size);
  for (const [, tRes, tSteps] of openTickets.values()) {
    reservedMicroUsd -= tRes;
    remainingMicroUsd += tRes;
    reservedSteps -= tSteps;
    remainingSteps += tSteps;
  }
  openTickets.clear();

  if (unsettledTickets > 0n && !autoReleaseOpen && allowed) {
    allowed = false;
    deniedReason = "unsettled budget tickets remain at end of simulation";
  }

  const conservationOk =
    reservedMicroUsd + spentMicroUsd + remainingMicroUsd === capMicroUsd &&
    reservedSteps + usedSteps + remainingSteps === maxSteps;

  return [
    {
      version: SCHEMA_VERSION,
      allowed,
      cap_micro_usd: capMicroUsd,
      reserved_micro_usd: reservedMicroUsd,
      spent_micro_usd: spentMicroUsd,
      remaining_micro_usd: remainingMicroUsd,
      max_steps: maxSteps,
      reserved_steps: reservedSteps,
      used_steps: usedSteps,
      remaining_steps: remainingSteps,
      total_input_tokens: totalInputTokens,
      total_output_tokens: totalOutputTokens,
      total_cached_tokens: totalCachedTokens,
      unsettled_tickets: unsettledTickets,
      conservation_ok: conservationOk,
      denied_reason: deniedReason,
      op_results: opResults,
    },
    allowed ? 0 : 1,
  ];
}

// ---------------------------------------------------------------------------
// #1535 Retry & Circuit-Breaker Engine
// ---------------------------------------------------------------------------

const RETRY_KEYS = new Set([
  "http_method", "idempotency_key_present", "failure_kind", "http_status",
  "attempt", "retry_after_ms", "circuit_state", "max_attempts",
  "base_backoff_ms", "max_backoff_ms",
]);
const RETRY_REQUIRED = new Set([
  "http_method", "idempotency_key_present", "failure_kind", "http_status",
  "attempt", "retry_after_ms", "circuit_state",
]);
const CIRCUIT_KEYS = new Set([
  "state", "consecutive_failures", "failure_threshold",
  "half_open_successes", "half_open_target",
  "open_elapsed_ms", "open_cooldown_ms",
]);

function runRetryCheck(rawReq) {
  const req = expectObj(rawReq, "RetryCheckInput", RETRY_KEYS, RETRY_REQUIRED);
  const method = expectStr(req.http_method, "http_method");
  if (!ALL_METHODS.has(method)) throw new InputError(`Unknown http_method: ${method}`);
  const idemKey = expectBool(req.idempotency_key_present, "idempotency_key_present");
  const failureKind = expectStr(req.failure_kind, "failure_kind");
  if (!ALL_FAILURE_KINDS.has(failureKind)) throw new InputError(`Unknown failure_kind: ${failureKind}`);
  const httpStatus = expectU64(req.http_status, "http_status");
  if (httpStatus !== 0n && (httpStatus < 100n || httpStatus > 599n)) {
    throw new InputError(`Invalid http_status: ${httpStatus}`);
  }
  const attempt = expectU64(req.attempt, "attempt");
  if (attempt < 1n) throw new InputError("attempt must be >= 1");
  const retryAfterMs = expectU64(req.retry_after_ms, "retry_after_ms");

  if (failureKind === "http_status") {
    if (httpStatus < 100n || httpStatus > 599n) {
      throw new InputError("failure_kind='http_status' requires 100 <= http_status <= 599");
    }
  } else if (failureKind === "none") {
    if (!(httpStatus === 0n || (httpStatus >= 200n && httpStatus <= 299n))) {
      throw new InputError("failure_kind='none' requires http_status == 0 or 200..299");
    }
  } else {
    if (httpStatus !== 0n) {
      throw new InputError("transport failure_kind requires http_status == 0");
    }
  }

  const csRaw = expectObj(req.circuit_state, "circuit_state", CIRCUIT_KEYS, CIRCUIT_KEYS);
  const cState = expectStr(csRaw.state, "circuit_state.state");
  if (!CIRCUIT_STATES.has(cState)) throw new InputError(`Unknown circuit_state.state: ${cState}`);
  const cFail = expectU64(csRaw.consecutive_failures, "consecutive_failures");
  const cThresh = expectU64(csRaw.failure_threshold, "failure_threshold");
  if (cThresh < 1n) throw new InputError("failure_threshold must be >= 1");
  const cHoSucc = expectU64(csRaw.half_open_successes, "half_open_successes");
  const cHoTarget = expectU64(csRaw.half_open_target, "half_open_target");
  if (cHoTarget < 1n) throw new InputError("half_open_target must be >= 1");
  const cElapsed = expectU64(csRaw.open_elapsed_ms, "open_elapsed_ms");
  const cCooldown = expectU64(csRaw.open_cooldown_ms, "open_cooldown_ms");

  let maxAttempts = 3n;
  if (req.max_attempts !== undefined && req.max_attempts !== null) {
    maxAttempts = expectU64(req.max_attempts, "max_attempts");
    if (maxAttempts < 1n) throw new InputError("max_attempts must be >= 1");
  }
  let baseBackoffMs = 250n;
  if (req.base_backoff_ms !== undefined && req.base_backoff_ms !== null) {
    baseBackoffMs = expectU64(req.base_backoff_ms, "base_backoff_ms");
  }
  let maxBackoffMs = 30000n;
  if (req.max_backoff_ms !== undefined && req.max_backoff_ms !== null) {
    maxBackoffMs = expectU64(req.max_backoff_ms, "max_backoff_ms");
  }
  if (maxBackoffMs < baseBackoffMs) {
    throw new InputError("max_backoff_ms must be >= base_backoff_ms");
  }

  const idempotentSafe = SAFE_METHODS.has(method) || idemKey;
  const nextCs = {
    state: cState,
    consecutive_failures: cFail,
    failure_threshold: cThresh,
    half_open_successes: cHoSucc,
    half_open_target: cHoTarget,
    open_elapsed_ms: cElapsed,
    open_cooldown_ms: cCooldown,
  };

  function makeDec(dec, reason, backoff = 0n) {
    const allow = dec === "RETRY_WITH_BACKOFF";
    return [
      {
        version: SCHEMA_VERSION,
        decision: dec,
        allow_retry: allow,
        backoff_ms: allow ? backoff : 0n,
        reason,
        idempotent_safe: idempotentSafe,
        next_circuit_state: nextCs,
      },
      allow ? 0 : 1,
    ];
  }

  if (failureKind === "none") {
    if (cState === "CLOSED") {
      nextCs.consecutive_failures = 0n;
      return makeDec("ABORT_PERMANENT", "no retry needed: request succeeded or preflight healthy");
    }
    if (cState === "HALF_OPEN") {
      const newSucc = cHoSucc + 1n > U64_MAX ? U64_MAX : cHoSucc + 1n;
      if (newSucc >= cHoTarget) {
        nextCs.state = "CLOSED";
        nextCs.consecutive_failures = 0n;
        nextCs.half_open_successes = 0n;
      } else {
        nextCs.half_open_successes = newSucc;
      }
      return makeDec("ABORT_PERMANENT", "half-open probe succeeded");
    }
    if (cElapsed < cCooldown) {
      return makeDec("CIRCUIT_OPEN", "circuit breaker is OPEN within cooldown window");
    }
    nextCs.state = "HALF_OPEN";
    nextCs.consecutive_failures = 0n;
    nextCs.half_open_successes = 0n;
    return makeDec("ABORT_PERMANENT", "circuit cooled down to HALF_OPEN; probe ready");
  }

  const isPermanentHttp =
    failureKind === "http_status" &&
    ((httpStatus >= 100n && httpStatus <= 199n) ||
      (httpStatus >= 300n && httpStatus <= 399n) ||
      (httpStatus >= 400n && httpStatus <= 499n && httpStatus !== 408n && httpStatus !== 429n) ||
      httpStatus === 501n ||
      httpStatus === 505n);

  if (isPermanentHttp) {
    if (cState === "OPEN") {
      if (cElapsed < cCooldown) {
        return makeDec("CIRCUIT_OPEN", "circuit breaker is OPEN within cooldown window");
      }
      nextCs.state = "HALF_OPEN";
      nextCs.consecutive_failures = 0n;
      nextCs.half_open_successes = 0n;
    }
    return makeDec("ABORT_PERMANENT", `permanent HTTP status ${httpStatus} is not retryable`);
  }

  if (cState === "CLOSED") {
    const newFail = cFail + 1n > U64_MAX ? U64_MAX : cFail + 1n;
    nextCs.consecutive_failures = newFail;
    if (newFail >= cThresh) {
      nextCs.state = "OPEN";
      nextCs.open_elapsed_ms = 0n;
      nextCs.half_open_successes = 0n;
      return makeDec("CIRCUIT_OPEN", "failure threshold reached; circuit transitioned CLOSED -> OPEN");
    }
  } else if (cState === "HALF_OPEN") {
    nextCs.state = "OPEN";
    nextCs.open_elapsed_ms = 0n;
    nextCs.half_open_successes = 0n;
    nextCs.consecutive_failures = cThresh;
    return makeDec("CIRCUIT_OPEN", "half-open probe failed; circuit transitioned HALF_OPEN -> OPEN");
  } else {
    if (cElapsed < cCooldown) {
      return makeDec("CIRCUIT_OPEN", "circuit breaker is OPEN within cooldown window");
    }
    nextCs.state = "HALF_OPEN";
    nextCs.consecutive_failures = 0n;
    nextCs.half_open_successes = 0n;
  }

  const presendOrBackpressure =
    PRESEND_SAFE_TRANSPORT.has(failureKind) ||
    (failureKind === "http_status" && (httpStatus === 429n || httpStatus === 503n));

  if (!presendOrBackpressure && !idempotentSafe) {
    return makeDec(
      "DO_NOT_RETRY_UNSAFE",
      `blocked unsafe retry for ${method} on indeterminate failure '${failureKind}' without idempotency key (#1535)`
    );
  }
  if (attempt >= maxAttempts) {
    return makeDec("ABORT_PERMANENT", `retry budget exhausted at attempt ${attempt}/${maxAttempts}`);
  }

  const shift = attempt - 1n < 20n ? attempt - 1n : 20n;
  let expMs = baseBackoffMs * (1n << shift);
  if (expMs > U64_MAX) expMs = U64_MAX;
  if (expMs > maxBackoffMs) expMs = maxBackoffMs;
  let backoffMs = expMs > retryAfterMs ? expMs : retryAfterMs;
  if (backoffMs > maxBackoffMs) backoffMs = maxBackoffMs;
  return makeDec("RETRY_WITH_BACKOFF", `safe to retry ${method} after ${backoffMs}ms deterministic backoff`, backoffMs);
}

// ---------------------------------------------------------------------------
// Draft 2020-12 JSON Schema Validator
// ---------------------------------------------------------------------------

function jsonTypeOf(val) {
  if (val === null) return "null";
  if (typeof val === "boolean") return "boolean";
  if (val instanceof DecimalRepr) return val.isInteger() ? "integer" : "number";
  if (typeof val === "string") return "string";
  if (Array.isArray(val)) return "array";
  if (typeof val === "object") return "object";
  throw new InputError("Unsupported JSON value type");
}

function jsonEqual(a, b) {
  if (a === null || b === null) return a === null && b === null;
  if (typeof a === "boolean" || typeof b === "boolean") {
    return typeof a === "boolean" && typeof b === "boolean" && a === b;
  }
  if (a instanceof DecimalRepr || b instanceof DecimalRepr) {
    return a instanceof DecimalRepr && b instanceof DecimalRepr && cmpDecimal(a, b) === 0;
  }
  if (typeof a === "string" || typeof b === "string") {
    return typeof a === "string" && typeof b === "string" && a === b;
  }
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) {
      if (!jsonEqual(a[i], b[i])) return false;
    }
    return true;
  }
  if (isPlainObj(a) || isPlainObj(b)) {
    if (!isPlainObj(a) || !isPlainObj(b)) return false;
    const ka = Object.keys(a);
    const kb = Object.keys(b);
    if (ka.length !== kb.length) return false;
    for (const k of ka) {
      if (!Object.prototype.hasOwnProperty.call(b, k) || !jsonEqual(a[k], b[k])) return false;
    }
    return true;
  }
  return false;
}

function escapePointerSeg(seg) {
  return seg.replace(/~/g, "~0").replace(/\//g, "~1");
}

function unescapePointerSeg(seg) {
  let out = "";
  for (let i = 0; i < seg.length; i++) {
    if (seg[i] === "~") {
      if (i + 1 >= seg.length || (seg[i + 1] !== "0" && seg[i + 1] !== "1")) {
        throw new InputError(`Invalid JSON Pointer escape in $ref segment: ${seg}`);
      }
      out += seg[i + 1] === "0" ? "~" : "/";
      i++;
    } else {
      out += seg[i];
    }
  }
  return out;
}

function expectSchemaNonnegInt(v, kw) {
  if (!(v instanceof DecimalRepr) || v.neg || !v.isInteger()) {
    throw new InputError(`Schema keyword '${kw}' must be a non-negative integer`);
  }
  const bv = v.toBigIntExact();
  if (bv === null || bv < 0n || bv > U64_MAX) {
    throw new InputError(`Schema keyword '${kw}' integer out of range`);
  }
  return Number(bv);
}

class CompiledSchema {
  constructor(rootRaw) {
    this.nodes = [];
    this.rootId = this._compileNode(rootRaw, "");
    for (const node of this.nodes) {
      if (node.refStr !== null) {
        node.refTarget = this._resolvePointer(node.refStr);
      }
    }
  }

  _compileNode(raw, path) {
    if (typeof raw === "boolean") {
      const nid = this.nodes.length;
      this.nodes.push({ nodeId: nid, raw, refStr: null, refTarget: null });
      return nid;
    }
    if (!isPlainObj(raw)) {
      throw new InputError(`Schema at '${path || "#"}' must be a boolean or object`);
    }
    if (Object.prototype.hasOwnProperty.call(raw, "$dynamicRef") || Object.prototype.hasOwnProperty.call(raw, "$dynamicAnchor")) {
      throw new InputError("Unsupported $dynamicRef/$dynamicAnchor rejected fail-closed");
    }

    const nid = this.nodes.length;
    const node = {
      nodeId: nid,
      raw,
      typeSet: null,
      enumVals: null,
      hasConst: false,
      constVal: null,
      required: null,
      properties: null,
      additionalProperties: null,
      minProperties: null,
      maxProperties: null,
      prefixItems: null,
      items: null,
      minItems: null,
      maxItems: null,
      uniqueItems: null,
      minimum: null,
      maximum: null,
      exclusiveMinimum: null,
      exclusiveMaximum: null,
      multipleOf: null,
      minLength: null,
      maxLength: null,
      allOf: null,
      anyOf: null,
      oneOf: null,
      notNode: null,
      ifNode: null,
      thenNode: null,
      elseNode: null,
      refStr: null,
      refTarget: null,
      defs: null,
    };
    this.nodes.push(node);

    const has = (k) => Object.prototype.hasOwnProperty.call(raw, k);

    if (has("$defs")) {
      const defsRaw = raw.$defs;
      if (!isPlainObj(defsRaw)) throw new InputError("$defs must be an object");
      node.defs = Object.create(null);
      for (const dk of Object.keys(defsRaw)) {
        node.defs[dk] = this._compileNode(defsRaw[dk], `${path}/$defs/${escapePointerSeg(dk)}`);
      }
    }

    if (has("$ref")) {
      let r = raw.$ref;
      if (typeof r !== "string") throw new InputError("$ref must be a string");
      if (!r.startsWith("#")) throw new InputError("Only local $ref fragments are supported");
      try {
        r = decodeURIComponent(r);
      } catch {
        throw new InputError("Invalid percent escape or UTF-8 in $ref");
      }
      if (r !== "#" && !r.startsWith("#/")) {
        throw new InputError(`Unsupported non-local $ref rejected fail-closed: ${r}`);
      }
      node.refStr = r;
    }

    if (has("type")) {
      const tv = raw.type;
      if (typeof tv === "string") {
        if (!SCHEMA_TYPES.has(tv)) throw new InputError(`Invalid type keyword: ${tv}`);
        node.typeSet = new Set([tv]);
      } else if (Array.isArray(tv)) {
        if (tv.length === 0) throw new InputError("type array must not be empty");
        const tset = new Set();
        for (const elem of tv) {
          if (typeof elem !== "string" || !SCHEMA_TYPES.has(elem)) {
            throw new InputError(`Invalid type array element: ${elem}`);
          }
          if (tset.has(elem)) throw new InputError(`Duplicate type in type array: ${elem}`);
          tset.add(elem);
        }
        node.typeSet = tset;
      } else {
        throw new InputError("type must be a string or array of strings");
      }
    }

    if (has("enum")) {
      const ev = raw.enum;
      if (!Array.isArray(ev)) throw new InputError("enum must be an array");
      node.enumVals = ev;
    }

    if (has("const")) {
      node.hasConst = true;
      node.constVal = raw.const;
    }

    if (has("required")) {
      const rv = raw.required;
      if (!Array.isArray(rv)) throw new InputError("required must be an array of strings");
      const seen = new Set();
      for (const item of rv) {
        if (typeof item !== "string") throw new InputError("required elements must be strings");
        if (seen.has(item)) throw new InputError(`Duplicate required key: ${item}`);
        seen.add(item);
      }
      node.required = rv;
    }

    if (has("properties")) {
      const pv = raw.properties;
      if (!isPlainObj(pv)) throw new InputError("properties must be an object");
      node.properties = Object.create(null);
      for (const pk of Object.keys(pv)) {
        node.properties[pk] = this._compileNode(pv[pk], `${path}/properties/${escapePointerSeg(pk)}`);
      }
    }

    if (has("additionalProperties")) {
      node.additionalProperties = this._compileNode(raw.additionalProperties, `${path}/additionalProperties`);
    }

    if (has("minProperties")) node.minProperties = expectSchemaNonnegInt(raw.minProperties, "minProperties");
    if (has("maxProperties")) node.maxProperties = expectSchemaNonnegInt(raw.maxProperties, "maxProperties");

    if (has("prefixItems")) {
      const piv = raw.prefixItems;
      if (!Array.isArray(piv) || piv.length === 0) throw new InputError("prefixItems must be a non-empty array");
      node.prefixItems = piv.map((sub, i) => this._compileNode(sub, `${path}/prefixItems/${i}`));
    }

    if (has("items")) {
      node.items = this._compileNode(raw.items, `${path}/items`);
    }

    if (has("minItems")) node.minItems = expectSchemaNonnegInt(raw.minItems, "minItems");
    if (has("maxItems")) node.maxItems = expectSchemaNonnegInt(raw.maxItems, "maxItems");
    if (has("uniqueItems")) {
      if (typeof raw.uniqueItems !== "boolean") throw new InputError("uniqueItems must be a boolean");
      node.uniqueItems = raw.uniqueItems;
    }

    for (const [kw, prop] of [
      ["minimum", "minimum"],
      ["maximum", "maximum"],
      ["exclusiveMinimum", "exclusiveMinimum"],
      ["exclusiveMaximum", "exclusiveMaximum"],
    ]) {
      if (has(kw)) {
        if (!(raw[kw] instanceof DecimalRepr)) throw new InputError(`${kw} must be a number`);
        node[prop] = raw[kw];
      }
    }

    if (has("multipleOf")) {
      const mv = raw.multipleOf;
      if (!(mv instanceof DecimalRepr) || mv.neg || mv.isZero()) {
        throw new InputError("multipleOf must be a strictly positive number");
      }
      node.multipleOf = mv;
    }

    if (has("minLength")) node.minLength = expectSchemaNonnegInt(raw.minLength, "minLength");
    if (has("maxLength")) node.maxLength = expectSchemaNonnegInt(raw.maxLength, "maxLength");

    for (const [kw, prop] of [["allOf", "allOf"], ["anyOf", "anyOf"], ["oneOf", "oneOf"]]) {
      if (has(kw)) {
        const cv = raw[kw];
        if (!Array.isArray(cv) || cv.length === 0) throw new InputError(`${kw} must be a non-empty array`);
        node[prop] = cv.map((sub, i) => this._compileNode(sub, `${path}/${kw}/${i}`));
      }
    }

    if (has("not")) node.notNode = this._compileNode(raw.not, `${path}/not`);
    if (has("if")) node.ifNode = this._compileNode(raw.if, `${path}/if`);
    if (has("then")) node.thenNode = this._compileNode(raw.then, `${path}/then`);
    if (has("else")) node.elseNode = this._compileNode(raw.else, `${path}/else`);

    return nid;
  }

  _resolvePointer(refStr) {
    if (refStr === "#") return this.rootId;
    if (!refStr.startsWith("#/")) {
      throw new InputError(`Unsupported $ref rejected fail-closed: ${refStr}`);
    }
    const segs = refStr.slice(2).split("/").map(unescapePointerSeg);
    let curId = this.rootId;
    let i = 0;
    while (i < segs.length) {
      const node = this.nodes[curId];
      const seg = segs[i];
      if (seg === "$defs") {
        if (i + 1 >= segs.length || node.defs === null || !Object.prototype.hasOwnProperty.call(node.defs, segs[i + 1])) {
          throw new InputError(`Unresolved $ref target: ${refStr}`);
        }
        curId = node.defs[segs[i + 1]];
        i += 2;
      } else if (seg === "properties") {
        if (i + 1 >= segs.length || node.properties === null || !Object.prototype.hasOwnProperty.call(node.properties, segs[i + 1])) {
          throw new InputError(`Unresolved $ref target: ${refStr}`);
        }
        curId = node.properties[segs[i + 1]];
        i += 2;
      } else if (seg === "additionalProperties" && node.additionalProperties !== null) {
        curId = node.additionalProperties;
        i += 1;
      } else if (seg === "items" && node.items !== null) {
        curId = node.items;
        i += 1;
      } else if (seg === "not" && node.notNode !== null) {
        curId = node.notNode;
        i += 1;
      } else if (seg === "if" && node.ifNode !== null) {
        curId = node.ifNode;
        i += 1;
      } else if (seg === "then" && node.thenNode !== null) {
        curId = node.thenNode;
        i += 1;
      } else if (seg === "else" && node.elseNode !== null) {
        curId = node.elseNode;
        i += 1;
      } else if (seg === "prefixItems" || seg === "allOf" || seg === "anyOf" || seg === "oneOf") {
        const lst = node[seg];
        if (i + 1 >= segs.length || lst === null || !/^\d+$/.test(segs[i + 1])) {
          throw new InputError(`Unresolved $ref target: ${refStr}`);
        }
        const idx = Number.parseInt(segs[i + 1], 10);
        if (idx < 0 || idx >= lst.length) {
          throw new InputError(`Unresolved $ref target: ${refStr}`);
        }
        curId = lst[idx];
        i += 2;
      } else {
        throw new InputError(`Unresolved $ref target: ${refStr}`);
      }
    }
    return curId;
  }
}

function assignInstanceIds(root) {
  const idMap = new WeakMap();
  let nextId = 1;
  function getId(v) {
    if (v !== null && typeof v === "object") {
      let id = idMap.get(v);
      if (id === undefined) {
        id = nextId++;
        idMap.set(v, id);
      }
      return id;
    }
    return 0;
  }
  return getId;
}

function validateInstance(cs, nodeId, inst, getId, instPath, schemaPath, depth, active, errors) {
  if (depth > MAX_SCHEMA_DEPTH) {
    throw new InputError(`Schema evaluation recursion depth exceeds ${MAX_SCHEMA_DEPTH}`);
  }
  const instId = getId(inst);
  const stateKey = `${nodeId}:${instId}:${instPath}`;
  if (active.has(stateKey)) {
    throw new InputError("Cyclic $ref evaluation detected");
  }
  active.add(stateKey);
  try {
    const node = cs.nodes[nodeId];
    if (typeof node.raw === "boolean") {
      if (node.raw) return true;
      errors.push({
        instance_path: instPath || "/",
        schema_path: schemaPath || "#",
        keyword: "false",
        message: "boolean schema false rejects all instances",
      });
      return false;
    }

    let ok = true;
    const addErr = (kw, msg) => {
      ok = false;
      errors.push({
        instance_path: instPath || "/",
        schema_path: `${schemaPath || "#"}/${kw}`,
        keyword: kw,
        message: msg,
      });
    };

    if (node.refTarget !== null) {
      if (!validateInstance(cs, node.refTarget, inst, getId, instPath, node.refStr || "#", depth + 1, active, errors)) {
        ok = false;
      }
    }

    if (node.typeSet !== null) {
      const actualT = jsonTypeOf(inst);
      const matched = node.typeSet.has(actualT) || (actualT === "integer" && node.typeSet.has("number"));
      if (!matched) {
        addErr("type", `expected type ${JSON.stringify([...node.typeSet].sort())}, got ${actualT}`);
      }
    }

    if (node.enumVals !== null) {
      if (!node.enumVals.some((ev) => jsonEqual(inst, ev))) {
        addErr("enum", "instance does not match any allowed enum value");
      }
    }

    if (node.hasConst) {
      if (!jsonEqual(inst, node.constVal)) {
        addErr("const", "instance does not match const value");
      }
    }

    if (inst instanceof DecimalRepr) {
      if (node.minimum !== null && cmpDecimal(inst, node.minimum) < 0) addErr("minimum", "number is less than minimum");
      if (node.maximum !== null && cmpDecimal(inst, node.maximum) > 0) addErr("maximum", "number exceeds maximum");
      if (node.exclusiveMinimum !== null && cmpDecimal(inst, node.exclusiveMinimum) <= 0) {
        addErr("exclusiveMinimum", "number must be strictly greater than exclusiveMinimum");
      }
      if (node.exclusiveMaximum !== null && cmpDecimal(inst, node.exclusiveMaximum) >= 0) {
        addErr("exclusiveMaximum", "number must be strictly less than exclusiveMaximum");
      }
      if (node.multipleOf !== null && !isMultipleOf(inst, node.multipleOf)) {
        addErr("multipleOf", "number is not a multiple of multipleOf");
      }
    }

    if (typeof inst === "string") {
      const slen = [...inst].length;
      if (node.minLength !== null && slen < node.minLength) {
        addErr("minLength", `string length ${slen} < minLength ${node.minLength}`);
      }
      if (node.maxLength !== null && slen > node.maxLength) {
        addErr("maxLength", `string length ${slen} > maxLength ${node.maxLength}`);
      }
    }

    if (Array.isArray(inst)) {
      const alen = inst.length;
      if (node.minItems !== null && alen < node.minItems) addErr("minItems", `array length ${alen} < minItems ${node.minItems}`);
      if (node.maxItems !== null && alen > node.maxItems) addErr("maxItems", `array length ${alen} > maxItems ${node.maxItems}`);
      if (node.uniqueItems) {
        let dup = false;
        for (let i = 0; i < alen && !dup; i++) {
          let j = i + 1;
          while (j < alen) {
            if (jsonEqual(inst[i], inst[j])) {
              dup = true;
              break;
            }
            j++;
          }
        }
        if (dup) addErr("uniqueItems", "array items are not unique");
      }
      const prefixLen = node.prefixItems !== null ? node.prefixItems.length : 0;
      if (node.prefixItems !== null) {
        for (let idx = 0; idx < node.prefixItems.length && idx < alen; idx++) {
          const childPath = `${instPath}/${idx}`;
          if (!validateInstance(cs, node.prefixItems[idx], inst[idx], getId, childPath, `${schemaPath || "#"}/prefixItems/${idx}`, depth + 1, active, errors)) {
            ok = false;
          }
        }
      }
      if (node.items !== null) {
        for (let idx = prefixLen; idx < alen; idx++) {
          const childPath = `${instPath}/${idx}`;
          if (!validateInstance(cs, node.items, inst[idx], getId, childPath, `${schemaPath || "#"}/items`, depth + 1, active, errors)) {
            ok = false;
          }
        }
      }
    }

    if (isPlainObj(inst)) {
      const keys = Object.keys(inst);
      const olen = keys.length;
      if (node.minProperties !== null && olen < node.minProperties) {
        addErr("minProperties", `object has ${olen} properties < minProperties ${node.minProperties}`);
      }
      if (node.maxProperties !== null && olen > node.maxProperties) {
        addErr("maxProperties", `object has ${olen} properties > maxProperties ${node.maxProperties}`);
      }
      if (node.required !== null) {
        for (const rk of node.required) {
          if (!Object.prototype.hasOwnProperty.call(inst, rk)) {
            addErr("required", `missing required property '${rk}'`);
          }
        }
      }
      if (node.properties !== null) {
        for (const pk of Object.keys(node.properties)) {
          if (Object.prototype.hasOwnProperty.call(inst, pk)) {
            const childPath = `${instPath}/${escapePointerSeg(pk)}`;
            if (!validateInstance(cs, node.properties[pk], inst[pk], getId, childPath, `${schemaPath || "#"}/properties/${escapePointerSeg(pk)}`, depth + 1, active, errors)) {
              ok = false;
            }
          }
        }
      }
      if (node.additionalProperties !== null) {
        const knownProps = node.properties || Object.create(null);
        for (const k of keys) {
          if (!Object.prototype.hasOwnProperty.call(knownProps, k)) {
            const childPath = `${instPath}/${escapePointerSeg(k)}`;
            if (!validateInstance(cs, node.additionalProperties, inst[k], getId, childPath, `${schemaPath || "#"}/additionalProperties`, depth + 1, active, errors)) {
              ok = false;
            }
          }
        }
      }
    }

    if (node.allOf !== null) {
      for (let idx = 0; idx < node.allOf.length; idx++) {
        if (!validateInstance(cs, node.allOf[idx], inst, getId, instPath, `${schemaPath || "#"}/allOf/${idx}`, depth + 1, active, errors)) {
          ok = false;
        }
      }
    }

    if (node.anyOf !== null) {
      let anyMatched = false;
      for (let idx = 0; idx < node.anyOf.length; idx++) {
        const branchErrs = [];
        if (validateInstance(cs, node.anyOf[idx], inst, getId, instPath, `${schemaPath || "#"}/anyOf/${idx}`, depth + 1, active, branchErrs)) {
          anyMatched = true;
          break;
        }
      }
      if (!anyMatched) addErr("anyOf", "instance did not match any schema in anyOf");
    }

    if (node.oneOf !== null) {
      let matchCount = 0;
      for (let idx = 0; idx < node.oneOf.length; idx++) {
        const branchErrs = [];
        if (validateInstance(cs, node.oneOf[idx], inst, getId, instPath, `${schemaPath || "#"}/oneOf/${idx}`, depth + 1, active, branchErrs)) {
          matchCount++;
        }
      }
      if (matchCount !== 1) addErr("oneOf", `expected exactly 1 matching schema in oneOf, matched ${matchCount}`);
    }

    if (node.notNode !== null) {
      const notErrs = [];
      if (validateInstance(cs, node.notNode, inst, getId, instPath, `${schemaPath || "#"}/not`, depth + 1, active, notErrs)) {
        addErr("not", "instance matched forbidden schema under 'not'");
      }
    }

    if (node.ifNode !== null) {
      const ifErrs = [];
      const ifOk = validateInstance(cs, node.ifNode, inst, getId, instPath, `${schemaPath || "#"}/if`, depth + 1, active, ifErrs);
      if (ifOk && node.thenNode !== null) {
        if (!validateInstance(cs, node.thenNode, inst, getId, instPath, `${schemaPath || "#"}/then`, depth + 1, active, errors)) {
          ok = false;
        }
      } else if (!ifOk && node.elseNode !== null) {
        if (!validateInstance(cs, node.elseNode, inst, getId, instPath, `${schemaPath || "#"}/else`, depth + 1, active, errors)) {
          ok = false;
        }
      }
    }

    return ok;
  } finally {
    active.delete(stateKey);
  }
}

const VALIDATE_KEYS = new Set(["schema", "instance"]);

function runValidateSchema(rawReq) {
  const req = expectObj(rawReq, "ValidateSchemaRequest", VALIDATE_KEYS, VALIDATE_KEYS);
  const cs = new CompiledSchema(req.schema);
  const errors = [];
  const getId = assignInstanceIds(req.instance);
  const valid = validateInstance(cs, cs.rootId, req.instance, getId, "", "#", 0, new Set(), errors);
  return [
    {
      version: SCHEMA_VERSION,
      valid,
      error_count: errors.length,
      errors,
    },
    valid ? 0 : 1,
  ];
}

// ---------------------------------------------------------------------------
// Combined Gate
// ---------------------------------------------------------------------------

const GATE_KEYS = new Set(["budget", "retry", "schema"]);

function runGate(rawReq) {
  const req = expectObj(rawReq, "GateRequest", GATE_KEYS);
  const bRaw = req.budget !== undefined ? req.budget : null;
  const rRaw = req.retry !== undefined ? req.retry : null;
  const sRaw = req.schema !== undefined ? req.schema : null;
  if (bRaw === null && rRaw === null && sRaw === null) {
    throw new InputError("GateRequest requires at least one non-null section (budget, retry, or schema)");
  }
  const reasons = [];
  let budgetReport = null;
  let budgetPassed = true;
  if (bRaw !== null) {
    [budgetReport] = runBudget(bRaw);
    budgetPassed = Boolean(budgetReport.allowed);
    if (!budgetPassed && budgetReport.denied_reason) {
      reasons.push(`budget: ${budgetReport.denied_reason}`);
    }
  }

  let retryDecision = null;
  let retryPassed = true;
  if (rRaw !== null) {
    [retryDecision] = runRetryCheck(rRaw);
    const fk = rRaw.failure_kind;
    const hs = rRaw.http_status instanceof DecimalRepr ? rRaw.http_status.toBigIntExact() : -1n;
    if (fk === "none" && hs === 0n) {
      retryPassed = retryDecision.next_circuit_state.state !== "OPEN";
    } else {
      retryPassed = Boolean(retryDecision.allow_retry);
    }
    if (!retryPassed) {
      reasons.push(`retry: ${retryDecision.reason}`);
    }
  }

  let schemaReport = null;
  let schemaPassed = true;
  if (sRaw !== null) {
    [schemaReport] = runValidateSchema(sRaw);
    schemaPassed = Boolean(schemaReport.valid);
    if (!schemaPassed) {
      reasons.push(`schema: ${schemaReport.error_count} validation error(s)`);
    }
  }

  const passed = budgetPassed && retryPassed && schemaPassed;
  return [
    {
      version: SCHEMA_VERSION,
      passed,
      budget_passed: budgetPassed,
      retry_passed: retryPassed,
      schema_passed: schemaPassed,
      budget_report: budgetReport,
      retry_decision: retryDecision,
      schema_report: schemaReport,
      reasons,
    },
    passed ? 0 : 1,
  ];
}

// ---------------------------------------------------------------------------
// Session & CLI Entrypoint
// ---------------------------------------------------------------------------

function dispatchSessionRequest(rawReq) {
  if (!isPlainObj(rawReq)) throw new InputError("SessionRequest must be a JSON object");
  if (!Object.prototype.hasOwnProperty.call(rawReq, "op")) {
    throw new InputError("SessionRequest missing required field 'op'");
  }
  const op = expectStr(rawReq.op, "op");
  let reqId = null;
  if (rawReq.id !== undefined && rawReq.id !== null) {
    if (typeof rawReq.id === "string") {
      reqId = rawReq.id;
    } else if (rawReq.id instanceof DecimalRepr && rawReq.id.isInteger()) {
      const bv = rawReq.id.toBigIntExact();
      if (bv === null) throw new InputError("SessionRequest.id integer out of range");
      reqId = bv;
    } else {
      throw new InputError("SessionRequest.id must be string, integer, or null");
    }
  }

  const inner = Object.create(null);
  for (const k of Object.keys(rawReq)) {
    if (k !== "op" && k !== "id") inner[k] = rawReq[k];
  }

  let res, code;
  if (op === "budget") [res, code] = runBudget(inner);
  else if (op === "retry-check") [res, code] = runRetryCheck(inner);
  else if (op === "validate-schema") [res, code] = runValidateSchema(inner);
  else if (op === "gate") [res, code] = runGate(inner);
  else throw new InputError(`Unknown session op: ${op}`);
  return [res, code, reqId];
}

function decodeStrictUtf8(buf) {
  try {
    const dec = new TextDecoder("utf-8", { fatal: true });
    return dec.decode(buf);
  } catch {
    throw new InputError("invalid UTF-8 input");
  }
}

function runOneshot(subcmd) {
  const chunks = [];
  let total = 0;
  const tmp = Buffer.allocUnsafe(65536);
  while (true) {
    let n = 0;
    try {
      n = fs.readSync(0, tmp, 0, tmp.length, null);
    } catch (err) {
      if (err.code === "EAGAIN") continue;
      break;
    }
    if (n === 0) break;
    total += n;
    if (total > MAX_INPUT_BYTES) {
      process.stdout.write(jsonStringifySafe({ ok: false, exit_code: 2, error: `input exceeds ${MAX_INPUT_BYTES} byte limit` }) + "\n");
      return 2;
    }
    chunks.push(Buffer.from(tmp.subarray(0, n)));
  }
  const rawBuf = Buffer.concat(chunks, total);
  try {
    const rawStr = decodeStrictUtf8(rawBuf);
    const val = parseStrictJsonValue(rawStr);
    let res, code;
    if (subcmd === null) [res, code] = dispatchSessionRequest(val);
    else if (subcmd === "budget") [res, code] = runBudget(val);
    else if (subcmd === "retry-check") [res, code] = runRetryCheck(val);
    else if (subcmd === "validate-schema") [res, code] = runValidateSchema(val);
    else if (subcmd === "gate") [res, code] = runGate(val);
    else throw new InputError(`Unknown subcommand: ${subcmd}`);
    process.stdout.write(jsonStringifySafe(res) + "\n");
    return code;
  } catch (err) {
    process.stdout.write(jsonStringifySafe({ ok: false, exit_code: 2, error: err.message }) + "\n");
    return 2;
  }
}

function runSession() {
  const bufCap = Buffer.allocUnsafe(65536);
  let carry = Buffer.alloc(0);
  let oversized = false;

  function processLine(lineBuf) {
    let end = lineBuf.length;
    if (end > 0 && lineBuf[end - 1] === 13) end--;
    const cleanBuf = lineBuf.subarray(0, end);
    if (cleanBuf.length > MAX_INPUT_BYTES) {
      process.stdout.write(
        jsonStringifySafe({ ok: false, exit_code: 2, error: `session line exceeds ${MAX_INPUT_BYTES} byte limit` }) + "\n"
      );
      return;
    }
    try {
      const lineStr = decodeStrictUtf8(cleanBuf);
      const val = parseStrictJsonValue(lineStr);
      const [res, code, reqId] = dispatchSessionRequest(val);
      const env = { ok: code === 0, exit_code: code, result: res };
      if (reqId !== null) env.id = reqId;
      process.stdout.write(jsonStringifySafe(env) + "\n");
    } catch (err) {
      process.stdout.write(jsonStringifySafe({ ok: false, exit_code: 2, error: err.message }) + "\n");
    }
  }

  while (true) {
    let n = 0;
    try {
      n = fs.readSync(0, bufCap, 0, bufCap.length, null);
    } catch (err) {
      if (err.code === "EAGAIN") continue;
      break;
    }
    if (n === 0) break;
    let chunk = bufCap.subarray(0, n);
    let offset = 0;
    while (offset < chunk.length) {
      const nlIdx = chunk.indexOf(10, offset);
      if (nlIdx === -1) {
        if (!oversized) {
          const rem = chunk.subarray(offset);
          if (carry.length + rem.length > MAX_INPUT_BYTES + 1) {
            oversized = true;
            carry = Buffer.alloc(0);
          } else {
            carry = Buffer.concat([carry, rem]);
          }
        }
        break;
      }
      if (oversized) {
        oversized = false;
        carry = Buffer.alloc(0);
        process.stdout.write(
          jsonStringifySafe({ ok: false, exit_code: 2, error: `session line exceeds ${MAX_INPUT_BYTES} byte limit` }) + "\n"
        );
      } else {
        const linePart = chunk.subarray(offset, nlIdx);
        const fullLine = carry.length > 0 ? Buffer.concat([carry, linePart]) : linePart;
        carry = Buffer.alloc(0);
        processLine(fullLine);
      }
      offset = nlIdx + 1;
    }
  }
  if (oversized) {
    process.stdout.write(
      jsonStringifySafe({ ok: false, exit_code: 2, error: `session line exceeds ${MAX_INPUT_BYTES} byte limit` }) + "\n"
    );
  } else if (carry.length > 0) {
    processLine(carry);
  }
  return 0;
}

const args = process.argv.slice(2);
if (args.length === 1 && args[0] === "--session") {
  process.exit(runSession());
} else if (args.length === 0) {
  process.exit(runOneshot(null));
} else if (args.length === 1 && ["budget", "retry-check", "validate-schema", "gate"].includes(args[0])) {
  process.exit(runOneshot(args[0]));
} else {
  process.stdout.write(
    jsonStringifySafe({ ok: false, exit_code: 2, error: "usage: baseline.mjs [--session | budget | retry-check | validate-schema | gate]" }) + "\n"
  );
  process.exit(2);
}
