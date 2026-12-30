// Preview-only static server: serves this folder and forwards /api/* to the backend.
// The browser then calls same-origin /api paths, so it never needs localhost:8000.
import http from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL(".", import.meta.url));
const port = Number(process.env.PORT || 5173);
const apiTarget = new URL(process.env.API_TARGET || "http://127.0.0.1:8000");
const types = { ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png" };

http.createServer(async (req, res) => {
  if (req.url.startsWith("/api/")) {
    const upstream = http.request({ host: apiTarget.hostname, port: apiTarget.port, method: req.method,
      path: req.url, headers: { ...req.headers, host: apiTarget.host } }, (r) => {
      res.writeHead(r.statusCode, r.headers); r.pipe(res);
    });
    upstream.on("error", () => { res.writeHead(502, { "content-type": "application/json" });
      res.end(JSON.stringify({ detail: "Backend is not reachable" })); });
    req.pipe(upstream);
    return;
  }
  const path = normalize(decodeURIComponent(new URL(req.url, "http://x").pathname)).replace(/^\/+/, "") || "index.html";
  try {
    const body = await readFile(join(root, path));
    res.writeHead(200, { "content-type": types[extname(path)] || "application/octet-stream" });
    res.end(body);
  } catch {
    res.writeHead(404, { "content-type": "text/plain" }); res.end("Not found");
  }
}).listen(port, "0.0.0.0", () => console.log(`frontend preview on ${port}`));
