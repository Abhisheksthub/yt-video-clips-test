// End-to-end test of the gateway Worker, run locally in workerd (Miniflare).
// The ORIGIN binding is wired to a REAL ReelForge backend started by this script, so the whole chain is exercised.
//   cd worker && npm install && npm test
import { Miniflare } from "miniflare";
import { spawn } from "node:child_process";
import { createHmac } from "node:crypto";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../..");
const SECRETS = { APP_PASSWORD: "correct horse battery", SESSION_SECRET: "sess-secret-123", ORIGIN_SECRET: "origin-secret-456" };
const PORT = 8791;
const BASE = "https://reelforge.test";

let passed = 0;
function check(cond, label) {
  console.log((cond ? "PASS  " : "FAIL  ") + label);
  if (!cond) { cleanup(); process.exit(1); }
  passed++;
}

// ---- real backend ----------------------------------------------------------
const data = mkdtempSync(join(tmpdir(), "rf-worker-test-"));
const jobId = "aaaaaaaaaaaa", clipId = "bbbbbbbbbbbb";
mkdirSync(join(data, "jobs", jobId, "clips"), { recursive: true });
const video = Buffer.alloc(5000, 7);
writeFileSync(join(data, "jobs", jobId, "clips", `${clipId}.mp4`), video);

const backend = spawn("python3", ["run.py"], {
  cwd: root,
  env: { ...process.env, PORT: String(PORT), DATA_DIR: data, ORIGIN_SECRET: SECRETS.ORIGIN_SECRET,
         GEMINI_API_KEY: "", GROQ_API_KEY: "", APP_PASSWORD: "", IG_USER_ID: "", IG_ACCESS_TOKEN: "" },
  stdio: "ignore",
});
let mf;
function cleanup() { try { backend.kill(); } catch {} try { mf?.dispose(); } catch {} }

const direct = (path, headers = {}) => fetch(`http://127.0.0.1:${PORT}${path}`, { headers });
for (let i = 0; i < 40; i++) {
  try { if ((await direct("/api/health", { "X-Origin-Secret": SECRETS.ORIGIN_SECRET })).ok) break; } catch {}
  await new Promise((r) => setTimeout(r, 500));
}

let backendUp = true;
async function originFn(req) {
  if (!backendUp) return new Response("error code: 1033", { status: 502, headers: { "Content-Type": "text/plain" } });
  const u = new URL(req.url);
  const headers = {};
  for (const h of ["x-origin-secret", "content-type", "accept", "range", "if-range", "if-none-match", "if-modified-since"]) {
    if (req.headers.get(h)) headers[h] = req.headers.get(h);
  }
  const init = { method: req.method, headers };
  if (req.method !== "GET" && req.method !== "HEAD") {
    init.body = req.body;
    init.duplex = "half";
  }
  return fetch(`http://127.0.0.1:${PORT}${u.pathname}${u.search}`, init);
}
const indexHtml = readFileSync(join(root, "static", "index.html"));
const editHtml = readFileSync(join(root, "static", "edit.html"));
const assetsFn = async (req) => {
  const p = new URL(req.url).pathname;
  const body = p.endsWith("edit.html") ? editHtml : indexHtml;
  return new Response(body, { headers: { "Content-Type": "text/html" } });
};

function makeWorker(bindings = SECRETS) {
  return new Miniflare({
    modules: [{ type: "ESModule", path: join(root, "worker/src/index.js") }],
    compatibilityDate: "2026-08-01",
    bindings,
    serviceBindings: { ORIGIN: originFn, ASSETS: assetsFn },
  });
}
mf = makeWorker();
const req = (path, init = {}) => mf.dispatchFetch(BASE + path, { redirect: "manual", ...init });

// ---- tests -------------------------------------------------------------------
check((await direct("/api/health")).status === 403, "backend refuses direct access without the origin secret");

let r = await req("/_ping");
check(r.status === 200, "/_ping is public");

r = await req("/");
check(r.status === 303 && r.headers.get("location") === "/login", "site redirects to /login when signed out");
r = await req("/api/health");
check(r.status === 401, "API returns 401 when signed out");
r = await req(`/media/${jobId}/${clipId}.mp4`);
check(r.status === 401, "media returns 401 when signed out");
r = await req("/login");
check(r.status === 200 && (await r.text()).includes("Sign in"), "login page renders");

const form = (pw) => ({ method: "POST", headers: { Origin: BASE, "Content-Type": "application/x-www-form-urlencoded" }, body: `password=${encodeURIComponent(pw)}` });
r = await req("/login", form("nope"));
check(r.status === 401, "wrong password rejected");
r = await req("/login", { ...form(SECRETS.APP_PASSWORD), headers: { Origin: "https://evil.example", "Content-Type": "application/x-www-form-urlencoded" } });
check(r.status === 403, "cross-site login POST blocked");

// Browsers can send "Origin: null" (strict referrer policy); same-origin must still work, cross-site must not.
const nullOrigin = (pw, site) => ({ method: "POST", headers: { Origin: "null", "Sec-Fetch-Site": site, "Content-Type": "application/x-www-form-urlencoded" }, body: `password=${encodeURIComponent(pw)}` });
r = await req("/login", nullOrigin(SECRETS.APP_PASSWORD, "cross-site"));
check(r.status === 403, "Origin:null + Sec-Fetch-Site cross-site blocked");
r = await req("/login", nullOrigin(SECRETS.APP_PASSWORD, "same-origin"));
check(r.status === 303 && /rf_session=/.test(r.headers.get("set-cookie") || ""), "login works when browser sends Origin:null (same-origin)");

r = await req("/login", form(SECRETS.APP_PASSWORD));
const setCookie = r.headers.get("set-cookie") || "";
check(r.status === 303 && /HttpOnly/.test(setCookie) && /Secure/.test(setCookie) && /SameSite=Lax/.test(setCookie), "correct password sets a secure session cookie");
const cookie = setCookie.split(";")[0];
const auth = { Cookie: cookie };

r = await req("/", { headers: auth });
const homeHtml = await r.text();
check(r.status === 200 && homeHtml.includes("ReelForge") && homeHtml.includes("Saved Videos") && homeHtml.includes("#/ugc"),
  "signed-in user gets the sidebar website");
r = await req("/edit/aaaaaaaaaaaa/bbbbbbbbbbbb", { headers: auth });
check(r.status === 200 && (await r.text()).includes("Edit Studio"), "Edit Studio route is served through the gateway");
r = await req("/api/instagram/status", { headers: auth });
check(r.status === 200 && (await r.json()).setup_steps, "Instagram status and OAuth setup reach the backend through the gateway");
r = await req("/api/health", { headers: auth });
const health = await r.json();
check(r.status === 200 && health.ffmpeg === true && health.password_protected === true, "API call reaches the backend with the origin secret");
r = await req("/api/music/chill-lofi.mp3", { headers: auth });
check(r.status === 200 && (r.headers.get("content-type") || "").startsWith("audio/") && (await r.arrayBuffer()).byteLength > 10000,
  "bundled music preview streams through the gateway");

r = await req("/api/jobs", { method: "POST", headers: { ...auth, "Content-Type": "application/json" }, body: "{}" });
check(r.status === 403, "state-changing call without matching Origin blocked (CSRF)");
r = await req("/api/jobs", { method: "POST", headers: { ...auth, Origin: BASE, "Content-Type": "application/json" },
  body: JSON.stringify({ url: "https://www.youtube.com/watch?v=abc", rights_confirmed: false }) });
const body = await r.json();
check(r.status === 400 && /permission/.test(body.detail), "POST passes through and backend validation message returns intact");

r = await req("/api/jobs", { method: "POST", headers: { ...auth, Origin: "null", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json" }, body: "{}" });
check(r.status !== 403 || !(await r.text()).includes("Cross-site"), "API POST with Origin:null from same-origin is accepted");

const small = makeWorker({ ...SECRETS, GATEWAY_UPLOAD_MB: "1" });
const tooBig = await small.dispatchFetch(BASE + "/api/jobs/upload", {
  method: "POST", redirect: "manual",
  headers: { ...auth, Origin: BASE, "Content-Type": "application/octet-stream" },
  body: "x".repeat(2 * 1024 * 1024),
});
const tooBigBody = await tooBig.json();
check(tooBig.status === 413 && /1 MB/.test(tooBigBody.detail), "gateway rejects uploads over the configured body limit");
const tooBigClip = await small.dispatchFetch(BASE + "/api/montage/aaaaaaaaaaaa/clips", {
  method: "POST", redirect: "manual",
  headers: { ...auth, Origin: BASE, "Content-Type": "application/octet-stream" },
  body: "x".repeat(2 * 1024 * 1024),
});
check(tooBigClip.status === 413, "each montage clip upload is checked against the gateway limit");
try { await small.dispose(); } catch {}

const boundary = "----rfupload";
const uploadBody = `--${boundary}\r\nContent-Disposition: form-data; name="rights_confirmed"\r\n\r\nfalse\r\n--${boundary}\r\nContent-Disposition: form-data; name="file"; filename="clip.mp4"\r\nContent-Type: video/mp4\r\n\r\nfake\r\n--${boundary}--\r\n`;
r = await req("/api/jobs/upload", { method: "POST", headers: { ...auth, Origin: BASE, "Content-Type": `multipart/form-data; boundary=${boundary}` }, body: uploadBody });
const uploadRes = await r.json();
check(r.status === 400 && /permission/.test(uploadRes.detail), "upload route is forwarded and backend validation returns intact");

r = await req(`/media/${jobId}/${clipId}.mp4`, { headers: { ...auth, Range: "bytes=10-109" } });
const buf = Buffer.from(await r.arrayBuffer());
check(r.status === 206 && buf.length === 100 && /bytes 10-109\/5000/.test(r.headers.get("content-range") || ""), "video Range request streams through (206)");
r = await req(`/media/${jobId}/${clipId}.mp4`, { headers: auth });
check(r.status === 200 && (await r.arrayBuffer()).byteLength === 5000, "full video downloads through the gateway");

// tampered / expired cookies
r = await req("/api/health", { headers: { Cookie: cookie.slice(0, -2) + "xx" } });
check(r.status === 401, "tampered cookie rejected");
const b64url = (buf) => buf.toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const expired = String(Math.floor(Date.now() / 1000) - 10);
const expiredTok = `${expired}.${b64url(createHmac("sha256", SECRETS.SESSION_SECRET).update(expired).digest())}`;
r = await req("/api/health", { headers: { Cookie: `rf_session=${expiredTok}` } });
check(r.status === 401, "expired (but correctly signed) cookie rejected");
const wrongKey = `${Math.floor(Date.now() / 1000) + 999}`;
r = await req("/api/health", { headers: { Cookie: `rf_session=${wrongKey}.${b64url(createHmac("sha256", "other").update(wrongKey).digest())}` } });
check(r.status === 401, "cookie signed with a different key rejected");

// PC offline
backendUp = false;
r = await req("/api/health", { headers: auth });
const off = await r.json();
check(r.status === 502 && /isn't reachable/.test(off.detail), "friendly 502 message when the PC/tunnel is offline");
backendUp = true;

r = await req("/logout", { headers: auth });
check(r.status === 303 && /Max-Age=0/.test(r.headers.get("set-cookie") || ""), "logout clears the cookie");

// fail closed when misconfigured
await mf.dispose();
mf = makeWorker({ APP_PASSWORD: "", SESSION_SECRET: "x", ORIGIN_SECRET: "y" });
r = await req("/");
check(r.status === 500, "gateway fails closed when a secret is missing");

console.log(`\nAll ${passed} checks passed.`);
cleanup();
process.exit(0);
