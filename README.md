# Hermes Mobile

**Languages:** **English (UK)** · [Polski](docs/i18n/pl/README.md) · [Deutsch](docs/i18n/de/README.md) · [Español](docs/i18n/es/README.md) · [Français](docs/i18n/fr/README.md)

Privacy-first, 100% self-hosted native Android companion app and private PC Bridge for **Hermes Agent 1.0 (*The Olympus Release*)** on Windows.

> **Independent Project Disclaimer:** Hermes Mobile is an independent, community-built open-source project and is **not affiliated with, endorsed by, or sponsored by Nous Research** in any way.

## Download & Install (Windows — 1 File)

1. **[Download `Hermes-Mobile-Windows-v1.1.0.zip`](https://github.com/Lignari/hermes-mobile/releases/latest/download/Hermes-Mobile-Windows-v1.1.0.zip)** *(all-in-one bundle: `HermesMobileSetup.exe` + local PC Bridge — no separate source ZIP needed; all release files and checksums are also on [GitHub Releases](https://github.com/Lignari/hermes-mobile/releases/latest))*.
2. **Unzip** it to any folder (e.g. `C:\HermesMobile`) and double-click **`HermesMobileSetup.exe`** *(if an older Bridge is already installed/running, the wizard automatically detects it and upgrades in 1 click — stopping the old process, updating Autostart, and migrating your TLS certificate, paired phones, and settings without re-pairing; CLI: `.\setup.ps1 upgrade --apply`)*.
3. Follow the 5-step wizard (live language switcher **EN / PL / DE / ES / FR** in the top bar) — Step 3 shows a QR code to install the Android APK directly onto your phone.

- **Zero Nous cloud / zero central server:** No Nous Portal account, no cloud relay, and no cloud chat database. Your local Hermes Desktop / Gateway remains the sole authority for conversations, history, files, and approvals.
- **Private Tailscale HTTPS transport:** TLS 1.3-only + strict SPKI certificate pinning (`sha256/...`), no public internet exposure or port forwarding. *(Tailscale coordinates the WireGuard tunnel without access to TLS 1.3-encrypted payloads; LLM API traffic depends solely on the model provider you configure in Hermes on your PC.)*
- **Hardware Vault (`Sejf Sprzętowy`) on Android:** Permanent OS screen-lock/biometric gate on app entry and `ACTION_SCREEN_OFF`, AndroidKeyStore P-256 device keys preferring StrongBox/TEE with live `KeyInfo` verification badge in Settings (showing hardware-backed vs software-fallback status; `td1_` pairing only, legacy non-device-key invites rejected), short-lived RAM-only Bearer tokens (zero session tokens on disk), mandatory non-toggleable `FLAG_SECURE`, and Autofill/ContentCapture/Assist blocking. Normal profiles stay in RAM across phone lock and wipe on full app close.
- **Sealed Profiles (`Profile Sealed`):** Per-profile zero-disk mode — messages, images, and videos (`ByteArrayMediaDataSource`) stay strictly in RAM and wipe immediately on phone lock or chat switch; no disk outbox/cache, camera-to-disk capture blocked, write-blocking clipboard + `NoCopyTextToolbar` + `IME_FLAG_NO_PERSONALIZED_LEARNING` on text inputs, per-chat temporary export unlock, and profile-name-only lock-screen wake notifications.
- **Autonomous `--follow-hermes` lifecycle:** PC Bridge binds its Tailscale HTTPS port only while stock Hermes Desktop is running, verifies the same-user Windows named pipe SID (or POSIX `0600` + `SO_PEERCRED`), closes active notification streams with WS `4408` and shuts down its port when Hermes exits, and Android's background notification service stops automatically (use `-KeepAlive` only if you explicitly want an always-open port).
- **Direct background notifications (zero Firebase):** Content-free wake signals travel over the same private Tailscale channel using a separate, strictly scoped `wk1_*` wake-only token (HTTP 403 `WAKE_TOKEN_SCOPE_DENIED` on all chat/control endpoints). No Firebase, no Google account, no third-party push server, and no `RECEIVE_BOOT_COMPLETED` background wakeups.
- **QR APK installation & optional non-forcing updates:** Step 3 of the PC wizard provides a GitHub Releases QR (when `apk_release_url` / `GITHUB_APK_RELEASE_URL` is configured) or a single-use `expected_sha256`-bound Tailscale QR (`.\setup.ps1 apk-qr`). Android shows an optional, dismissible (`X`) update banner backed by cryptographic APK Signature Scheme v2/v3 + binary `AndroidManifest.xml` (AXML) verification.
- **Local voice & clean attachments:** Optional external local **VoiceStudio PC** STT/TTS adapter (configured via `voice_studio_dir`, not bundled in this repository) & Live Voice Chat (stable local VAD with UI toggle, continuous minimized FGS + optional floating overlay bubble on unlocked non-Sealed screens), plus optional PC-only ElevenLabs with zero silent fallback; Polish TTS normalizer, WhatsApp-style on-demand media download (original-byte image saving, "Open" via `FileProvider`, per-chat Files panel, 30-day workspace window), and up to **5 attachments** per message with strict decompression-bomb guards.
- **Remote Workstation & Tablet Edition (`v1.1.0`):** Resilient background notification reconnect + active-chats `InboxStyle` Live Activity (non-Sealed only), live `WSS /mobile/v1/live` chat/list sync, expandable chronological tool operations list, 2-column Tablet **Split View** (`≥ 840 dp`), physical keyboard **`Ctrl+Enter`** + expandable prompt editor, quick **Active / Decisions** filter, project selection when creating sessions, and a **PC Health & TLS Certificate** expiry card in Settings.

## Quick Start (Windows PC)

### Option A — 1-Click Graphical Wizard (Recommended)
- **Prebuilt wizard (`HermesMobileSetup.exe`, separate release artifact):** download and unpack the source archive of the **same release**, then double-click **`HermesMobileSetup.exe`** (or build it locally after setting up Python 3.13 via `python tools\build_setup_exe.py`). The `.exe` bundles the GUI (with a live **5-language switcher: EN / PL / DE / ES / FR**, defaulting to English UK), setup logic, and `segno` QR support, and uses your unpacked Hermes Mobile project folder (`bridge/`, `tools/desktop_port_server.py`, etc.) — if the wizard does not auto-detect it from its parent directory, select the unpacked root folder via **Change…**.
- **From a fresh source checkout:** run `.\setup.ps1 wizard` (or `python tools\hermes_mobile_wizard.py`) using your system **Python 3.13** (with standard `tkinter`; the wizard itself creates `bridge\.venv` in Step 2). Optional QR rendering in source mode uses `segno` (pre-bundled in the `.exe`); without `segno`, the pairing link and manual code are always available.

The 5-step GUI wizard checks prerequisites, sets up `bridge\.venv`, locks `.private/` NTFS ACLs, configures Tailscale HTTPS in zero-patch **Stock Hermes** mode (`backend_mode: "stock"`), registers optional Windows Bridge autostart, starts Bridge automatically in autonomous `--follow-hermes` mode, helps install the Android APK via QR, and pairs your phone with an auto-opening PC fingerprint confirmation dialog (compare the 64-hex fingerprint and approve) and multi-profile access controls.

### Option B — PowerShell CLI
1. Check your environment and get an exact checklist:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 doctor
   ```
2. Create the isolated Python 3.13 environment for Bridge:
   ```powershell
   Set-Location .\bridge
   uv sync --frozen --no-dev --python 3.13
   Set-Location ..
   ```
3. Run the interactive configuration wizard (dry-run by default; add `--apply` to write local gitignored config in `stock` mode & lock `.private/` NTFS ACLs):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 init --interactive --generate-tls --apply
   ```
4. Start the standalone Bridge in autonomous `--follow-hermes` mode (or register per-user autostart via `-RegisterAutostart`; add `-KeepAlive` to keep the port open even when Hermes Desktop is closed):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Start-HermesBridge.ps1 -Background
   ```
5. Install the APK on Android (from GitHub Releases or via a single-use Tailscale QR for a local OTA build):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 apk-qr
   ```
6. Mint a 2-minute pairing invitation & approve your phone (GUI or CLI):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair-ui
   # or terminal-only:
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair
   ```

> **Zero-patch Stock Hermes 1.0 on Windows (`v0.4+`):** Each user runs their own self-hosted Bridge on their own Windows PC. Bridge auto-discovers and connects exclusively to your local, unmodified **Hermes Agent 1.0 / Desktop / Gateway** (including custom `HERMES_HOME` directories) over a same-user SID-verified Windows named pipe (`identify` + `session-ticket`) and loopback API/WebSocket, and exposes `/mobile/v1` only on your private Tailscale interface (`100.64.0.0/10`) with your own TLS certificate and per-device pairing. No Hermes Core patches, no `app.asar` changes, and no shared/central server.

For the complete step-by-step installation, Hardware Vault & Sealed Profiles guide, TLS certificate setup, direct background notifications over Tailscale (no Firebase), Android APK build, and troubleshooting, see **[docs/INSTALL.md](docs/INSTALL.md)** (also available in [Polski](docs/i18n/pl/INSTALL.md) · [Deutsch](docs/i18n/de/INSTALL.md) · [Español](docs/i18n/es/INSTALL.md) · [Français](docs/i18n/fr/INSTALL.md)).

## Security

Please report security vulnerabilities privately via GitHub Security Advisories rather than public issues. See **[SECURITY.md](SECURITY.md)** for the full threat model and trust boundaries. Run the pre-release secret/leak scanner before publishing any fork:

```powershell
.\bridge\.venv\Scripts\python.exe tools\pre_opensource_audit.py --strict
```
