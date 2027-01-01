# Hermes Mobile

**Sprachen:** [English (UK)](../../../README.md) · [Polski](../pl/README.md) · **Deutsch** · [Español](../es/README.md) · [Français](../fr/README.md)

Datenschutzorientierte, zu 100 % selbst gehostete native Android-Companion-App und private PC-Bridge für **Hermes Agent 1.0 (*The Olympus Release*)** unter Windows.

> **Hinweis zur Unabhängigkeit:** Hermes Mobile ist ein unabhängiges Open-Source-Projekt der Community und steht **in keiner Verbindung zu Nous Research und wird von Nous Research weder unterstützt noch gesponsert**.

## Download & Installation (Windows — 1 Datei)

1. **[`Hermes-Mobile-Windows-v1.1.0.zip` herunterladen](https://github.com/Lignari/hermes-mobile/releases/latest/download/Hermes-Mobile-Windows-v1.1.0.zip)** *(Komplettpaket: `HermesMobileSetup.exe` + lokale PC-Bridge — kein separates Quellcode-ZIP nötig; alle Release-Dateien und Prüfsummen findest du auch unter [GitHub Releases](https://github.com/Lignari/hermes-mobile/releases/latest))*.
2. **Entpacken** (z. B. nach `C:\HermesMobile`) und **`HermesMobileSetup.exe`** per Doppelklick starten *(wenn bereits eine ältere Bridge installiert ist/läuft, erkennt der Assistent sie automatisch und aktualisiert sie per 1 Klick — inkl. Übernahme von TLS-Zertifikat, gekoppelten Geräten und Einstellungen ohne Neukopplung; CLI: `.\setup.ps1 upgrade --apply`)*.
3. Dem 5-Schritte-Assistenten folgen (Sprachumschalter **EN / PL / DE / ES / FR** oben) — Schritt 3 zeigt einen QR-Code zur Installation der Android-APK direkt auf deinem Smartphone.

- **Keine Nous-Cloud / kein zentraler Server:** Kein Nous-Portal-Konto, kein Cloud-Relay und keine Cloud-Chatdatenbank. Dein lokales Hermes Desktop / Gateway bleibt die einzige Quelle für Unterhaltungen, Verlauf, Dateien und Freigaben.
- **Privater Tailscale-HTTPS-Transport:** Ausschließlich TLS 1.3 + striktes SPKI-Zertifikat-Pinning (`sha256/...`), keine öffentlichen Ports oder Portweiterleitungen. *(Tailscale koordiniert den WireGuard-Tunnel ohne Zugriff auf TLS-1.3-verschlüsselte Nutzdaten; LLM-API-Verkehr hängt allein von dem Modellanbieter ab, den du in Hermes auf deinem PC konfigurierst.)*
- **Hardware Vault (`Sejf Sprzętowy`) auf Android:** Permanente OS-Bildschirmsperre/Biometrie beim Start und bei `ACTION_SCREEN_OFF`, AndroidKeyStore-P-256-Geräteschlüssel (bevorzugt StrongBox/TEE mit Live-`KeyInfo`-Status in den Einstellungen; nur `td1_`-Kopplung), kurzlebige Bearer-Token ausschließlich im RAM (keine Sitzungstoken auf dem Datenträger), dauerhaft erzwungenes `FLAG_SECURE` sowie Autofill-/ContentCapture-/Assist-Sperre. Normale Profile bleiben über die Bildschirmsperre im RAM und werden beim vollständigen Schließen der App gelöscht.
- **Sealed-Profile (`Sealed`):** Zero-Disk-Modus pro Profil — Nachrichten, Bilder und Videos (`ByteArrayMediaDataSource`) verbleiben ausschließlich im RAM und werden bei Bildschirmsperre oder Chatwechsel sofort gelöscht; kein Disk-Cache/Outbox, Kamera-auf-Datenträger blockiert, schreibgeschützte Zwischenablage + `NoCopyTextToolbar` + `IME_FLAG_NO_PERSONALIZED_LEARNING`, temporäre Export-Freigabe pro Chat und Sperrbildschirm-Benachrichtigungen nur mit Profilnamen.
- **Autonomer `--follow-hermes`-Lebenszyklus:** Die PC-Bridge öffnet ihren Tailscale-HTTPS-Port nur solange offizielles Hermes Desktop läuft, prüft die Windows-Named-Pipe-SID desselben Benutzers (bzw. POSIX `0600` + `SO_PEERCRED`), beendet Benachrichtigungsstreams mit WS `4408` und schließt den Port beim Beenden von Hermes (nutze `-KeepAlive` nur, wenn der Port dauerhaft offen bleiben soll).
- **Direkte Hintergrundbenachrichtigungen (kein Firebase):** Inhaltsfreie Wecksignale laufen über denselben privaten Tailscale-Kanal mit separatem Wake-Only-Token `wk1_*` (`403 WAKE_TOKEN_SCOPE_DENIED` auf allen Chat-/Steuerungs-Endpunkten). Kein Firebase, kein Google-Konto und kein `RECEIVE_BOOT_COMPLETED`.
- **QR-APK-Installation & optionale Updates:** Schritt 3 des PC-Assistenten zeigt einen GitHub-Releases-QR-Code (wenn `apk_release_url` / `GITHUB_APK_RELEASE_URL` gesetzt ist) oder einen einmaligen, `expected_sha256`-gebundenen Tailscale-QR-Code (`.\setup.ps1 apk-qr`). Android zeigt ein optionales, schließbares (`X`) Update-Banner mit kryptografischer APK-Signature-Scheme-v2/v3- und AXML-Prüfung.
- **Lokale Sprache & saubere Anhänge:** Optionaler externer lokaler **VoiceStudio-PC**-Adapter (`voice_studio_dir`, nicht im Repository enthalten) & Live Voice Chat (stabiles lokales VAD mit UI-Schalter, kontinuierlicher FGS + optionales schwebendes Overlay auf entsperrtem Nicht-Sealed-Bildschirm), optionales PC-seitiges ElevenLabs ohne stilles Fallback, polnischer TTS-Normalisierer, On-Demand-Download von Medien/Ergebnisdateien (Originalbytes, „Öffnen“ via `FileProvider`, Dateiübersicht pro Chat, 30-Tage-Fenster) und bis zu **5 Anhänge** pro Nachricht mit Schutz gegen Dekompressionsbomben.
- **Remote Workstation & Tablet Edition (`v1.1.0`):** Robuste Hintergrundbenachrichtigungen + `InboxStyle`-Übersicht aktiver Chats (nur Nicht-Sealed), Live-Sync über `WSS /mobile/v1/live`, ausklappbare chronologische Tool-Operationen, 2-Spalten-**Split-View** auf Tablets (`≥ 840 dp`), **`Ctrl+Enter`** + erweiterbarer Prompt-Editor, Filter **Aktiv / Entscheidungen**, Projektauswahl bei neuen Chats sowie eine **PC-Status- & TLS-Zertifikat**-Karte in den Einstellungen.

## Schnellstart (Windows PC)

### Option A — 1-Klick-Assistent (Empfohlen)
- **Vorgefertigter Assistent (`HermesMobileSetup.exe`, separates Release-Artefakt):** Lade das Quellarchiv **desselben Releases** herunter, entpacke es und starte **`HermesMobileSetup.exe`** (oder baue es lokal mit Python 3.13 via `python tools\build_setup_exe.py`). Die `.exe` enthält die Oberfläche (mit **5-Sprachen-Umschalter: EN / PL / DE / ES / FR**, Standard Englisch UK), Setup-Logik und `segno`-QR-Unterstützung und nutzt deinen entpackten Projektordner — wähle ihn bei Bedarf über **Ändern…**.
- **Direkt aus den Quellen:** Starte `.\setup.ps1 wizard` (oder `python tools\hermes_mobile_wizard.py`) mit deinem System-**Python 3.13** (`tkinter`). Der Assistent erstellt `bridge\.venv` automatisch in Schritt 2.

Der 5-Schritt-Assistent prüft Voraussetzungen, richtet `bridge\.venv` ein, sperrt `.private/`-NTFS-ACLs, konfiguriert Tailscale HTTPS im Zero-Patch-Modus **Stock Hermes** (`backend_mode: "stock"`), registriert optionalen Autostart, startet Bridge im Modus `--follow-hermes`, hilft bei der APK-Installation per QR und koppelt dein Telefon über den automatisch erscheinenden 64-Hex-Fingerabdruck-Dialog.

### Option B — PowerShell CLI
1. Umgebung prüfen:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 doctor
   ```
2. Isolierte Python-3.13-Umgebung für Bridge erstellen:
   ```powershell
   Set-Location .\bridge
   uv sync --frozen --no-dev --python 3.13
   Set-Location ..
   ```
3. Interaktive Konfiguration im Stock-Modus inkl. `.private/`-ACL und TLS-Zertifikat:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 init --interactive --generate-tls --apply
   ```
4. Bridge im Hintergrund starten (`--follow-hermes`; `-RegisterAutostart` für Autostart, `-KeepAlive` für dauerhaft offenen Port):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Start-HermesBridge.ps1 -Background
   ```
5. APK auf Android installieren (GitHub Releases oder einmaliger Tailscale-QR):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 apk-qr
   ```
6. 2-Minuten-Kopplungseinladung erstellen und Telefon freigeben:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair-ui
   # oder nur im Terminal:
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair
   ```

Die vollständige Schritt-für-Schritt-Anleitung findest du in **[docs/i18n/de/INSTALL.md](INSTALL.md)** (technische Bridge-Doku: [bridge/README.md](../../../bridge/README.md), Sicherheit: [SECURITY.md](../../../SECURITY.md)).

## Sicherheit

Bitte melde Sicherheitslücken privat über GitHub Security Advisories gemäß **[SECURITY.md](../../../SECURITY.md)**. Führe vor jeder Veröffentlichung den Leak-Scanner aus:

```powershell
.\bridge\.venv\Scripts\python.exe tools\pre_opensource_audit.py --strict
```
