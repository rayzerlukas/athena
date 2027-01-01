# Setup

athena is installed from the Umbrel community app store
[rayzerlukas/olymp](https://github.com/rayzerlukas/olymp) (see the [README](../README.md#install)).
It starts without any settings and crawls nothing until it has an ILIAS login and modules.

## First start

Open athena from its icon in umbrelOS. **Overview** leads through three steps:

1. **ILIAS login.** Enter your KIT username, password and TOTP secret, then `Save` and
   `Test login`. The TOTP secret is the base32 text behind the QR code of an
   authenticator token, not a 6-digit code. Create a separate TOTP token for athena in
   the KIT account self-service: it can be revoked without touching the one on your phone.
2. **Modules.** For each course, enter a name, a short name (e.g. `os`: lowercase letters,
   digits, `-` and `_`; also the download folder) and the ILIAS course link (or only the
   number after `ref_id=`; several separated by commas).
3. **Claude.** Click `Create token`. The token is shown once: store it in a password
   manager. The page also shows the connector URL.

Then click `Start first sync`; it takes a while. Afterwards **Overview** shows the open
sheets, the last sync and what needs attention. The ILIAS login and the token are under
**Settings**.

At the start of a semester, delete the old modules on **Modules** and add the new ones.
Deleting a module removes its files, texts, sheets and download folder.

## Make the connector reachable

Claude connects from Anthropic's cloud, so `/mcp` needs a public HTTPS address. athena
uses Tailscale Funnel for `/mcp` only.

- `/` (the web app) has no login of its own. It stays behind the umbrelOS login and must
  never be public.
- `/mcp` is let through the umbrelOS login and protected by the bearer token. Without a
  token of at least 32 characters, it refuses every request.

Requirements:

- The Umbrel is in your tailnet (Tailscale app).
- MagicDNS and HTTPS certificates are enabled (Tailscale admin console → DNS).
- Funnel is allowed for the Umbrel in the tailnet policy (`funnel` node attribute).

If one is missing, `tailscale funnel` prints a link to enable it and waits.

Over SSH on the Umbrel:

```bash
TS=$(sudo docker ps --format '{{.Names}}' | grep -i tailscale | head -n1)
sudo docker exec "$TS" tailscale funnel --bg --set-path /mcp http://127.0.0.1:8471/mcp
sudo docker exec "$TS" tailscale funnel status   # port 443: /mcp only
```

`8471` is athena's port in umbrelOS. Funnel works per port: everything served on a
funneled port is public. Never funnel the whole port and never add other paths to it.

Check from a device outside your tailnet (e.g. a phone on mobile data):
`https://<machine>.<tailnet>.ts.net/mcp` answers `401` without the token, and
`https://<machine>.<tailnet>.ts.net/` does not show the web app.

## Add the connector in Claude

Custom connectors need a paid Claude plan (Pro or higher). In Claude: **Settings →
Connectors → Add custom connector**:

| Field | Value |
|---|---|
| Name | `athena` |
| URL | `https://<machine>.<tailnet>.ts.net/mcp` |
| Request header | `Authorization: Bearer <token>` |

The connector is then available in every Claude app, including mobile. Ask, for example,
"Welche Abgaben sind noch offen?" or "Was ist auf Blatt 5 in OS zu tun?".

To rotate the token, use `Replace` under **Settings → Claude**. The old token stops
working at once; enter the new one in Claude.

## Updates

umbrelOS offers new versions in the App Store; click **Update**. Images are pinned to an
exact digest. The worker applies database migrations when it starts.

The backup taken at start runs after the migrations, so take one before updating:

```bash
sudo docker exec olymp-athena_backup_1 sh /backups/backup.sh once pre-update
```

It writes `backups/athena-YYYY-MM-DD-pre-update.dump` and is rotated like the daily
backups.

## Backups and restore

The `backup` service runs `pg_dump` at start and then every 24 hours. All data lives in
`~/umbrel/app-data/olymp-athena/data/`:

| Folder | Content |
|---|---|
| `postgres/` | database |
| `files/` | downloads from ILIAS (can be crawled again) and, in `_uploads/`, the exams you uploaded |
| `backups/` | `athena-YYYY-MM-DD.dump`; kept: 7 daily, Sunday backups for 5 weeks. `uploads/`: a copy of the uploaded exams, also of ones deleted in athena |
| `config/` | `athena.env`: ILIAS login, connector token, live settings (mode 600) |

The web app warns when a backup failed or the last one is older than 26 hours. Copy
`backups/` and `config/` off the device regularly.

Restore a backup:

```bash
sudo docker stop olymp-athena_worker_1 olymp-athena_web_1
sudo docker exec olymp-athena_backup_1 pg_restore --clean --if-exists --no-owner \
  --dbname=athena /backups/athena-YYYY-MM-DD.dump
sudo docker start olymp-athena_worker_1 olymp-athena_web_1
```

If uploaded exams are lost, copy `backups/uploads/` back to `files/_uploads/` (owner uid 1000).

## Modules on the command line

```bash
sudo docker exec -it olymp-athena_worker_1 athena modules list
sudo docker exec -it olymp-athena_worker_1 athena modules add os 123456 --name Betriebssysteme
sudo docker exec -it olymp-athena_worker_1 athena modules add ti 234567 234568 --name "Technische Informatik"
sudo docker exec -it olymp-athena_worker_1 athena modules remove os
```

`remove` asks for confirmation; without a terminal (`docker exec` without `-it`) pass
`--yes`. Remove modules while the worker is idle. All commands:
[reference.md](reference.md#cli).

## Troubleshooting

Logs: `sudo docker logs olymp-athena_worker_1` (and `_web_1`).

| Symptom | Fix |
|---|---|
| `ILIAS rejected the username or password` | Check the login; log in once in a browser |
| `ILIAS rejected the TOTP code` | Wrong secret, or the device's clock is off |
| `ILIAS asks for a TOTP code, but ATHENA_ILIAS_TOTP_SECRET is not set` | Enter the TOTP secret |
| `ILIAS Shibboleth entitlements changed` | Log in once in a browser and accept the consent screen |
| `ILIAS credentials not set, skipping download` | No ILIAS login saved; the worker only indexes files already there |
| `no connector token (ATHENA_MCP_TOKEN) is set` or `… is shorter than 32 characters` at web start | Generate a token under **Settings → Claude**; until then `/mcp` refuses every request |
| `saved pages of an unknown crawler, ignored` | Saved ILIAS pages of a removed module: delete `files/.pferd-pages/<crawler>/` |
| `Worker not running` | No heartbeat for 5 minutes: check the worker logs, restart the app |
| Connector returns 401 | Missing or wrong `Authorization: Bearer` header, or no token generated yet |
| `Backup` warning | Check the backup logs (`olymp-athena_backup_1`) and the free disk space |
| `no text found (scanned document?)`, or files under **Settings → Unreadable files** | Scans contain only images and athena does no OCR: search can't find them, but Claude can look at their pages; files listed with an error could not be opened |
| `directory does not belong to a module` | A folder in `files/` has no module: delete it, or add the module |
| Open sheets have no deadline | ILIAS has none (e.g. the sheet is handed in elsewhere) and the sheet itself prints none that athena can read for certain. Such a sheet counts as open for two weeks (`ATHENA_OPEN_SHEET_MAX_AGE_DAYS`), then as finished |
