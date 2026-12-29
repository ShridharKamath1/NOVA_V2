"use strict";

const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");

const root = fs.realpathSync(__dirname);
const host = process.env.HOST || "127.0.0.1";
const port = Number.parseInt(process.env.PORT || "5173", 10);

// Strict allowlist prevents exposing .env, server.cjs, package.json, backups, or dotfiles.
const ALLOWED_FILES = new Map([
  ["/", { file: "index.html", type: "text/html; charset=utf-8", cache: "no-store" }],
  ["/index.html", { file: "index.html", type: "text/html; charset=utf-8", cache: "no-store" }],
  ["/src/App.jsx", { file: path.join("src", "App.jsx"), type: "application/javascript; charset=utf-8", cache: "no-store" }],
  ["/src/App.css", { file: path.join("src", "App.css"), type: "text/css; charset=utf-8", cache: "no-store" }],
  ["/public/nova_logo.png", { file: path.join("public", "nova_logo.png"), type: "image/png", cache: "public, max-age=3600" }],
]);

const CSP = [
  "default-src 'self'",
  // 'unsafe-inline' and 'unsafe-eval' are required by @babel/standalone browser JSX compilation.
  "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://unpkg.com",
  "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
  "font-src 'self' https://fonts.gstatic.com",
  "img-src 'self' data:",
  "connect-src 'self' http://127.0.0.1:8000 http://localhost:8000 https:",
  "object-src 'none'",
  "base-uri 'self'",
  "frame-ancestors 'none'",
  "form-action 'self'",
].join("; ");

const BASE_HEADERS = {
  "Content-Security-Policy": CSP,
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
  "Cross-Origin-Opener-Policy": "same-origin",
  "Cross-Origin-Resource-Policy": "same-origin",
};

// Simple bounded in-memory rate limiter (180 requests / minute per IP).
const RATE_LIMIT = 180;
const RATE_WINDOW_MS = 60_000;
const MAX_TRACKED_IPS = 5000;
const hits = new Map();

function checkRateLimit(ip) {
  const now = Date.now();
  if (hits.size > MAX_TRACKED_IPS) {
    for (const [k, v] of hits) {
      if (now > v.resetAt) hits.delete(k);
    }
    if (hits.size > MAX_TRACKED_IPS) hits.clear();
  }
  const entry = hits.get(ip);
  if (!entry || now > entry.resetAt) {
    hits.set(ip, { count: 1, resetAt: now + RATE_WINDOW_MS });
    return { allowed: true, retryAfter: 0 };
  }
  entry.count += 1;
  if (entry.count > RATE_LIMIT) {
    return { allowed: false, retryAfter: Math.max(1, Math.ceil((entry.resetAt - now) / 1000)) };
  }
  return { allowed: true, retryAfter: 0 };
}

function sendError(res, status, message, extraHeaders = {}) {
  res.writeHead(status, {
    ...BASE_HEADERS,
    "Content-Type": "text/plain; charset=utf-8",
    "Cache-Control": "no-store",
    ...extraHeaders,
  });
  res.end(message);
}

const server = http.createServer((req, res) => {
  res.removeHeader("X-Powered-By");

  const ip = req.socket?.remoteAddress || "unknown";
  const rl = checkRateLimit(ip);
  if (!rl.allowed) {
    sendError(res, 429, "Too many requests", { "Retry-After": String(rl.retryAfter) });
    return;
  }

  if (req.method !== "GET" && req.method !== "HEAD") {
    sendError(res, 405, "Method Not Allowed", { Allow: "GET, HEAD" });
    return;
  }

  let pathname;
  try {
    const rawUrl = req.url || "/";
    if (rawUrl.length > 512) {
      sendError(res, 400, "Bad Request");
      return;
    }
    pathname = decodeURIComponent(new URL(rawUrl, "http://127.0.0.1").pathname);
  } catch {
    sendError(res, 400, "Bad Request");
    return;
  }

  // Block null bytes, backslashes, traversal, or hidden files explicitly.
  if (pathname.includes("\0") || pathname.includes("\\") || pathname.includes("..") || /\/\.[^/]/.test(pathname)) {
    sendError(res, 403, "Forbidden");
    return;
  }

  const entry = ALLOWED_FILES.get(pathname);
  if (!entry) {
    sendError(res, 404, "Not found");
    return;
  }

  const targetPath = path.resolve(root, entry.file);
  if (!targetPath.startsWith(root + path.sep)) {
    sendError(res, 403, "Forbidden");
    return;
  }

  fs.realpath(targetPath, (realErr, realFile) => {
    if (realErr || !realFile.startsWith(root + path.sep)) {
      sendError(res, 404, "Not found");
      return;
    }
    fs.stat(realFile, (statErr, stats) => {
      if (statErr || !stats.isFile()) {
        sendError(res, 404, "Not found");
        return;
      }
      fs.readFile(realFile, (readErr, data) => {
        if (readErr) {
          sendError(res, 404, "Not found");
          return;
        }
        res.writeHead(200, {
          ...BASE_HEADERS,
          "Content-Type": entry.type,
          "Cache-Control": entry.cache,
          "Content-Length": data.length,
        });
        if (req.method === "HEAD") {
          res.end();
        } else {
          res.end(data);
        }
      });
    });
  });
});

server.on("clientError", (err, socket) => {
  if (socket.writable) {
    socket.end("HTTP/1.1 400 Bad Request\r\n\r\n");
  }
});

server.listen(port, host, () => {
  console.log(`NOVA frontend running at http://${host}:${port}`);
});
