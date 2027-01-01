// ReelForge gateway Worker.
//   * serves the website (static assets in ../static)
//   * password login (signed, HttpOnly cookie)
//   * forwards /api/* and /media/* privately to ReelForge on your PC through a Cloudflare
//     Tunnel (Workers VPC binding "ORIGIN"), adding the X-Origin-Secret header the backend requires.
//
// Required secrets: APP_PASSWORD, SESSION_SECRET, ORIGIN_SECRET.

const COOKIE = "rf_session";
const SESSION_SECONDS = 60 * 60 * 24 * 30;
const ORIGIN_BASE = "http://localhost:8000"; // host/port are fixed by the VPC Service, this only sets the Host header
const enc = new TextEncoder();

const SECURITY = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "same-origin",
};

// ------------------------------------------------------------------ crypto
function b64url(bytes) {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function sign(secret, message) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return b64url(new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(message))));
}

// Constant-time comparison: hash both sides first so lengths always match.
async function safeEqual(a, b) {
  const [ha, hb] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(a)),
    crypto.subtle.digest("SHA-256", enc.encode(b)),
  ]);
  const x = new Uint8Array(ha);
  const y = new Uint8Array(hb);
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

async function makeToken(env) {
  const exp = String(Math.floor(Date.now() / 1000) + SESSION_SECONDS);
  return `${exp}.${await sign(env.SESSION_SECRET, exp)}`;
}

async function validToken(env, token) {
  if (!token) return false;
  const [exp, sig] = token.split(".");
  if (!exp || !sig || !(Number(exp) > Date.now() / 1000)) return false;
  return safeEqual(sig, await sign(env.SESSION_SECRET, exp));
}

function getCookie(request, name) {
  for (const part of (request.headers.get("Cookie") || "").split(";")) {
    const i = part.indexOf("=");
    if (i > 0 && part.slice(0, i).trim() === name) return part.slice(i + 1).trim();
  }
  return "";
}

// Same-site check for state-changing requests. Browsers send "Origin: null" in some same-site cases
// (e.g. strict referrer policies), so also accept Sec-Fetch-Site: same-origin, which pages cannot forge.
function sameSite(request, url) {
  if (request.headers.get("Origin") === url.origin) return true;
  return request.headers.get("Sec-Fetch-Site") === "same-origin";
}

function sessionCookie(value, maxAge) {
  return `${COOKIE}=${value}; Path=/; Max-Age=${maxAge}; HttpOnly; Secure; SameSite=Lax`;
}

// --------------------------------------------------------------- responses
function json(obj, status = 200, extra = {}) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...SECURITY, ...extra },
  });
}

function redirect(location, extra = {}) {
  return new Response(null, { status: 303, headers: { Location: location, "Cache-Control": "no-store", ...extra } });
}

function loginPage(error = "", status = 200) {
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>ReelForge · Sign in</title>
<style>
:root{color-scheme:dark}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(900px 400px at 80% -10%,#2a1230,transparent 60%),#0a0a0f;
color:#f3f3f8;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
form{width:min(360px,90vw);background:#13131b;border:1px solid #2a2a3a;border-radius:16px;padding:26px}
h1{margin:0 0 4px;font-size:22px;letter-spacing:-.02em}
h1 span{background:linear-gradient(90deg,#ff5c8a,#ffb347);-webkit-background-clip:text;background-clip:text;color:transparent}
p{margin:0 0 16px;color:#9696ad;font-size:13.5px}
input{width:100%;box-sizing:border-box;background:#1a1a25;border:1px solid #2a2a3a;color:#f3f3f8;border-radius:10px;padding:11px 12px;font:inherit;outline:none}
input:focus{border-color:#ff5c8a}
button{width:100%;margin-top:12px;border:0;border-radius:10px;padding:12px;font:inherit;font-weight:700;color:#12060a;cursor:pointer;
background:linear-gradient(90deg,#ff5c8a,#ffb347)}
.err{color:#ff6b6b;font-size:13.5px;margin-top:10px;min-height:1em}
</style></head><body>
<form method="post" action="/login">
<h1>Reel<span>Forge</span></h1><p>Enter your password to continue.</p>
<input type="password" name="password" placeholder="Password" autocomplete="current-password" autofocus required>
<button type="submit">Sign in</button>
<div class="err">${error}</div>
</form></body></html>`;
  return new Response(html, {
    status,
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", ...SECURITY },
  });
}

const offline = () =>
  json({ detail: "ReelForge isn't reachable. Start it on your PC (python run.py) and make sure cloudflared is running." }, 502);

// ------------------------------------------------------------------- proxy
// Incoming request bodies on workers.dev / a Cloudflare zone are capped by plan:
// 100 MB Free/Pro, 200 MB Business, up to 5 GB Enterprise. Buffering the body
// would also blow the Worker's 128 MB memory limit, so uploads are streamed.
const FORWARD_REQUEST_HEADERS = [
  "content-type", "accept", "range", "if-range", "if-none-match", "if-modified-since",
];
const FORWARD_RESPONSE_HEADERS = [
  "content-type", "content-length", "content-range", "accept-ranges", "etag", "last-modified", "content-disposition",
];

function uploadLimitBytes(env) {
  const mb = Number(env.GATEWAY_UPLOAD_MB || 100);
  return (Number.isFinite(mb) && mb > 0 ? mb : 100) * 1024 * 1024;
}

function tooLarge(limit) {
  const mb = Math.max(1, Math.round(limit / (1024 * 1024)));
  return json({
    detail: `This video is larger than the ${mb} MB Cloudflare gateway upload limit. Use a smaller file, raise GATEWAY_UPLOAD_MB if your plan allows it, or upload from the local app at http://127.0.0.1:8000.`,
  }, 413);
}

function capUploadBody(body, limit, state) {
  if (!body) return body;
  let seen = 0;
  return body.pipeThrough(new TransformStream({
    transform(chunk, controller) {
      seen += chunk.byteLength || chunk.length || 0;
      if (seen > limit) {
        state.overflow = true;
        controller.error(new Error("upload too large"));
        return;
      }
      controller.enqueue(chunk);
    },
  }));
}

async function proxy(request, env, url) {
  const uploadState = { overflow: false };
  const isUpload = url.pathname === "/api/jobs/upload" || /^\/api\/montage\/[0-9a-f]{12}\/(clips|song|reference)$/.test(url.pathname);
  const limit = uploadLimitBytes(env);
  if (isUpload) {
    const len = Number(request.headers.get("content-length") || 0);
    if (len > limit) return tooLarge(limit);
  }
  const headers = new Headers({ "X-Origin-Secret": env.ORIGIN_SECRET });
  for (const h of FORWARD_REQUEST_HEADERS) {
    const v = request.headers.get(h);
    if (v) headers.set(h, v);
  }
  const init = { method: request.method, headers };
  // Stream the body through. Do not buffer with arrayBuffer(): large videos would exceed Worker memory.
  if (request.method !== "GET" && request.method !== "HEAD") {
    init.body = isUpload ? capUploadBody(request.body, limit, uploadState) : request.body;
  }

  let upstream;
  try {
    upstream = await env.ORIGIN.fetch(ORIGIN_BASE + url.pathname + url.search, init);
  } catch (err) {
    return uploadState.overflow ? tooLarge(limit) : offline();
  }
  if (uploadState.overflow) return tooLarge(limit);
  const type = upstream.headers.get("content-type") || "";
  const gatewayError = (upstream.status >= 502 && upstream.status <= 504) || (upstream.status >= 520 && upstream.status <= 530);
  if (gatewayError && !type.includes("json")) return offline();

  const out = new Headers(SECURITY);
  for (const h of FORWARD_RESPONSE_HEADERS) {
    const v = upstream.headers.get(h);
    if (v) out.set(h, v);
  }
  out.set("Cache-Control", url.pathname.startsWith("/media/") ? "private, max-age=600" : "private, no-store");
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

// -------------------------------------------------------------------- main
export default {
  async fetch(request, env) {
    if (!env.APP_PASSWORD || !env.SESSION_SECRET || !env.ORIGIN_SECRET) {
      return json({ detail: "Gateway is not configured (APP_PASSWORD, SESSION_SECRET, ORIGIN_SECRET)." }, 500);
    }
    const url = new URL(request.url);
    const path = url.pathname;
    const unsafe = !["GET", "HEAD", "OPTIONS"].includes(request.method);

    if (path === "/_ping") return json({ ok: true });

    if (path === "/login") {
      if (request.method === "POST") {
        if (!sameSite(request, url)) return json({ detail: "Cross-site request blocked." }, 403);
        let password = "";
        try {
          password = String((await request.formData()).get("password") || "");
        } catch (e) {}
        if (await safeEqual(password, env.APP_PASSWORD)) {
          return redirect("/", { "Set-Cookie": sessionCookie(await makeToken(env), SESSION_SECONDS) });
        }
        await new Promise((r) => setTimeout(r, 800)); // slow down guessing
        return loginPage("Wrong password.", 401);
      }
      if (await validToken(env, getCookie(request, COOKIE))) return redirect("/");
      return loginPage();
    }

    if (path === "/logout") return redirect("/login", { "Set-Cookie": sessionCookie("", 0) });

    const isApi = path.startsWith("/api/") || path.startsWith("/media/");
    if (!(await validToken(env, getCookie(request, COOKIE)))) {
      return isApi ? json({ detail: "Please sign in." }, 401) : redirect("/login");
    }

    // CSRF: state-changing calls must come from this very site.
    if (unsafe && !sameSite(request, url)) {
      return json({ detail: "Cross-site request blocked." }, 403);
    }

    if (isApi) return proxy(request, env, url);
    if (path.startsWith("/edit/")) {
      return env.ASSETS.fetch(new Request(new URL("/edit.html", request.url), request));
    }
    return env.ASSETS.fetch(request);
  },
};
