#!/usr/bin/env node
/**
 * Zero-dependency dev orchestrator for Joblign.
 *
 * `npm run dev`       — boots the FastAPI backend (serves the static UI in
 *                       static/) on http://localhost:8080.
 * `npm run dev:backend`  — backend only (same port).
 * `npm run dev:frontend` — static-only server on http://localhost:8081
 *                          (index.html and assets; /api calls will not work).
 *
 * Reads .env from the repo root (the backend also loads it itself) and
 * forwards it to the backend process. If DATABASE_URL is unset the backend
 * falls back to a local SQLite file (backend/job_tracker.db) — no Postgres
 * needed for local development.
 *
 * AUTH DEFAULT: `npm run dev` runs the LOCAL TEST USER (no Auth0): a
 * `AUTH_DISABLED=true` backend that auto-provisions a shared test account
 * (backend/auth.py) backed by the local SQLite DB. Override precedence:
 *   1. JOBLIGN_DEV_REAL_AUTH=1  → AUTH_DISABLED=false (real Auth0 flow;
 *      requires localhost:8080 in the Auth0 app's Allowed Callback URLs,
 *      which is NOT the case today — add it in the Auth0 dashboard first).
 *   2. AUTH_DISABLED set in your shell or .env → used as-is.
 *   3. Otherwise → AUTH_DISABLED=true (local test user). Never in production:
 *      prod runs under Docker, not through this script.
 */
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { existsSync, readFileSync, statSync } from "node:fs";
import { extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(fileURLToPath(new URL(".", import.meta.url)), "..");
const BACKEND_DIR = join(ROOT, "backend");
const STATIC_DIR = join(ROOT, "static");
const VENV_PY = join(BACKEND_DIR, "venv", "bin", "python");
const BACKEND_PORT = Number(process.env.PORT || 8080);
const FRONTEND_PORT = Number(process.env.FRONTEND_PORT || 8081);

const log = (...a) => console.log(`[dev] ${a.join(" ")}`);
const die = (msg) => {
  console.error(`\n[dev] ✗ ${msg}`);
  process.exit(1);
};

// ---- Lightweight .env loader (KEY=VALUE lines; comments ignored). --------
function loadDotEnv() {
  const file = join(ROOT, ".env");
  const env = {};
  if (!existsSync(file)) return env;
  for (const line of readFileSync(file, "utf8").split("\n")) {
    const m = line.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$/);
    if (m) env[m[1]] = m[2].replace(/^["']|["']$/g, "");
  }
  return env;
}

// ---- Backend ------------------------------------------------------------
function checkPrereqs() {
  if (!existsSync(VENV_PY)) {
    die(`backend/venv is missing (${VENV_PY} not found).\n` +
        `  Run:  cd backend && python3.12 -m venv venv && ./venv/bin/pip install -r requirements.txt\n` +
        `  (python3.12 is required — pydantic-core cannot build on 3.13+.)`);
  }
  if (!existsSync(join(BACKEND_DIR, "main.py"))) die("backend/main.py not found.");
  if (!existsSync(join(STATIC_DIR, "index.html"))) die("static/index.html not found.");
}

function startBackend(label) {
  const dotenv = loadDotEnv();
  if (dotenv.DATABASE_URL) {
    log("backend DB: DATABASE_URL from .env (Postgres).");
  } else {
    log("backend DB: DATABASE_URL not set in .env → SQLite fallback (local dev).");
  }
  // Local test-user auth by default; see the header for the precedence rules.
  const resolved = { ...process.env, ...dotenv };
  const realAuthRequested = /^(1|true|yes)$/i.test(String(resolved.JOBLIGN_DEV_REAL_AUTH || ""));
  let auth_disabled;
  if (realAuthRequested) {
    auth_disabled = "false";
  } else if (resolved.AUTH_DISABLED !== undefined && resolved.AUTH_DISABLED !== "") {
    auth_disabled = resolved.AUTH_DISABLED;
  } else {
    auth_disabled = "true";
  }
  delete resolved.JOBLIGN_DEV_REAL_AUTH; // backend doesn't need it; keep env clean
  if (auth_disabled === "true") {
    log("auth: LOCAL TEST USER (AUTH_DISABLED=true, auto-provisioned test account).");
  } else if (realAuthRequested) {
    log("auth: real Auth0 flow requested (JOBLIGN_DEV_REAL_AUTH).");
  } else {
    log("auth: real Auth0 flow (AUTH_DISABLED=false).");
  }
  const backend = spawn(VENV_PY, ["main.py"], {
    cwd: BACKEND_DIR,
    env: { ...resolved, PORT: String(BACKEND_PORT), PYTHONUNBUFFERED: "1", AUTH_DISABLED: auth_disabled },
    stdio: "inherit",
  });
  backend.on("exit", (code, sig) => {
    if (sig !== "SIGTERM" && !shuttingDown) die(`backend exited (code=${code} sig=${sig}).`);
  });
  return backend;
}

// ---- Static-only frontend server ---------------------------------------
const MIME = {
  ".html": "text/html", ".js": "text/javascript", ".css": "text/css",
  ".png": "image/png", ".webp": "image/webp", ".svg": "image/svg+xml",
  ".ico": "image/x-icon", ".json": "application/json",
};
function startFrontend() {
  const server = createServer((req, res) => {
    const rel = req.url.replace(/[?#].*$/, "");
    let path = join(STATIC_DIR, rel === "/" ? "index.html" : rel.replace(/^\//, ""));
    try {
      if (statSync(path).isDirectory()) path = join(path, "index.html");
      const body = readFileSync(path);
      res.writeHead(200, { "Content-Type": MIME[extname(path)] || "application/octet-stream" });
      res.end(body);
    } catch {
      // SPA fallback: any unknown path serves the UI shell.
      try {
        res.writeHead(200, { "Content-Type": "text/html" });
        res.end(readFileSync(join(STATIC_DIR, "index.html")));
      } catch {
        res.writeHead(404); res.end("static/index.html missing");
      }
    }
  });
  server.listen(FRONTEND_PORT, () =>
    log(`frontend (static only, no API): http://localhost:${FRONTEND_PORT}`));
  return server;
}

// ---- Wiring / signal handling -------------------------------------------
let shuttingDown = false;
const procs = [];

function runDev() {
  checkPrereqs();
  const backend = startBackend();
  procs.push(backend);
  log(`backend: http://localhost:${BACKEND_PORT}  (serves static/ UI at /)`);
  log(`health:  http://localhost:${BACKEND_PORT}/api/health`);
}

function teardown() {
  if (shuttingDown) return;
  shuttingDown = true;
  log("shutting down…");
  const p = procs.find((x) => typeof x.kill === "function" && x !== process);
  if (p && p.exitCode === null) p.kill("SIGTERM");
  const servers = procs.filter((x) => typeof x.close === "function");
  servers.forEach((s) => s.close());
  setTimeout(() => process.exit(0), 300);
}

const mode = process.argv[2] || "all";
switch (mode) {
  case "backend": checkPrereqs(); procs.push(startBackend()); log(`backend only: http://localhost:${BACKEND_PORT}`); break;
  case "frontend": procs.push(startFrontend()); break;
  case "all": default: runDev(); break;
}

process.on("SIGINT", teardown);
process.on("SIGTERM", teardown);
