# Hermes Mobile — Installation & Setup Guide

**Languages:** **English (UK)** · [Polski](i18n/pl/INSTALL.md) · [Deutsch](i18n/de/INSTALL.md) · [Español](i18n/es/INSTALL.md) · [Français](i18n/fr/INSTALL.md)

This guide walks step by step through a clean installation and configuration of **Hermes Mobile** (PC Bridge + Android app + background notifications directly over Tailscale — **zero Firebase, zero Hermes Core patches, zero `app.asar` rebuilds, and zero chat cloud**; you only need your own **Tailscale** account for the private VPN tunnel between your PC and phone). All secrets, certificates, and local settings live exclusively in gitignored paths (`.private/`, `desktop/desktop-app.json`, `android/signing.properties`).

> **Full compatibility with Stock Hermes 1.0 on Windows (`backend_mode: "stock"`):** Every user runs their own local Bridge on their own Windows PC. Bridge connects exclusively to your local, unmodified Hermes Desktop / Gateway over a same-user named pipe (`\\.\pipe\hermes-gateway-<hash>` with SID and `SECURITY_IDENTIFICATION` verification on Windows) and short-lived `session-ticket` grants. By default it runs in **autonomous `--follow-hermes` mode** — opening the Tailscale HTTPS port only while Hermes Desktop is running, and closing the notification stream (`4408`) and releasing the port when Hermes exits.

---

## Recommended Path (1-Click Graphical Wizard `HermesMobileSetup.exe`)

For non-technical users, a 5-step graphical wizard handles setup without terminal commands (with a live **5-language selector: EN / PL / DE / ES / FR** in the top-right corner, defaulting to English UK):
- **Prebuilt `.exe` wizard (separate release artefact):** download and unpack the source archive of the **same release**, then double-click **`HermesMobileSetup.exe`** (or build it locally via `python tools\build_setup_exe.py` on Python 3.13 — the `.exe` bundles the GUI, setup logic, 5-language translations, and `segno` QR generation). The `.exe` uses your unpacked project folder (`bridge\`, `tools\desktop_port_server.py`, etc.) — if it does not auto-detect it, select the folder via **Change…**. *(Note: because open-source PyInstaller binaries are not EV-signed, Windows Defender SmartScreen may ask for confirmation on first run; you can always verify the release SHA-256 or run `.\setup.ps1 wizard` directly from source.)*
- **Running directly from source (no `.venv` required):** run `.\setup.ps1 wizard` (or `python tools\hermes_mobile_wizard.py`) using your system **Python 3.13** with standard `tkinter`. The wizard creates `bridge\.venv` automatically in Step 2.
- **Overview of the 5 steps:**
  1. **System & requirements check (`doctor`)** — detects Python 3.13, Tailscale (hostname & IP), Hermes Desktop directory, and config status.
  2. **PC installation & setup (1 click)** — creates `bridge\.venv` with SHA-256 hash verification, locks NTFS ACLs on `.private\`, fetches the Tailscale HTTPS certificate, writes `desktop\desktop-app.json` in Stock Hermes mode, registers optional autostart, and **automatically starts Bridge in the background** (`--follow-hermes`).
  3. **Install the Android app (QR APK)** — displays a QR code for `Hermes-Mobile-release.apk` on GitHub Releases (when `apk_release_url` / `GITHUB_APK_RELEASE_URL` is configured) or a single-use QR code (valid 2 min, `max_uses=1`, bound to exact `SHA-256`) downloading a local build directly from your PC over Tailscale. *(Sideloaded open-source APKs require allowing installation from unknown sources; on Samsung devices, temporarily disable Auto Blocker during install/update.)*
  4. **Pair your phone with this PC** — generates a 2-minute `hermes-mobile://pair?...` QR/link and **automatically opens the PC approval dialog with the SHA-256 key fingerprint** once scanned. By default only the default profile is granted (least privilege); full multi-profile access can be ticked during approval or toggled anytime under **Manage devices**.
  5. **Summary + Repair tool** — the **Repair tool** button in the top bar runs 9 environment checks and applies safe automatic fixes.

*(The equivalent PowerShell CLI workflow for power users follows below.)*

---

## Prerequisites

| Component | Requirement |
|---|---|
| PC OS | Windows 11 / 10 (64-bit) with **Hermes Desktop (Agent 1.0)** running |
| Python | Python **3.13** (`>=3.13,<3.14`, `uv` recommended) |
| Private network | **Tailscale** installed and signed in on both PC and Android (with **MagicDNS** and **HTTPS Certificates** enabled in the Tailscale admin console) |
| Android | Android **12+** (`minSdk 31`) **with an OS screen lock enabled (PIN / pattern / biometrics)** — required by Hardware Vault; optionally **JDK 17** (or Android Studio JBR) + Android SDK to build APKs locally |

---

## Step 1 — Environment Diagnostics (`doctor`)

From the repository root, run:

```powershell
.\setup.ps1 doctor
```

This command is 100% **read-only** — it checks Python, `bridge\.venv`, local Stock Hermes Desktop availability, Tailscale hostname & IP, `.private\` NTFS ACLs, `desktop\desktop-app.json`, TLS SPKI pin `sha256/...`, and prints an exact `next_actions` checklist.

---

## Step 2 — Isolated Python Environment for Bridge

Create a dedicated `.venv` exclusively for Bridge (never share Hermes's own environment):

```powershell
Set-Location .\bridge
uv sync --frozen --no-dev --python 3.13
Set-Location ..
```

*(Manual fallback without `uv`, run from the repository root: `python -m venv bridge\.venv`, then `.\bridge\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: --no-deps -r bridge\requirements-runtime.lock`, and finally `(Resolve-Path .\bridge\src).Path | Set-Content -Encoding utf8 bridge\.venv\Lib\site-packages\hermes_mobile_bridge.pth` — or run `.\setup.ps1 repair --apply`.)*

---

## Step 3 — PC Configuration Wizard (`init`)

Preview configuration safely first (**dry-run**, zero disk writes):

```powershell
.\setup.ps1 init --interactive
```

Once the preview looks right, apply it (creates `.private\`, locks `.private\` NTFS ACLs to your user, `SYSTEM`, and `Administrators`, generates `desktop\desktop-app.json` in `backend_mode: "stock"`, and with `--generate-tls` fetches the Tailscale HTTPS certificate):

```powershell
.\setup.ps1 init --interactive --generate-tls --apply
```

> **Note:** `init` never overwrites an existing `desktop\desktop-app.json` without `--force` and never terminates `Hermes.exe`.

---

## Step 4 — Start Bridge (Autonomous `--follow-hermes` Mode)

1. Launch official **Hermes Desktop** (unmodified, no plugins).
2. Start Bridge in the background (or register lightweight per-user Startup autostart — no administrator privileges required):
   ```powershell
   .\tools\Start-HermesBridge.ps1 -Background
   .\tools\Start-HermesBridge.ps1 -RegisterAutostart
   ```
   By default Bridge runs in **`--follow-hermes`** mode: it opens its Tailscale HTTPS port only while same-user Stock Hermes Desktop is running, and when Hermes exits it closes notification streams with WS `4408` and shuts down the port. Pass `-KeepAlive` only if you explicitly want the port to stay open when Hermes is closed.
3. Run `.\setup.ps1 doctor` and follow its `--bridge-url` check command. `configuration_ready` reflects saved config, whereas `ready` requires confirmed live Bridge + Hermes Desktop connectivity. If you change the Hermes home, address, or port while Bridge is already running, restart Bridge to load the new config (launching a second instance does not reload an active instance).

---

## Hardware Vault (`Sejf Sprzętowy`) & Sealed Profiles

- **Hardware Vault (permanently active on Android):**
  - Requires an OS screen lock (PIN / pattern / biometrics), prefers hardware-backed P-256 keys (`StrongBox` / `TEE`), and verifies live backing via `KeyInfo.securityLevel` on startup (with an explicit badge in Settings).
  - Session Bearer tokens live **strictly in RAM** — never written to disk. Screen-off (`ACTION_SCREEN_OFF`) immediately wipes the RAM token and triggers best-effort server-side revocation (`POST /mobile/v1/device-auth/lock`). Moving the app to the background also locks immediately, except during an active <= 90 s system file/camera picker or an explicitly active non-Sealed Live Voice FGS session.
  - `FLAG_SECURE` (blocking screenshots and Recents previews), Autofill, Content Capture, and Assist blocking are permanently enabled.
  - For **normal** profiles, the open conversation stays in RAM across screen lock (unlocking returns to the same thread) and is cleared on full app exit.
- **Sealed Profiles (toggleable per profile in Android Settings):**
  - Zero disk persistence: no conversation cache, no disk outbox, images and videos (`ByteArrayMediaDataSource`) play strictly from RAM, and disk-writing camera capture is blocked.
  - Sealed RAM is wiped immediately on screen lock, chat switch, or profile purge.
  - Text inputs block clipboard copy/cut (including `Ctrl+C`/`Ctrl+X`), hide the clipboard menu, and disable personalised keyboard learning (`IME_FLAG_NO_PERSONALIZED_LEARNING`).
  - Exporting a file from a Sealed chat requires an explicit temporary export unlock in that chat's header and resets immediately on leaving the chat or locking the phone.
  - Lock-screen notifications for Sealed profiles display **only the profile name** (never the chat title).

---

## Privacy, Voice (`VoiceStudio` / `ElevenLabs`), and Disk Encryption

- **PC disk encryption:** `.private/bridge/metadata.sqlite3` is protected by NTFS ACLs (current user SID, `SYSTEM`, and `Administrators` only). On shared or portable machines, enable **BitLocker**.
- **Local voice (`VoiceStudio`, optional external adapter):** not bundled in the public repository; remains inactive (`local_available: false`) until you point `desktop/desktop-app.json` (`"voice_studio_dir": "C:\\path\\to\\voice-studio"`) or `HERMES_VOICE_STUDIO_DIR` at your own local directory. Minimal contract: an absolute, symlink-free directory containing a regular `voice_bridge.py` exposing `request(payload: dict, timeout: int = 280) -> dict` supporting `{"op": "stt", "wav": "<base64 PCM16 WAV>"}` → `{"text": "..."}` and `{"op": "tts", "text": "..."}` → `{"wav": "<base64 PCM16 WAV>"}`. Verify readiness via `GET /mobile/v1/voice/providers` (`"local_available": true`) and in Android **Settings → Voice**. All audio stays 100% local on your PC.
- **Cloud voice (`ElevenLabs`, optional):** disabled by default (`"allow_cloud_voice": false`). After explicitly enabling it on PC and storing your own Bridge API key (DPAPI in `.private/bridge/elevenlabs.dpapi` or `ELEVENLABS_API_KEY` — Bridge never reads Hermes `.env`), STT recordings and chosen TTS replies are sent over HTTPS to `api.elevenlabs.io` only for devices that explicitly opt in (zero silent fallback).

---

## Step 5 — Install & Build the Android App (and OTA Updates)

### Installing a Prebuilt APK or via Single-Use PC QR
- **From GitHub Releases:** download the signed release APK onto your phone (Step 3 of the wizard shows a direct QR code when `apk_release_url` / `GITHUB_APK_RELEASE_URL` is configured). **Important for automatic OTA:** Bridge reads `manifest.json` from GitHub Releases and requires an APK asset in the same release with the **exact filename** listed in `apk_filename` (e.g. `Hermes-Mobile-1.0.0-vc100-<sha256[:12]>.apk` produced by `tools\publish_ota_release.py` — do not rename it without updating the manifest).
- **Directly from your PC over Tailscale:** pick one of the build recipes below. The publisher writes `manifest.json` and `Hermes-Mobile-<version>-vc<code>-<sha256[:12]>.apk`, and `.\setup.ps1 apk-qr` prints a 2-minute single-use `apk_url` plus SHA-256 (or scan the QR in Step 3 of the wizard).
- **Optional update notifications:** when `github_updates_repo` / `DEFAULT_GITHUB_UPDATES_REPO`, publisher certificate pin (`HERMES_OTA_SIGNER_SHA256` / `DEFAULT_RELEASE_SIGNER_SHA256`), and `check_github_updates: true` are configured, Android displays a non-intrusive dismissible (`X`) update banner above the chat list. Before serving any update, PC Bridge cryptographically verifies **APK Signature Scheme v2/v3** (rejecting `v3.1` injections, `ZIP64`, key rotation `0x3BA06F8C` / `0x559F8B02`, and SDK range mismatches) and binary **`AndroidManifest.xml`** (`package_id` + `versionCode`), staging atomically under `.ota-publish.lock`.
- **Single-instance Bridge lock (`bridge.lock`):** Bridge holds a non-blocking OS lock in `.private/bridge/bridge.lock` (Windows `msvcrt.locking` / POSIX `flock`), preventing duplicate instances or corrupted `status.json`.

### Building Locally from Source
Two APK variants are available (both `isDebuggable = false` and R8-shrunk):
- **Preview variant (`assembleDebug`):** package `org.hermesmobile.app.preview`, output `android\app\build\outputs\apk\debug\app-debug.apk` (no `signing.properties` needed).
- **Release variant (`assembleRelease`):** package `org.hermesmobile.app`, output `android\app\build\outputs\apk\release\app-release.apk` (requires `android\signing.properties` from `android\signing.properties.example` or env vars `HERMES_RELEASE_STORE_FILE`, `HERMES_RELEASE_STORE_PASSWORD`, `HERMES_RELEASE_KEY_ALIAS`, `HERMES_RELEASE_KEY_PASSWORD`).

Choose **one** procedure below. Requires JDK 17 and Android SDK with Build Tools. Obtain your signing certificate SHA-256 via `.\android\gradlew.bat -p .\android signingReport` for the chosen variant (do not use the APK file hash). If you override `HERMES_APP_ID`, adjust the package ID accordingly and keep the `.preview` suffix only on debug.

`$env:` variables apply only to the current PowerShell window and processes launched from it. Default OTA dir is `.private\ota`. If using autostart, set `HERMES_OTA_DIR`, `HERMES_OTA_PACKAGE_ID`, and `HERMES_OTA_SIGNER_SHA256` in your Windows user environment before next sign-in. Replace `https://pc.example.ts.net:8443` with your own Tailscale hostname and port from Step 3.

### Local preview build

Installs side by side with the production release. Uses a separate `.private\ota-preview` directory and your debug certificate fingerprint.

Open PowerShell in the project root, stop any running Bridge of this installation, keep Hermes Desktop open, and use the same window throughout:

```powershell
& .\android\gradlew.bat -p .\android assembleDebug
if ($LASTEXITCODE -ne 0) { throw 'APK build failed.' }

$apk = '.\android\app\build\outputs\apk\debug\app-debug.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota-preview'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app.preview'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'Trusted preview certificate SHA-256').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Invalid fingerprint.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'Failed to publish APK.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Check Bridge startup.' }
$endpoint = (Read-Host 'HTTPS endpoint with port from Step 3').TrimEnd('/')
$state = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $state.ready) { throw 'Wait for Bridge to connect to Hermes Desktop and retry.' }
.\setup.ps1 apk-qr
```

### Local release build

Configure release signing as described above and use your release certificate SHA-256. Confirm Gradle produced a signed `app-release.apk` before publishing.

Open PowerShell in the project root, stop any running Bridge of this installation, keep Hermes Desktop open, and use the same window throughout:

```powershell
& .\android\gradlew.bat -p .\android assembleRelease
if ($LASTEXITCODE -ne 0) { throw 'APK build failed.' }

$apk = '.\android\app\build\outputs\apk\release\app-release.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'Trusted release certificate SHA-256').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Invalid fingerprint.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'Failed to publish APK.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Check Bridge startup.' }
$endpoint = (Read-Host 'HTTPS endpoint with port from Step 3').TrimEnd('/')
$state = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $state.ready) { throw 'Wait for Bridge to connect to Hermes Desktop and retry.' }
.\setup.ps1 apk-qr
```

---

## Step 6 — Pair Your Phone with PC (`pair-ui` / `pair`) — Wireless

Pairing runs **wirelessly over Tailscale**. The `td1_` invite is single-use, valid for 2 minutes, and contains your PC endpoint, TLS certificate pin, and invite code.

1. On your PC, open the pairing window (or go to Step 4 of the wizard):
   ```powershell
   .\setup.ps1 pair-ui
   # or terminal-only:
   .\setup.ps1 pair
   ```
2. On your phone (with Tailscale active and OS screen lock enabled; the app starts in English UK with a 5-language flag switcher right on the first pairing screen), open the invite via:
   - **QR code:** scan with your phone camera and tap the `hermes-mobile://pair?...` link — opens Hermes Mobile pre-filled.
   - **Link or manual entry:** paste the URI or enter **Endpoint**, **TLS Pin**, and **Invite code**.
3. Tap **“Pair • confirm on PC”** and confirm hardware key creation with biometrics/PIN.
4. On your PC, compare the 64-hex key `fingerprint` and approve the phone:
   - **In the wizard (`pair-ui`):** the approval dialog pops up automatically; you can optionally grant access to all local profiles right away (or toggle it later under **Manage devices**).
   - **In PowerShell (from the project root):**
     ```powershell
     # 1. Read PAIRING_ID, DEVICE_ID, and 64-hex FINGERPRINT from pending_device_keys:
     & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" status
     # 2. Required (default profile):
     & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" approve-pairing <PAIRING_ID> --fingerprint <FINGERPRINT>
     # 3. Optional (all local profiles):
     & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" grant-local-profiles <DEVICE_ID> --app-config ".\desktop\desktop-app.json"
     ```

---

## Step 7 — Background Notifications (Tailscale `wk1_*`, Zero Firebase)

Notifications (pending approval with a single **“Review request”** action, `clarify`, and finished replies) arrive **directly from your PC over Tailscale** (authenticated, TLS-pinned WebSocket `/mobile/v1/notifications/stream`) using a dedicated **`wk1_*` (wake-only)** token that has zero access to chats, history, or files (every chat endpoint returns `403 WAKE_TOKEN_SCOPE_DENIED`).

1. In the Android app: **Settings → Notifications** → grant notification permission and keep “Background notifications (Tailscale)” enabled.
2. Tap **“Disable battery optimisation for Hermes”** so Android does not freeze the stream while Hermes is working on your PC.
3. **Privacy & lifecycle:** the app intentionally omits `RECEIVE_BOOT_COMPLETED` (it does not auto-start after phone reboot). The stream starts after unlocking the app, stays active while the phone screen is locked (showing profile + chat title for normal profiles, **profile name only** for **Sealed** profiles), and **stops automatically** when you close Hermes Desktop on your PC.

---

## Repair Tool (`repair`) — Diagnostics & Safe Auto-Fix

If anything stops working, click **Repair tool** in the wizard header or run:

```powershell
.\setup.ps1 repair            # read-only diagnostics
.\setup.ps1 repair --apply    # also applies safe, reversible fixes
```

It checks 9 areas: project files, `bridge\.venv` (including Python 3.13 & lockfile match), `.private\` NTFS ACLs, **Tailscale** (CLI, sign-in, MagicDNS, host/IP match), **TLS certificate** (presence, expiry, SAN match, pin), `desktop-app.json`, Bridge database (including attachment staging usage vs 100 files / 100 MiB), local Stock Hermes Desktop availability, and live Bridge health. The **Copy report** button redacts hostnames, IPs, pins, and tokens automatically.

For `repair` and `repair --apply`, exit code `2` means existing database verification could not complete (e.g. database busy — retry once unlocked), exit code `1` indicates errors such as database corruption, and exit code `0` indicates no errors (warnings may still be listed).

### Recovering the Bridge database

`cli backup` creates a backup of the current database. If you encounter an integrity error, restore from an earlier verified backup of the same installation:

1. Stop the Bridge process completely and confirm it is not running in the background. Simply closing Hermes Desktop leaves Bridge waiting for Hermes to reopen.
2. Preserve the damaged `metadata.sqlite3` together with any `-wal`, `-shm`, and `-journal` files by moving the full set into a separate protected directory. Never mix old WAL/journal files with a restored database.
3. Verify `PRAGMA integrity_check` on a separate copy of your backup and continue only if it returns `ok`.
4. With Bridge stopped, restore the verified copy to `.private\bridge\metadata.sqlite3` and run `.\setup.ps1 repair` (without `--apply`). Inspect the database check and paired devices list before restarting Bridge. Restoring an older backup reverts metadata changes made after that backup was taken.

### Attachment buffer (retention & manual cleanup)
Terminal submitted attachments are pruned automatically after **14 days** (and oldest-first as usage approaches the 100 files / 100 MiB budget; active tasks are always protected). Check usage via `.\setup.ps1 repair` or prune manually:

```powershell
& ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" prune-submitted-artifacts --older-than-hours 24
```

---

## Reverting Changes (Autostart, Config Backups & Legacy Rollback)

In Stock Hermes mode, no Hermes Desktop files are ever modified:
- Remove Windows autostart: `.\tools\Start-HermesBridge.ps1 -RemoveAutostart`
- Previous `desktop-app.json` backups (created on `--force`): `.private\setup-backups\desktop-app-*.json` (`--force` preserves configured voice, update settings, and custom port by default; pass `--reset-options` for a full reset).

Older installations migrated from the retired `desktop_link` mode kept plugin backups under `.private\setup-backups\<dir>\manifest.json` and can be reverted via:

```powershell
.\setup.ps1 status
.\setup.ps1 rollback --backup "<BACKUP_PATH>" --apply
```
