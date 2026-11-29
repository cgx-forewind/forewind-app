// Reference backend for the Team CGX frontend. Zero dependencies (Node 18+).
//   node backend/server.mjs                    → empty snapshot (UI shows empty states)
//   BACKEND_SAMPLE=1 node backend/server.mjs   → serves backend/sample/snapshot.sample.json
// Wire real data in db.mjs and the AI model in model.mjs. Contract: backend/openapi.yaml.
import { createServer } from "node:http";
import * as db from "./db.mjs";
import * as model from "./model.mjs";

const port = Number(process.env.BACKEND_PORT || 8787);
// CORS is only needed when the browser calls this server directly (local dev: VITE_API_BASE_URL=http://localhost:8787).
// Behind server.mjs (/api/engine proxy) requests are same-origin. Lock CORS_ORIGIN down in production.
const cors = { "access-control-allow-origin": process.env.CORS_ORIGIN ?? "*", "access-control-allow-headers": "authorization, content-type", "access-control-allow-methods": "GET, POST, OPTIONS" };
const send = (res, code, body) => {
  res.writeHead(code, { "content-type": "application/json", "cache-control": "no-store", ...cors });
  res.end(body === undefined ? undefined : JSON.stringify(body));
};
const readJson = async (req) => {
  const c = [];
  for await (const x of req) c.push(x);
  try { return c.length ? JSON.parse(Buffer.concat(c).toString()) : {}; } catch { return {}; }
};
/** Identify the caller. Databricks Apps forwards X-Forwarded-Email; locally use a bearer token. TODO: verify & map to role. */
const identify = (req) => ({
  email: req.headers["x-forwarded-email"] ?? null,
  token: req.headers["x-forwarded-access-token"] ?? (req.headers.authorization ?? "").replace(/^Bearer /, "") ?? null,
});

createServer(async (req, res) => {
  const url = new URL(req.url ?? "/", "http://x");
  const p = url.pathname.replace(/^\/api\/engine/, "");
  const user = identify(req);
  if (req.method === "OPTIONS") { res.writeHead(204, cors); return res.end(); }
  try {
    if (req.method === "GET" && p === "/snapshot") return send(res, 200, await db.loadSnapshot(user));
    let m;
    if (req.method === "GET" && (m = p.match(/^\/turbines\/([^/]+)\/telemetry$/))) return send(res, 200, await db.loadTelemetry(m[1], Number(url.searchParams.get("hours") ?? 96), user));
    if (req.method === "GET" && p === "/reports") return send(res, 200, await db.loadReports(user));
    if (req.method === "POST") {
      const body = await readJson(req);
      if (p === "/assistant") return send(res, 200, await model.chat(body, user));
      const routes = [
        [/^\/plans\/approve$/, (b) => db.approvePlan(b.windowId, user)],
        [/^\/plans\/reject$/, (b) => db.rejectPlan(b.reason, user)],
        [/^\/assignments\/([^/]+)\/accept$/, (b, id) => db.acceptAssignment(id, user)],
        [/^\/assignments\/([^/]+)\/decline$/, (b, id) => db.declineAssignment(id, b.reason, user)],
        [/^\/assignments\/([^/]+)\/advance$/, (b, id) => db.advanceAssignment(id, b.status, b.clearance, user)],
        [/^\/assignments\/([^/]+)\/complete$/, (b, id) => db.completeAssignment(id, b, user)],
        [/^\/calls\/respond$/, (b) => db.respondToCall(b.action, user)],
        [/^\/notices\/([^/]+)\/read$/, (b, id) => db.markNoticeRead(id, user)],
      ];
      for (const [re, fn] of routes) {
        const mm = p.match(re);
        if (mm) { await fn(body, mm[1]); return send(res, 204); }
      }
    }
    send(res, 404, { error: `No route ${req.method} ${p}` });
  } catch (e) {
    send(res, e.status ?? 500, { error: e.message });
  }
}).listen(port, () => console.log(`CGX backend on :${port} (${process.env.BACKEND_SAMPLE ? "sample data" : "empty"})`));
