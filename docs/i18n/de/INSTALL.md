# Hermes Mobile — Installations- und Einrichtungsanleitung

**Sprachen:** [English (UK)](../../INSTALL.md) · [Polski](../pl/INSTALL.md) · **Deutsch** · [Español](../es/INSTALL.md) · [Français](../fr/INSTALL.md)

Diese Anleitung führt dich Schritt für Schritt durch eine saubere Installation und Konfiguration von **Hermes Mobile** (PC-Bridge + Android-App + direkte Hintergrundbenachrichtigungen über Tailscale — **ohne Firebase, ohne Hermes-Core-Patches, ohne `app.asar`-Umbau und ohne Chat-Cloud**; du benötigst lediglich dein eigenes **Tailscale**-Konto für das private VPN zwischen PC und Telefon). Alle Geheimnisse, Zertifikate und lokalen Einstellungen liegen ausschließlich in gitignorierten Pfaden (`.private/`, `desktop/desktop-app.json`, `android/signing.properties`).

> **Volle Kompatibilität mit Stock Hermes 1.0 unter Windows (`backend_mode: "stock"`):** Jeder Benutzer betreibt seine eigene lokale Bridge auf seinem Windows-PC. Die Bridge verbindet sich ausschließlich mit dem lokalen, unveränderten Hermes Desktop / Gateway über die Named Pipe desselben Benutzers (`\\.\pipe\hermes-gateway-<hash>` mit SID- und `SECURITY_IDENTIFICATION`-Prüfung) sowie kurzlebige `session-ticket`-Tickets. Standardmäßig läuft sie im **autonomen Modus `--follow-hermes`** — sie öffnet den Tailscale-HTTPS-Port nur solange Hermes Desktop läuft und schließt beim Beenden den Benachrichtigungsstream (`4408`) sowie den Port.

---

## Empfohlener Weg (1-Klick-Assistent `HermesMobileSetup.exe`)

Der grafische 5-Schritt-Assistent erledigt alles ohne Terminalbefehle (inkl. **5-Sprachen-Umschalter: EN / PL / DE / ES / FR** oben rechts; startet auf Englisch UK, per Klick auf `DE` sofort auf Deutsch):
- **Vorgefertigte `.exe` (separates Release-Artefakt):** Lade das Quellarchiv **desselben Releases** herunter, entpacke es und starte **`HermesMobileSetup.exe`** (oder baue sie lokal mit `python tools\build_setup_exe.py` unter Python 3.13). Die `.exe` nutzt den entpackten Projektordner — falls nötig, wähle ihn über **Ändern…**. *(Hinweis: Nicht EV-signierte PyInstaller-Dateien lösen oft Windows Defender SmartScreen aus; du kannst jederzeit die Release-SHA-256 prüfen oder `.\setup.ps1 wizard` direkt aus den Quellen starten.)*
- **Direkt aus den Quellen (ohne `.venv`):** Starte `.\setup.ps1 wizard` (oder `python tools\hermes_mobile_wizard.py`) mit deinem System-**Python 3.13** (`tkinter`). Der Assistent erstellt `bridge\.venv` automatisch in Schritt 2.
- **Ablauf der 5 Schritte:**
  1. **Systemprüfung (`doctor`)** — erkennt Python 3.13, Tailscale (Host & IP), Hermes-Desktop-Ordner und Konfigurationsstatus.
  2. **PC-Installation & Einrichtung (1 Klick)** — erstellt `bridge\.venv` mit SHA-256-Prüfung, sperrt `.private\`-NTFS-ACLs, ruft das Tailscale-HTTPS-Zertifikat ab, schreibt `desktop\desktop-app.json` im Stock-Modus, registriert optionalen Autostart und **startet die Bridge automatisch im Hintergrund** (`--follow-hermes`).
  3. **Android-App installieren (QR-APK)** — zeigt einen QR-Code zu GitHub Releases (falls `apk_release_url` / `GITHUB_APK_RELEASE_URL` gesetzt ist) oder einen einmaligen Tailscale-QR-Code (2 Min. gültig, `max_uses=1`, an exakte `SHA-256` gebunden). *(Sideloaded APKs erfordern das Zulassen unbekannter Quellen; auf Samsung-Geräten muss ggf. „Automatische Sperre“ / Auto Blocker vorübergehend deaktiviert werden.)*
  4. **Telefon koppeln** — erzeugt einen 2-Minuten-QR/Link `hermes-mobile://pair?...` und öffnet nach dem Scannen automatisch das PC-Bestätigungsfenster mit 64-Hex-Fingerabdruck. Standardmäßig wird nur das Standardprofil freigegeben; alle Profile lassen sich direkt beim Freigeben oder jederzeit unter **Geräte verwalten** umschalten.
  5. **Zusammenfassung + Reparatur-Tool** — über **🔧 Reparatur-Tool** stehen 9 Systemprüfungen und sichere Auto-Reparaturen bereit.

---

## Voraussetzungen

| Komponente | Anforderung |
|---|---|
| PC-System | Windows 11 / 10 (64-Bit) mit laufendem **Hermes Desktop (Agent 1.0)** |
| Python | Python **3.13** (`>=3.13,<3.14`, `uv` empfohlen) |
| Privates Netz | **Tailscale** auf PC und Android installiert und im selben Konto angemeldet (**MagicDNS** und **HTTPS Certificates** im Tailscale-Admin-Panel aktiviert) |
| Android | Android **12+** (`minSdk 31`) **mit aktiver Bildschirmsperre (PIN / Muster / Biometrie)** — erforderlich für Hardware Vault; optional **JDK 17** + Android SDK für lokale APK-Builds |

---

## Schritt 1 — Umgebungsdiagnose (`doctor`)

```powershell
.\setup.ps1 doctor
```

Reiner Lesezugriff — prüft Python, `bridge\.venv`, Stock Hermes Desktop, Tailscale-Host/IP, `.private\`-NTFS-ACLs, `desktop\desktop-app.json`, TLS-Pin und gibt exakte `next_actions` aus.

## Schritt 2 — Isolierte Python-Umgebung für Bridge

```powershell
Set-Location .\bridge
uv sync --frozen --no-dev --python 3.13
Set-Location ..
```

*(Ohne `uv`: `python -m venv bridge\.venv`, `.\bridge\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: --no-deps -r bridge\requirements-runtime.lock`, `(Resolve-Path .\bridge\src).Path | Set-Content -Encoding utf8 bridge\.venv\Lib\site-packages\hermes_mobile_bridge.pth` — oder `.\setup.ps1 repair --apply`.)*

## Schritt 3 — PC-Konfiguration (`init`)

```powershell
.\setup.ps1 init --interactive
.\setup.ps1 init --interactive --generate-tls --apply
```

> `init` überschreibt eine bestehende `desktop\desktop-app.json` niemals ohne `--force` und beendet `Hermes.exe` nicht.

## Schritt 4 — Bridge starten (autonomer Modus `--follow-hermes`)

1. Starte das offizielle **Hermes Desktop**.
2. Starte die Bridge im Hintergrund (oder registriere optionalen Benutzer-Autostart ohne Adminrechte):
   ```powershell
   .\tools\Start-HermesBridge.ps1 -Background
   .\tools\Start-HermesBridge.ps1 -RegisterAutostart
   ```
   Mit `-KeepAlive` bleibt der Port auch nach dem Schließen von Hermes offen.
3. Prüfe die Verbindung mit `.\setup.ps1 doctor` und dem angezeigten `--bridge-url`-Befehl.

---

## Hardware Vault & Sealed-Profile

- **Hardware Vault (auf Android immer aktiv):** Erzwingt OS-Bildschirmsperre, bevorzugt Hardware-Schlüssel (`StrongBox`/`TEE`, live geprüft via `KeyInfo.securityLevel`), hält Bearer-Token ausschließlich im RAM (sofortige Löschung bei `ACTION_SCREEN_OFF` + Server-Revocation), erzwingt dauerhaft `FLAG_SECURE` und sperrt Autofill/ContentCapture/Assist. Normale Profile bleiben über eine Sperre im RAM und leeren sich beim vollständigen Schließen der App.
- **Sealed-Profile (pro Profil in den Android-Einstellungen):** Kein Schreiben auf den Datenträger (kein Cache, keine Outbox, Bilder/Videos direkt aus dem RAM via `ByteArrayMediaDataSource`, Kamera-auf-Disk gesperrt), sofortiges RAM-Wipe bei Sperre/Chatwechsel, blockierte Zwischenablage & `IME_FLAG_NO_PERSONALIZED_LEARNING`, temporäre Export-Freigabe pro Chat und Sperrbildschirm-Benachrichtigungen nur mit Profilnamen.

---

## Datenschutz, Sprache (`VoiceStudio` / `ElevenLabs`) & Verschlüsselung

- **PC-Verschlüsselung:** `.private/bridge/metadata.sqlite3` ist durch NTFS-ACLs geschützt; auf mobilen oder geteilten PCs wird **BitLocker** empfohlen.
- **Lokale Sprache (`VoiceStudio`, optionaler externer Adapter):** Nicht im Repository enthalten; aktivierbar über `"voice_studio_dir"` in `desktop/desktop-app.json` oder `HERMES_VOICE_STUDIO_DIR` (absoluter, symlink-freier Ordner mit `voice_bridge.py` und `request(payload: dict, timeout: int = 280) -> dict` für `stt`/`tts`).
- **Cloud-Sprache (`ElevenLabs`, optional):** Standardmäßig deaktiviert (`"allow_cloud_voice": false`); API-Key ausschließlich DPAPI-verschlüsselt auf dem PC, kein stilles Fallback.

---

## Schritt 5 — Android-App installieren, lokal bauen & OTA

- **GitHub Releases:** Lade die signierte APK herunter (für automatisches OTA muss der APK-Dateiname im Release exakt dem Feld `apk_filename` in `manifest.json` entsprechen).
- **Lokal aus den Quellen (`assembleDebug` Preview `org.hermesmobile.app.preview` oder `assembleRelease` `org.hermesmobile.app`):**

### Lokaler Preview-Build

```powershell
& .\android\gradlew.bat -p .\android assembleDebug
if ($LASTEXITCODE -ne 0) { throw 'APK build failed.' }

$apk = '.\android\app\build\outputs\apk\debug\app-debug.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota-preview'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app.preview'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'SHA-256 des Preview-Zertifikats').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Ungültiger Fingerabdruck.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'APK konnte nicht veröffentlicht werden.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Bridge-Start prüfen.' }
$endpoint = (Read-Host 'HTTPS-Adresse mit Port aus Schritt 3').TrimEnd('/')
$state = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $state.ready) { throw 'Warte auf Verbindung zu Hermes Desktop und wiederhole.' }
.\setup.ps1 apk-qr
```

### Lokaler Release-Build

```powershell
& .\android\gradlew.bat -p .\android assembleRelease
if ($LASTEXITCODE -ne 0) { throw 'APK build failed.' }

$apk = '.\android\app\build\outputs\apk\release\app-release.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'SHA-256 des Release-Zertifikats').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Ungültiger Fingerabdruck.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'APK konnte nicht veröffentlicht werden.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Bridge-Start prüfen.' }
$endpoint = (Read-Host 'HTTPS-Adresse mit Port aus Schritt 3').TrimEnd('/')
$state = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $state.ready) { throw 'Warte auf Verbindung zu Hermes Desktop und wiederhole.' }
.\setup.ps1 apk-qr
```

---

## Schritt 6 — Telefon drahtlos koppeln (`pair-ui` / `pair`)

1. Starte `.\setup.ps1 pair-ui` (oder `.\setup.ps1 pair`).
2. Öffne die Einladung auf dem Telefon (die App startet auf Englisch UK mit 5-Flaggen-Sprachauswahl direkt auf dem ersten Kopplungsbildschirm) per QR-Code oder Link und tippe auf **„Pair • confirm on PC“** (DE: **„Koppeln • am PC bestätigen“**).
3. Vergleiche am PC den 64-Hex-Fingerabdruck und bestätige das Gerät (im Assistenten automatisch, oder per CLI):
   ```powershell
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" status
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" approve-pairing <PAIRING_ID> --fingerprint <FINGERPRINT>
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" grant-local-profiles <DEVICE_ID> --app-config ".\desktop\desktop-app.json"
   ```

---

## Schritt 7 — Hintergrundbenachrichtigungen (Tailscale `wk1_*`, ohne Firebase)

Benachrichtigungen (Freigabe mit einzelner Aktion **„Anfrage prüfen“ / „Review request“**, `clarify`, Antwort abgeschlossen) laufen direkt über Tailscale (`/mobile/v1/notifications/stream`) mit einem separaten Wake-Only-Token **`wk1_*`** (`403 WAKE_TOKEN_SCOPE_DENIED` auf allen Chat-Endpunkten).

1. Auf Android: **Einstellungen → Benachrichtigungen** → Systembenachrichtigungen erlauben und „Hintergrundbenachrichtigungen (Tailscale)“ aktiv lassen.
2. **Akkuoptimierung für Hermes deaktivieren**, damit Android den Stream nicht einfriert.
3. `RECEIVE_BOOT_COMPLETED` fehlt bewusst; der Stream startet nach dem Entsperren der App, zeigt bei **Sealed**-Profilen nur den Profilnamen und stoppt automatisch, sobald du Hermes Desktop auf dem PC schließt.

---

## Reparatur-Tool (`repair`) & Datenbank-Wiederherstellung

```powershell
.\setup.ps1 repair            # nur Diagnose
.\setup.ps1 repair --apply    # sichere Auto-Reparaturen ausführen
```

Exit-Code `2` bedeutet unvollständige DB-Prüfung (z. B. DB gesperrt), `1` Fehler, `0` keine Fehler.

### Bridge-Datenbank wiederherstellen
1. Beende den Bridge-Prozess vollständig (Hermes Desktop allein zu schließen beendet Bridge im Wartemodus nicht).
2. Sichere `metadata.sqlite3` zusammen mit `-wal`, `-shm` und `-journal` in einem separaten Ordner; mische niemals alte WAL-Dateien mit einem Backup.
3. Prüfe ein älteres Backup per `PRAGMA integrity_check` (`ok`).
4. Kopiere das geprüfte Backup nach `.private\bridge\metadata.sqlite3` und führe `.\setup.ps1 repair` ohne `--apply` aus, bevor du Bridge wieder startest.

### Anhangspuffer leeren & Autostart entfernen
```powershell
& ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" prune-submitted-artifacts --older-than-hours 24
.\tools\Start-HermesBridge.ps1 -RemoveAutostart
```
