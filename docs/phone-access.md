# Phone access on a trusted network

AgentPilot can be watched and controlled from a phone on the same Wi-Fi as the laptop: you can start runs, follow them live and approve or reject sensitive actions (spec O9, NFR-3, FR-HA-6). The automated browser, the model and the database stay on the laptop. The phone only shows the web UI.

**Only do this on a network you trust**, such as your home Wi-Fi. Never on public or shared Wi-Fi, and never forward the port to the internet. AgentPilot controls a real browser that can sign in with your stored credentials. Plain HTTP on the LAN is a known limit (risk R6); see [Security](#security).

## What is opened to the network

| Port | Service | On the LAN? |
|---|---|---|
| 3000 | Web UI, which also forwards `/api` to the backend | **Yes**, and only when you opt in |
| 8000 | Backend API | No. It stays on `127.0.0.1`; the UI on port 3000 forwards to it |
| 11434 | Ollama | No |
| 8080 | Demo site and its reset endpoint | No. Docker binds it to `127.0.0.1` |

By default nothing is opened: the UI listens on `127.0.0.1` only. You choose LAN access with one of the two methods below.

## Before you start

1. **Create the admin account on the laptop first.** The first visitor to a fresh install becomes the admin. Open `http://localhost:3000` on the laptop and finish setup before the UI is reachable from the network.
2. Use a strong admin password. For someone who should only watch, create a *viewer* account in Settings → Users. Viewers cannot approve actions.
3. Make sure Windows treats your Wi-Fi as a **Private** network: Settings → Network & internet → Wi-Fi → your network → Network profile type → Private.

## Option A: Docker

In `.env` set:

```
HOST=0.0.0.0
```

Then restart the stack:

```powershell
docker compose up -d
```

Only the UI port is published on all interfaces. The backend has no published port, and the demo site stays on `127.0.0.1`.

## Option B: native (three terminals)

Terminals 1 and 2 are the same as in the README: demo site and backend. Start the backend **without** `--host`, so it stays on `127.0.0.1`.

Terminal 3 builds the UI and serves it on all interfaces:

```powershell
cd frontend
npm run build
npm run lan
```

`npm run lan` serves the built UI on port 3000 on every interface and forwards `/api` to `http://127.0.0.1:8000`. Set `BACKEND_URL` to change that address. Leave `npm run dev` for development; it stays on `localhost`.

## Allow the port in the firewall

The first time Node or Docker listens on the network, Windows may ask whether to allow it. Tick **Private networks** only.

Or add a rule yourself in an administrator PowerShell, limited to private networks:

```powershell
New-NetFirewallRule -DisplayName "AgentPilot UI (private)" -Direction Inbound -Protocol TCP -LocalPort 3000 -Profile Private -Action Allow
```

Remove it when you no longer need phone access:

```powershell
Remove-NetFirewallRule -DisplayName "AgentPilot UI (private)"
```

On macOS, allow incoming connections for Node or Docker when asked. On Linux with `ufw`, run `sudo ufw allow from 192.168.0.0/16 to any port 3000 proto tcp` and adjust the range to your network.

## Find the laptop's address

| System | Command | Look for |
|---|---|---|
| Windows | `ipconfig` | "IPv4 Address" under your Wi-Fi adapter, such as `192.168.1.20` |
| macOS | `ipconfig getifaddr en0` | The address printed |
| Linux | `hostname -I` | The first address |

On the phone, open `http://<that address>:3000`, for example `http://192.168.1.20:3000`, and sign in.

Use the IP address. With `npm run lan`, the UI server refuses other host names, such as `laptop.local`, with `Blocked request. This host ("laptop.local") is not allowed`. That is the dev server's protection against DNS rebinding. To use a name, add it to `preview.allowedHosts` in `frontend/vite.config.ts`.

## Using it from the phone

- The bottom bar has **New task**, **Runs**, **Approvals** and **More**. More holds Evaluation, Audit log, Settings for admins, and Sign out.
- While an action waits for you, a yellow banner shows on every page. Tap it to open the request.
- On a run's page the request opens as a dialog. Read the action, the reasons, the plan step and the screenshot with the target outlined. Then tap **✓ Approve** or **✕ Reject**. One tap decides; you can add a note first. "Decide later" closes the dialog without deciding.
- On a phone the run page has three tabs: **Plan**, **Log** and **Browser**.
- **Read every request before you approve it.** The model sometimes picks the wrong record. See the README's known gaps.

Checked by hand on a real phone (2026-12-24): the user's phone on their home Wi-Fi, native setup with the UI on port 3002. A run with the real model (T02, credential set `demo`) was started from the phone, its sign-in approved there, and it answered 15, the right count.

What is tested automatically, with the scripted model and a phone-sized Chromium on the laptop:

- `tests/e2e/test_ui_phone.py`: 390 × 844 px. Approvals from the Approvals tab, plus Settings.
- `tests/e2e/test_ui_phone_360.py`: 360 × 740 px, the smallest width the spec supports.
  - No page scrolls sideways.
  - Every approval is decided with one tap, from the run page's dialog or from the banner, on buttons at least 44 px in each direction and not covered by the bottom bar.

## Security

- **No encryption.** On plain HTTP, anyone who can capture traffic on your network can read what the UI shows: your AgentPilot password when you sign in, the session cookie, run screenshots and reports. Stored site passwords are never sent to the UI. That is why this is for trusted networks only.
- **Same protections as on the laptop.** Every API call needs a session. State-changing requests need the `X-Requested-With` header and a SameSite cookie, which blocks cross-site requests. Sessions expire after 12 idle hours. Approving or rejecting needs the operator or admin role; Settings, users and credentials need admin.
- **Sign-in rate limit.** The UI server forwards requests to the backend, so the backend sees every phone and laptop at the same address. After five failed sign-ins for one username within 15 minutes, that username is locked for **everyone**, the laptop included, until the oldest of those failures is 15 minutes old (at most 15 minutes). A device cannot dodge the lock by sending its own `X-Forwarded-For` header; the UI server drops it (`tests/e2e/test_lan_proxy.py`).
- **Turn it off when done.** Set `HOST=127.0.0.1` and run `docker compose up -d`, or stop `npm run lan`. Then remove the firewall rule.

### Optional: HTTPS with a reverse proxy

This is not tested in this project. If you want encryption on the LAN, put a TLS reverse proxy in front of port 3000 and keep port 3000 itself on `127.0.0.1` (`HOST=127.0.0.1` with Docker; natively `npm run preview -- --host 127.0.0.1` instead of `npm run lan`, because plain `npm run preview` may listen on `::1` only). Caddy can issue a local certificate for an IP address:

```
https://192.168.1.20:8443 {
    tls internal
    reverse_proxy 127.0.0.1:3000
}
```

Then:

1. Allow port 8443 instead of 3000 in the firewall.
2. Install Caddy's local root certificate on the phone. Caddy keeps it in its data directory as `pki/authorities/local/root.crt`. On an iPhone, also turn on full trust for it under Settings → General → About → Certificate Trust Settings.
3. Set `COOKIE_SECURE=true` in `.env` and restart the backend, so the session cookie is only sent over HTTPS.
4. Use the `https://` address on every device.

Live updates use server-sent events. Caddy passes them through without buffering.

## Troubleshooting

| Symptom | Check |
|---|---|
| The phone cannot connect | Same Wi-Fi, not a guest network; the network profile is Private; the firewall rule exists; the UI listens on all interfaces (`netstat -an \| findstr :3000` shows `0.0.0.0:3000`) |
| "Blocked request. This host (…) is not allowed" | Use the IP address, or add the name to `preview.allowedHosts` |
| The page loads but sign-in fails with a network error | The backend is not running, or `BACKEND_URL` points to the wrong port |
| Strange errors from `/api` | Another program uses port 8000. Start the backend on a free port (`--port 8001`) and start the UI with `$env:BACKEND_URL="http://127.0.0.1:8001"; npm run lan` (PowerShell) |
| Live updates stop | The phone browser paused the page in the background; reopening it reconnects and replays missed events |
| "Too many failed sign-in attempts" | Wait 15 minutes; see the rate limit above |
| The phone cannot connect, although the Wi-Fi is Private and the UI listens on `0.0.0.0` | An older firewall rule may allow Node.js on **Public** networks only (made when Windows asked while the network was Public). Add the port rule above for the port you use, in an administrator PowerShell |
| Port 3000 is taken by another program | Serve the UI on a free port: `$env:BACKEND_URL="http://127.0.0.1:8001"; npx vite preview --host 0.0.0.0 --port 3002 --strictPort` in `frontend`, and use that port in the firewall rule and the address |
| A run fails with `AUTH_FAILED` and the log shows made-up logins | The task needs a sign-in but no credential set was chosen. On **New task**, choose the set (for the demo site, `demo`) under Credential set, or use an example task, which selects it. **Run again** keeps the old run's choice |
