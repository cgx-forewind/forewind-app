// Static server + thin reverse proxy for Databricks Apps (and any Node host).
// Serves ./dist with SPA fallback, and forwards /api/engine/* to BACKEND_URL (your engine API,
// see backend/openapi.yaml), passing through the caller's identity headers.
// If BACKEND_URL is unset it answers 501 so the UI shows a clear "backend not configured" state.
import { createServer } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(fileURLToPath(new URL(".", import.meta.url)), "dist");
const port = Number(process.env.DATABRICKS_APP_PORT || process.env.PORT || 8000);
const types = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
  ".json": "application/json", ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2",
};

createServer(async (req, res) => {
  const url = new URL(req.url ?? "/", "http://localhost");
  if (url.pathname === "/healthz") {
    res.writeHead(200, { "content-type": "application/json" });
    return res.end(JSON.stringify({ status: "ok", app: "team-cgx-connect" }));
  }
  // Engine gateway: /api/engine/* -> BACKEND_URL/*
  if (url.pathname.startsWith("/api/engine/")) {
    const base = process.env.BACKEND_URL;
    if (!base) {
      res.writeHead(501, { "content-type": "application/json" });
      return res.end(JSON.stringify({ error: "BACKEND_URL is not set. Point it at your engine API (see backend/openapi.yaml)." }));
    }
    try {
      const target = base.replace(/\/$/, "") + url.pathname.slice("/api/engine".length) + url.search;
      const headers = {};
      for (const k of ["content-type", "accept", "authorization", "x-forwarded-email", "x-forwarded-user", "x-forwarded-access-token", "x-forwarded-preferred-username"])
        if (req.headers[k]) headers[k] = req.headers[k];
      if (process.env.BACKEND_TOKEN && !headers.authorization) headers.authorization = `Bearer ${process.env.BACKEND_TOKEN}`;
      const chunks = [];
      for await (const c of req) chunks.push(c);
      const upstream = await fetch(target, { method: req.method, headers, body: ["GET", "HEAD"].includes(req.method ?? "GET") ? undefined : Buffer.concat(chunks) });
      res.writeHead(upstream.status, { "content-type": upstream.headers.get("content-type") ?? "application/json", "cache-control": "no-store" });
      return res.end(Buffer.from(await upstream.arrayBuffer()));
    } catch (e) {
      res.writeHead(502, { "content-type": "application/json" });
      return res.end(JSON.stringify({ error: `Backend unreachable: ${e.message}` }));
    }
  }
  let file = normalize(join(root, url.pathname === "/" ? "index.html" : url.pathname));
  if (!file.startsWith(root)) { res.writeHead(403); return res.end(); }
  try {
    if (!(await stat(file)).isFile()) throw new Error("nf");
  } catch {
    file = join(root, "index.html");
  }
  try {
    const body = await readFile(file);
    const cache = file.includes("/assets/") ? "public, max-age=31536000, immutable" : "no-cache";
    res.writeHead(200, { "content-type": types[extname(file)] ?? "application/octet-stream", "cache-control": cache });
    res.end(body);
  } catch {
    res.writeHead(500); res.end("Server error");
  }
}).listen(port, () => console.log(`Team CGX app listening on :${port}`));
