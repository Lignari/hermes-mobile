# Hermes Mobile — PC Bridge

## Status (`v1.1.0`)

This is a dedicated transport bridge, not a second AI agent or an alternate chat database. The sole supported production mode is **`backend_mode: "stock"`** (`stock_control.py`, `stock_backend.py`, `view_projection.py`), connecting directly to an official, unmodified **Hermes Agent 1.0** instance over its local control channel (`identify` + `session-ticket`) and loopback HTTP/WS — zero Core patches, zero `app.asar` edits, and zero reads of `.env`, `auth.json`, or `state.db`.

The default launch mode (`tools/desktop_port_server.py` / `tools/Start-HermesBridge.ps1`) is **`--follow-hermes`**: Bridge verifies the presence and owner of the local Stock Hermes control pipe (Windows: `SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION` + current-user SID verification; POSIX: `0600` + `SO_PEERCRED`), opens the Tailscale HTTPS port only while Hermes is running, and when Hermes exits closes active notification streams with WS `4408` and shuts down the listener (`--keep-alive` / `-KeepAlive` disables this behaviour on request).

## Environment Setup & Tests

Run in PowerShell strictly inside the project directory:

```powershell
Set-Location '<REPO_ROOT>\bridge'
uv sync --frozen --python 3.13
& '.\.venv\Scripts\python.exe' -m ruff check src tests
& '.\.venv\Scripts\python.exe' -m pytest tests -q
Set-Location ..
.\setup.ps1 doctor
```

Never install dependencies into the Hermes Python environment. Run Stock diagnostics from the repository root via `.\setup.ps1 doctor`. It reads `desktop/desktop-app.json` without creating a database. To confirm live connectivity, run the `--bridge-url` command printed by `doctor`. (`hermes_mobile_bridge.cli doctor` is a legacy env-var diagnostic.)

## Security Boundaries & Guarantees

- **Device-key pairing (`td1_`) & Hardware Vault:** A phone gains access only via a single-use `td1_` invite valid for 120 seconds and explicit confirmation of its 64-hex ECDSA P-256 fingerprint on the PC. Multiple independently paired and independently revocable devices are supported; each PC installation generates its own random 256-bit `pc_id` in `.private/bridge/pc-identity.json`.
- **Short-lived session tokens & session lock:** Access tokens issued via `/mobile/v1/device-auth/*` challenge-response are valid for 900 seconds and held strictly in RAM on Android. `POST /mobile/v1/device-auth/lock` immediately revokes the active session token (keeping pairing and `wk1_*` intact), while `POST /mobile/v1/logout` or CLI `revoke` removes pairing, grants, `wk1_*` wake tokens, `push_events`, and per-device state. Bridge stores only token hashes.
- **Split wake-only notifications (`wk1_*`), Live Stream & Sealed redaction:** Background notifications flow directly via `DirectNotificationHub` and authenticated WebSocket `/mobile/v1/notifications/stream` over Tailscale (zero Firebase). The `wk1_*` wake-only token (`POST/DELETE /mobile/v1/device-auth/wake-token`) is hard-rejected with `403 WAKE_TOKEN_SCOPE_DENIED` on every chat, file, PC-health, and control route — including the authenticated foreground live stream `WSS /mobile/v1/live` (full Bearer only, `Origin` rejected with WS `4403`, streaming `chat_delta`, `chat_ops`, `chat_refresh`, and `list_update`). The sole permitted HTTP routes for `wk1_*` are bodyless `GET /mobile/v1/wake-preview/{ref}` (which for profiles synchronised via `PUT /mobile/v1/device-auth/sealed-profiles` returns only `profile_label`, never `chat_title`, `session_id`, or `profile_ref`) and bodyless `GET /mobile/v1/wake-active-sessions` (redacted active-chat summary strictly excluding Sealed profiles). During startup or transient unavailability, middleware returns accepted WS `1012`; WS `4408` is emitted only on confirmed Hermes shutdown.
- **PC health, TLS expiry & multi-file transfers (`v1.1.0`):** `GET /mobile/v1/pc-health` (full Bearer) and `.\setup.ps1 doctor` expose pure-stdlib X.509 TLS certificate expiry days (`tls_info.py`) with a `< 30`-day renewal warning. Result-file detection (`reply_media.py`, `GET /mobile/v1/sessions/{id}/files`) supports a 30-day workspace window for documents/spreadsheets/media with structured error codes (`MEDIA_NOT_FOUND`, `MEDIA_EXPIRED`, `MEDIA_MODIFIED`, `MEDIA_TOO_LARGE`, `MEDIA_BLOCKED`), `POST /submissions` accepts up to 5 staged attachments atomically, and `GET /mobile/v1/projects` enables optional project assignment in `POST /sessions` without exposing raw PC paths.
- **Cryptographic OTA & QR APK verification:** `app_updates.py` verifies local (`.private/ota/`) and optional GitHub Releases packages (requiring `github_updates_repo`, certificate pin `DEFAULT_RELEASE_SIGNER_SHA256` / `HERMES_OTA_SIGNER_SHA256`, and `check_github_updates: true`; restricted strictly to allowlisted GitHub HTTPS hosts on port `443`, no userinfo) via full cryptographic **APK Signature Scheme v2/v3** verification (rejecting `v3.1 (0x1b93ad61)` injections, `ZIP64` EOCD, key rotation attributes, and SDK/algorithm mismatches) plus pure-Python binary **`AndroidManifest.xml` (AXML)** parsing (`package_id` + `versionCode`), staging under immutable digest-addressed names (`Hermes-Mobile-<version>-vc<code>-<sha256[:12]>.apk`) protected by cross-process `.ota-publish.lock`. Single-use QR APK downloads (`GET /mobile/v1/bootstrap-apk`, CLI `issue-apk-qr --ota-dir ...`) enforce `max_uses=1` by default and exact `expected_sha256` binding.
- **Mutation authorisation & idempotency:** Queued mutations re-verify the exact active bearer token after awaiting. Dispatch authorisation runs inside the reservation transaction. The single writer enforces a 32-operation queue limit and 15-second wait ceiling. Idempotency requires identical `submission_id`, session, and payload. Decisions are strictly `once`/`deny` bound to the exact current prompt, session, and execution generation.

## File Staging

Default production limits:

| Limit | Value |
|---|---|
| Single file | 10 MiB |
| Total registered files in Bridge DB | 100 MiB |
| Total registered file count | 100 |
| Concurrent uploads before body read | 2 |
| Unsubmitted staging TTL | 24 hours |
| Cleanup while Bridge is running | On startup, on write, and every 60 seconds |

Space and count quotas are reserved inside a SQLite transaction and include retained `submitted` items. Exceeding quota returns HTTP 507; a third concurrent upload returns HTTP 429 before reading the body.

Multipart parsing never writes plaintext to disk. Blobs are encrypted with Windows DPAPI before disk write, and downloads verify size and SHA-256. Supported attachment types (validated for magic bytes, image dimensions, and ZIP/OOXML central directory bounds against ZIP bombs and path traversal): PNG, JPEG, PDF, TXT, MD, CSV, JSON, DOCX, XLSX, ZIP.

**Releasing retained `submitted` artefacts (operator guide):**
- **Device logout (`POST /mobile/v1/logout`):** removes encrypted blobs (`staged` and `submitted`) and materialised Stock Hermes copies for that device.
- **Manual CLI pruning (`prune-submitted-artifacts`):** run `& '.\.venv\Scripts\python.exe' -m hermes_mobile_bridge.cli prune-submitted-artifacts --older-than-hours 168` to purge encrypted `submitted` blobs older than the specified age (default `168` hours = 7 days) and orphaned `addressed_uploads_v1` entries.

## Configuration & Launch (Stock Hermes Mode)

Remote access runs exclusively on an explicit private Tailscale CGNAT IPv4 address (`100.64.0.0/10`) with a Tailscale `*.ts.net` certificate (TLS 1.3-only, `SO_EXCLUSIVEADDRUSE`), with zero `--insecure`, trust-all, or anonymous access.

CLI defaults to storing its data in `<REPO_ROOT>\.private\bridge` (`--data-dir` selects another Bridge directory explicitly; never point it at Hermes's own database).

Production startup uses `desktop/desktop-app.json` (generated by `.\setup.ps1 init --interactive --generate-tls --apply` or the GUI wizard) and `.\tools\Start-HermesBridge.ps1`:

- `backend_mode`: `"stock"` — connects to local Stock Hermes via the same-user named pipe (`\\.\pipe\hermes-gateway-*` with SID verification) and loopback HTTP/WS (`127.0.0.1`/`::1`).
- `bind`, `port`, `hostname`, `tls_cert`, `tls_key`: explicit tailnet IPv4, HTTPS port, and `*.ts.net` certificate from `tailscale cert`.
- `Start-HermesBridge.ps1 -Background` starts Bridge in background `--follow-hermes` mode; `-RegisterAutostart` adds an optional per-user Startup shortcut (no admin privileges required); `-KeepAlive` keeps the port open even when Hermes is closed. A single-instance lock (`.private/bridge/bridge.lock`, Windows `msvcrt.locking` / POSIX `flock`, assuming a user-ACL-protected private data directory) prevents duplicate Bridge processes automatically.
- Key CLI commands (`python -m hermes_mobile_bridge.cli`): `status`, `pair`, `approve-pairing`, `revoke`, `grant-local-profiles`, `revoke-local-profiles`, `issue-apk-qr --ota-dir <DIR>`, `prune-submitted-artifacts`, `backup`.

## Backup & Schema Compatibility

Current SQLite metadata schema: **`PRAGMA user_version=6`** (covering `devices`, `local_profile_grants`, `device_wake_tokens`, `device_sealed_profiles`, `apk_bootstrap_tokens`, `push_events` with 14-day `created_at` TTL, and `device_keys` tables).

CLI `backup` uses the SQLite Backup API to produce a consistent metadata copy (excluding DPAPI secrets and Hermes configuration files).
