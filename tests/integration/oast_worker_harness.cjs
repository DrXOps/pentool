// Route-level checker for the OAST collaborator worker module (src/oast/routes.ts).
//
// Run by tests/integration/test_oast_worker_routes.py:
//   node oast_worker_harness.cjs <bundled worker.cjs> <src/oast/schema.sql>
//
// No network, no wrangler: the bundled worker is driven in-process with a KV stub
// for licence records and a D1 shim backed by node:sqlite (in-memory) seeded from
// the real src/oast/schema.sql, so the SQL in the routes is exercised verbatim.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");

const bundlePath = process.argv[2];
const schemaPath = process.argv[3];
if (!bundlePath || !schemaPath) {
  console.error("usage: node oast_worker_harness.cjs <worker.cjs> <schema.sql>");
  process.exit(2);
}

let DatabaseSync;
try {
  ({ DatabaseSync } = require("node:sqlite"));
} catch (error) {
  console.error("node:sqlite is unavailable:", error.message);
  process.exit(2);
}

const mod = require(bundlePath);
const worker = mod.default || mod;

const HOST = "collab.pentool.pro";
const CAPTURE_URL_BASE = "https://collab.pentool.pro/api/collab/oast/c/";
const TOKEN_PATTERN = /^[0-9a-f]{32}$/;

// ── stubs ────────────────────────────────────────────────────────────────────

class KV {
  constructor() {
    this.data = new Map();
  }
  async get(key) {
    return this.data.has(key) ? this.data.get(key) : null;
  }
  async put(key, value) {
    this.data.set(key, value);
  }
  async delete(key) {
    this.data.delete(key);
  }
  async list({ prefix = "" } = {}) {
    return {
      keys: [...this.data.keys()]
        .filter((k) => k.startsWith(prefix))
        .map((name) => ({ name })),
      list_complete: true,
    };
  }
}

/** The subset of the D1 binding the routes use, over a real SQLite file. */
class D1Shim {
  constructor(schema) {
    this.db = new DatabaseSync(":memory:");
    this.db.exec(fs.readFileSync(schema, "utf8"));
  }
  prepare(sql) {
    const db = this.db;
    let params = [];
    const api = {
      bind(...values) {
        params = values;
        return api;
      },
      async first() {
        const row = db.prepare(sql).get(...params);
        return row ? { ...row } : null;
      },
      async all() {
        const rows = db.prepare(sql).all(...params);
        return { results: rows.map((r) => ({ ...r })), success: true };
      },
      async run() {
        const info = db.prepare(sql).run(...params);
        return { success: true, meta: { changes: Number(info.changes) } };
      },
    };
    return api;
  }
}

function seedLicence(kv, key, record) {
  kv.data.set(`key:${key}`, JSON.stringify(record));
}

function licence(key, plan, features, machineIds = []) {
  return {
    key,
    plan,
    features,
    expires_at: null,
    revoked: false,
    machine_ids: machineIds,
  };
}

async function call(env, path, { method = "GET", headers = {}, body, host = HOST } = {}) {
  const init = { method, headers: { ...headers } };
  if (body !== undefined) {
    init.body = typeof body === "string" ? body : JSON.stringify(body);
  }
  return worker.fetch(new Request(`https://${host}${path}`, init), env);
}

function bearer(key) {
  return { Authorization: `Bearer ${key}` };
}

async function issueToken(env, key) {
  const res = await call(env, "/api/collab/oast/token", { method: "POST", headers: bearer(key) });
  assert.equal(res.status, 200, `token issue for ${key} should be 200`);
  const data = await res.json();
  assert.match(data.token, TOKEN_PATTERN, "token must be 32 lowercase hex chars");
  assert.equal(data.url, `${CAPTURE_URL_BASE}${data.token}`);
  return data;
}

// ── checks ───────────────────────────────────────────────────────────────────

async function main() {
  const kv = new KV();
  const db = new D1Shim(schemaPath);
  const env = { LICENSE_KEYS: kv, COLLAB_DB: db, ADMIN_TOKEN: "secret" };

  const PRO_KEY = "PTOOL-TEST-PRO-0001";
  const OTHER_PRO_KEY = "PTOOL-TEST-PRO-0002";
  const TEAM_ONLY_KEY = "PTOOL-TEST-TEAM-0001";
  const MACHINE_PRO_KEY = "PTOOL-TEST-PRO-0003";
  seedLicence(kv, PRO_KEY, licence(PRO_KEY, "pro", ["scanner_pro"]));
  seedLicence(kv, OTHER_PRO_KEY, licence(OTHER_PRO_KEY, "pro", ["scanner_pro"]));
  // A legacy team key without scanner_pro: OAST is gated on scanner_pro, not team_collab.
  seedLicence(kv, TEAM_ONLY_KEY, licence(TEAM_ONLY_KEY, "team", ["team_collab"]));
  seedLicence(kv, MACHINE_PRO_KEY, licence(MACHINE_PRO_KEY, "pro", ["scanner_pro"], ["machine-a"]));

  // 1. token route requires a Bearer licence key.
  let res = await call(env, "/api/collab/oast/token", { method: "POST" });
  assert.equal(res.status, 401);
  assert.deepEqual(await res.json(), { error: "unauthorized" });
  res = await call(env, "/api/collab/oast/token", {
    method: "POST",
    headers: { Authorization: "Bearer PTOOL-NOT-A-REAL-KEY" },
  });
  assert.equal(res.status, 401);

  // 2. PRO gate: scanner_pro (or plan pro), not team_collab.
  res = await call(env, "/api/collab/oast/token", { method: "POST", headers: bearer(TEAM_ONLY_KEY) });
  assert.equal(res.status, 403);
  assert.deepEqual(await res.json(), { error: "oast_not_enabled" });

  // 3. token issue: shape, url, stability, and the licence key never echoed.
  const pro = await issueToken(env, PRO_KEY);
  const proAgain = await issueToken(env, PRO_KEY);
  assert.equal(proAgain.token, pro.token, "POST /token must be idempotent per licence");
  const tokenWire = JSON.stringify(pro);
  assert.ok(!tokenWire.includes(PRO_KEY), "licence key must never appear in the token response");
  assert.ok(!pro.url.includes(PRO_KEY), "licence key must never appear in the capture URL");

  // 3b. X-Machine-Id check is the same as the collab router's.
  res = await call(env, "/api/collab/oast/token", {
    method: "POST",
    headers: { ...bearer(MACHINE_PRO_KEY), "X-Machine-Id": "machine-b" },
  });
  assert.equal(res.status, 401);
  assert.deepEqual(await res.json(), { error: "machine_not_activated" });
  res = await call(env, "/api/collab/oast/token", {
    method: "POST",
    headers: { ...bearer(MACHINE_PRO_KEY), "X-Machine-Id": "machine-a" },
  });
  assert.equal(res.status, 200);

  // 4. host guard: only collab.pentool.pro (and localhost for dev).
  res = await call(env, "/api/collab/oast/token", {
    method: "POST",
    headers: bearer(PRO_KEY),
    host: "evil.example.com",
  });
  assert.equal(res.status, 404);

  // 5. unknown oast paths and wrong methods fall through to 404.
  res = await call(env, "/api/collab/oast/nope", { headers: bearer(PRO_KEY) });
  assert.equal(res.status, 404);
  res = await call(env, "/api/collab/oast/token", { method: "GET", headers: bearer(PRO_KEY) });
  assert.equal(res.status, 404);

  // 6. capture route: token shape and existence.
  res = await call(env, "/api/collab/oast/c/not-a-token");
  assert.equal(res.status, 400);
  res = await call(env, "/api/collab/oast/c/0123456789abcdef0123456789abcdef");
  assert.equal(res.status, 404, "a well-formed but unknown token must not be stored");
  res = await call(env, `/api/collab/oast/c/${pro.token}`, { method: "DELETE" });
  assert.equal(res.status, 404);

  // 7. capture: GET and POST are recorded, answer 204 with an empty body.
  const capturePath = `${CAPTURE_URL_BASE}${pro.token}`;
  res = await worker.fetch(
    new Request(`${capturePath}?p=ssrf-abc123`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "203.0.113.9", "User-Agent": "curl/8.5.0" },
    }),
    env,
  );
  assert.equal(res.status, 204);
  assert.equal(await res.text(), "", "capture must not return any body");
  res = await worker.fetch(
    new Request(`${capturePath}?x=1`, {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.10", "User-Agent": "wget/1.21", "Content-Type": "text/plain" },
      body: "probe-body=should-not-be-stored",
    }),
    env,
  );
  assert.equal(res.status, 204);

  // 8. interactions: auth, shape, ordering, since cursor, key isolation.
  res = await call(env, "/api/collab/oast/interactions?since=0");
  assert.equal(res.status, 401);
  res = await call(env, "/api/collab/oast/interactions?since=0", {
    headers: bearer(TEAM_ONLY_KEY),
  });
  assert.equal(res.status, 403);

  res = await call(env, "/api/collab/oast/interactions?since=0", { headers: bearer(PRO_KEY) });
  assert.equal(res.status, 200);
  let data = await res.json();
  assert.deepEqual(Object.keys(data).sort(), ["items", "last_id"]);
  assert.equal(data.items.length, 2);
  const [getItem, postItem] = data.items;
  for (const item of data.items) {
    assert.deepEqual(
      Object.keys(item).sort(),
      ["id", "ip", "method", "path", "query", "ts", "ua"],
      "interaction item shape must match the design §3",
    );
    assert.equal(typeof item.id, "number");
    assert.equal(typeof item.ts, "number");
    assert.equal(item.path, `/api/collab/oast/c/${pro.token}`);
    assert.ok(!JSON.stringify(item).includes("probe-body"), "request body must never be stored");
  }
  assert.equal(getItem.method, "GET");
  assert.equal(getItem.query, "p=ssrf-abc123");
  assert.equal(getItem.ip, "203.0.113.9");
  assert.equal(getItem.ua, "curl/8.5.0");
  assert.equal(postItem.method, "POST");
  assert.equal(postItem.query, "x=1");
  assert.equal(postItem.ip, "203.0.113.10");
  assert.equal(postItem.ua, "wget/1.21");
  assert.ok(getItem.id < postItem.id, "items are ordered by id");
  assert.equal(data.last_id, postItem.id);

  res = await call(env, `/api/collab/oast/interactions?since=${data.last_id}`, {
    headers: bearer(PRO_KEY),
  });
  data = await res.json();
  assert.deepEqual(data, { items: [], last_id: postItem.id }, "since is exclusive");

  // Another licence sees only its own token's interactions.
  const other = await issueToken(env, OTHER_PRO_KEY);
  assert.notEqual(other.token, pro.token);
  res = await call(env, "/api/collab/oast/interactions?since=0", { headers: bearer(OTHER_PRO_KEY) });
  assert.deepEqual(await res.json(), { items: [], last_id: 0 });
  res = await worker.fetch(new Request(`${CAPTURE_URL_BASE}${other.token}?p=other`), env);
  assert.equal(res.status, 204);
  res = await call(env, "/api/collab/oast/interactions?since=0", { headers: bearer(PRO_KEY) });
  data = await res.json();
  assert.equal(data.items.length, 2, "a foreign capture must not leak into this licence's list");

  // 9. truncation: query <= 2 KB, ua bounded, control characters stripped.
  const longQuery = `p=${"a".repeat(3000)}`;
  // HTAB is the one control character the Fetch spec still allows in a header value.
  const longUa = `agent\twith-tab ${"b".repeat(2000)}`;
  res = await worker.fetch(
    new Request(`https://${HOST}/api/collab/oast/c/${pro.token}?${longQuery}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "203.0.113.11", "User-Agent": longUa },
    }),
    env,
  );
  assert.equal(res.status, 204);
  res = await call(env, `/api/collab/oast/interactions?since=${postItem.id}`, {
    headers: bearer(PRO_KEY),
  });
  data = await res.json();
  assert.equal(data.items.length, 1);
  const longItem = data.items[0];
  assert.ok(longItem.query.length <= 2048, `query must be cut to 2 KB, got ${longItem.query.length}`);
  assert.ok(longItem.query.startsWith("p=aaaa"), "truncation keeps the start of the query");
  assert.ok(longItem.ua.length <= 512, `ua must be bounded, got ${longItem.ua.length}`);
  assert.ok(!/[\u0000-\u001f\u007f]/.test(longItem.ua), "control characters must not reach the stored ua");

  // 10. rate limit: 60 captures per minute per token, then 429.
  const RATE_KEY = "PTOOL-TEST-PRO-0004";
  seedLicence(kv, RATE_KEY, licence(RATE_KEY, "pro", ["scanner_pro"]));
  const rate = await issueToken(env, RATE_KEY);
  for (let i = 0; i < 60; i++) {
    res = await worker.fetch(new Request(`${CAPTURE_URL_BASE}${rate.token}?p=${i}`), env);
    assert.equal(res.status, 204, `capture ${i} should be accepted`);
  }
  res = await worker.fetch(new Request(`${CAPTURE_URL_BASE}${rate.token}?p=over`), env);
  assert.equal(res.status, 429, "the 61st capture within a minute is rate limited");
  res = await call(env, "/api/collab/oast/interactions?since=0&limit=500", {
    headers: bearer(RATE_KEY),
  });
  data = await res.json();
  assert.equal(data.items.length, 60, "a rate-limited capture must not be stored");

  // 11. retention: after an insert only the newest 5000 rows for that token remain.
  const RET_KEY = "PTOOL-TEST-PRO-0005";
  seedLicence(kv, RET_KEY, licence(RET_KEY, "pro", ["scanner_pro"]));
  const ret = await issueToken(env, RET_KEY);
  const oldTs = Date.now() - 120_000; // outside the rate-limit window
  const insertOld = db.db.prepare(
    "INSERT INTO oast_interactions (token, ts, method, path, query, ip, ua) VALUES (?, ?, 'GET', '/old', '', '', '')",
  );
  let firstOldId = 0;
  for (let i = 0; i < 5000; i++) {
    const info = insertOld.run(ret.token, oldTs);
    if (i === 0) firstOldId = Number(info.lastInsertRowid);
  }
  res = await worker.fetch(new Request(`${CAPTURE_URL_BASE}${ret.token}?p=newest`), env);
  assert.equal(res.status, 204);
  const count = db.db
    .prepare("SELECT COUNT(*) AS n, MIN(id) AS low FROM oast_interactions WHERE token = ?")
    .get(ret.token);
  assert.equal(Number(count.n), 5000, "retention keeps exactly the last 5000 interactions");
  assert.equal(Number(count.low), firstOldId + 1, "the oldest interaction is the one dropped");

  // 12. the existing collab router still handles /api/collab/* that is not oast.
  res = await call(env, "/api/collab/rooms/abc/events");
  assert.equal(res.status, 401, "/api/collab/rooms/* must still reach the collab router");
  res = await call({ LICENSE_KEYS: kv }, "/api/collab/oast/token", {
    method: "POST",
    headers: bearer(PRO_KEY),
  });
  assert.equal(res.status, 503);
  assert.deepEqual(await res.json(), { error: "collab_not_configured" });

  console.log("OAST worker routes: OK");
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
