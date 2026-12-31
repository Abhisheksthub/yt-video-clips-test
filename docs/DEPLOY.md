# Running ReelForge on the web (Cloudflare + your PC)

```
any device ──https──► Cloudflare Worker "reelforge" ──private tunnel──► ReelForge on your PC (127.0.0.1:8000)
                      · serves the website                               · yt-dlp, Whisper, FFmpeg
                      · password login                                   · Instagram posting
                      · adds the origin secret
```

Cloudflare Workers/Pages can only run JavaScript, so the heavy work (yt-dlp, FFmpeg, Whisper) stays on your PC.
The Worker is the public front door. Your PC has **no open port and no public address**: the Worker reaches it through
a Cloudflare Tunnel using a private Workers VPC connection, and the app refuses any request that lacks the secret the Worker adds.

**Live address:** https://reelforge.ak3039370.workers.dev (works from any device once your PC side is running)

Instagram Login must redirect to an HTTPS URL. Use `https://reelforge.ak3039370.workers.dev/api/instagram/callback` as `INSTAGRAM_REDIRECT_URI`. The Worker forwards `/api/*`, including that callback, to the app on your PC.

## Every time you want to use it (on your PC)

1. Start the tunnel (leave this window open):
   ```bash
   cloudflared tunnel run --token <YOUR_TUNNEL_TOKEN>
   ```
   Install `cloudflared` once: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/
   Your token: Cloudflare dashboard → Zero Trust → Networks → Tunnels → **reelforge-pc** → Configure/Overview.
   Leave the tunnel protocol on its default (QUIC); Workers VPC does not work over http2. Outbound UDP 7844 must be allowed.
2. Start the app (in a second window):
   ```bash
   cd yt-video-clips-test && python run.py
   ```
3. Open the live address on any device and sign in.

`.env` on your PC must contain the same `ORIGIN_SECRET` that the Worker has. Without it the app answers "Forbidden" to everything,
and with a different one the website shows "ReelForge isn't reachable". Keep your PC awake while jobs run.

To start things automatically at login, run `cloudflared service install <TOKEN>` (Windows/Mac/Linux) and start `python run.py` from your startup items.

## Secrets (never commit these)

| Name | Lives in | Purpose |
|---|---|---|
| `APP_PASSWORD` | Worker secret | the website login password |
| `SESSION_SECRET` | Worker secret | signs the login cookie (changing it signs everyone out) |
| `ORIGIN_SECRET` | Worker secret **and** your PC's `.env` | proves a request came from the Worker |
| Tunnel token | your PC only | lets `cloudflared` connect as **reelforge-pc** |

Change one: Cloudflare dashboard → Workers & Pages → **reelforge** → Settings → Variables and Secrets. Changing `ORIGIN_SECRET`
means updating `.env` on your PC to match, then restarting `python run.py`.

## Developer → GitHub → Cloudflare flow

1. Changes are made on a branch and opened as a pull request.
2. Merging to `main` runs `.github/workflows/deploy.yml`: backend self-test, Worker test, then `wrangler deploy`.
3. Cloudflare serves the new version within seconds. Secrets survive deploys.

One-time setup for step 2: in GitHub → repo → Settings → Secrets and variables → Actions, add

- `CLOUDFLARE_ACCOUNT_ID` = `2cb885a2e79f75de75b6b6684ec1107a`
- `CLOUDFLARE_API_TOKEN` = a token from https://dash.cloudflare.com/profile/api-tokens (Create Token → "Edit Cloudflare Workers" template).
  If the deploy complains about the VPC binding, also add the account permission **Connectivity Directory → Bind**.

Until those two secrets exist, the workflow's deploy step fails (tests still run). The current live version was deployed directly through
the Cloudflare API, so nothing is blocked on this.

## Local checks

```bash
python selftest.py                       # backend (delete + Instagram checks included)
cd worker && npm install && npm test     # gateway against a real backend (Instagram status included)
```

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| "ReelForge isn't reachable" | `cloudflared` or `python run.py` isn't running, or `ORIGIN_SECRET` differs between the Worker and `.env` |
| Tunnel shows "Inactive/Down" in the dashboard | `cloudflared` isn't running or can't reach Cloudflare (UDP 7844 blocked) |
| Sign-in loops back to the login page | cookies blocked, or the password is wrong (wait: wrong tries are slowed by ~1 s) |
| Video won't play | hard-refresh; check the clip exists in `data/jobs/<id>/clips/` |
| YouTube download fails / HTTP 403 | it runs from your home IP. Update yt-dlp (`pip install -U "yt-dlp[default]"`), install Deno, then set `YTDLP_COOKIES_FROM_BROWSER=chrome` (or safari/firefox/brave) or `YTDLP_COOKIES_FILE`. You can also use Upload Raw Video. See README |
| Raw video upload fails with 413 / "too large" | Cloudflare caps request bodies by plan: **100 MB** on Free/Pro, **200 MB** on Business, up to 5 GB on Enterprise. The Worker streams `/api/jobs/upload` through to your PC and rejects oversized `Content-Length` with a JSON error. For bigger files, open `http://127.0.0.1:8000` on the PC (limit `MAX_UPLOAD_MB`, default 2048) or compress the video. |
| Upload hangs or Worker memory error | the gateway now streams the multipart body instead of buffering it. Redeploy the Worker if you are still on an older version that called `arrayBuffer()`. |

## Raw video uploads through the gateway

`POST /api/jobs/upload` and `POST /api/music/upload` are forwarded like every other `/api/*` route. Previewing a track uses `GET /api/music/<filename>`. The Worker:

1. Checks `Content-Length` against `GATEWAY_UPLOAD_MB` (default **100**, matching Cloudflare Free/Pro).
2. Streams the multipart body to ReelForge with `X-Origin-Secret` — it does not load the file into Worker memory (Workers have a 128 MB isolate limit).
3. Returns the backend JSON unchanged, including validation errors.

Cloudflare may still reject a body above the zone plan limit with a plain `413` before the Worker runs. The website shows a clear message in that case. Local `python run.py` is not subject to the gateway cap.
