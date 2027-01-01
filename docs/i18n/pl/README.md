# Hermes Mobile

**Języki:** [English (UK)](../../../README.md) · **Polski** · [Deutsch](../de/README.md) · [Español](../es/README.md) · [Français](../fr/README.md)

Prywatna, w 100% lokalnie hostowana aplikacja towarzysząca na Androida oraz prywatny PC Bridge dla **Hermes Agent 1.0 (*The Olympus Release*)** na Windows.

> **Niezależny projekt:** Hermes Mobile jest niezależnym projektem open-source i **nie jest w żaden sposób powiązany z Nous Research, ani przez nich wspierany czy oficjalnie rekomendowany**.

## Pobieranie i instalacja (Windows — 1 plik)

1. **[Pobierz `Hermes-Mobile-Windows-v1.1.0.zip`](https://github.com/Lignari/hermes-mobile/releases/latest/download/Hermes-Mobile-Windows-v1.1.0.zip)** *(kompletna paczka: `HermesMobileSetup.exe` + lokalny PC Bridge — nie musisz pobierać osobnego ZIP-a z kodem; wszystkie pliki wydania i sumy kontrolne są też w [GitHub Releases](https://github.com/Lignari/hermes-mobile/releases/latest))*.
2. **Rozpakuj** do dowolnego folderu (np. `C:\HermesMobile`) i kliknij dwukrotnie **`HermesMobileSetup.exe`** *(jeśli starszy Bridge już działa lub był zainstalowany, kreator automatycznie go wykryje i zaktualizuje w 1 klik — zatrzyma stary proces, zaktualizuje Autostart oraz przeniesie certyfikat TLS, sparowane urządzenia i ustawienia bez ponownego parowania; CLI: `.\setup.ps1 upgrade --apply`)*.
3. Przejdź przez 5-krokowy kreator (przełącznik języka **EN / PL / DE / ES / FR** w górnym pasku) — Krok 3 pokaże kod QR do pobrania aplikacji Android prosto na telefon.

- **Zero chmury Nous / zero centralnego serwera:** bez konta Nous Portal, bez przekaźników w chmurze i bez chmurowej bazy rozmów. Twój lokalny Hermes Desktop / Gateway pozostaje jedynym właścicielem rozmów, historii, plików i zgód.
- **Prywatny transport Tailscale HTTPS:** wyłącznie TLS 1.3 + ścisłe przypięcie certyfikatu SPKI (`sha256/...`), bez wystawiania portów do internetu. *(Tailscale koordynuje tunel WireGuard bez dostępu do treści zaszyfrowanej TLS 1.3; ruch API do modeli LLM zależy wyłącznie od dostawcy skonfigurowanego przez Ciebie w Hermesie na PC.)*
- **Sejf Sprzętowy (`Hardware Vault`) na Androidzie:** stała brama blokady ekranu/biometrii przy wejściu i `ACTION_SCREEN_OFF`, sprzętowe klucze ECDSA P-256 w AndroidKeyStore preferujące StrongBox/TEE z weryfikacją na żywo przez `KeyInfo` w Ustawieniach (wyłącznie parowanie `td1_`), krótkotrwałe tokeny Bearer wyłącznie w RAM (zero tokenów sesji na dysku), obowiązkowy nieprzełączalny `FLAG_SECURE` oraz blokada Autofill/ContentCapture/Assist. Zwykłe profile zostają w RAM przez blokadę telefonu i czyszczą się po pełnym zamknięciu aplikacji.
- **Profile Zamknięte (`Sealed`):** tryb zero-dyskowy per profil — wiadomości, obrazy i wideo (`ByteArrayMediaDataSource`) działają wyłącznie w RAM i są czyszczone natychmiast przy blokadzie telefonu lub przełączeniu rozmowy; brak cache/outboxa na dysku, blokada aparatu zapisującego na dysk, blokada schowka + `NoCopyTextToolbar` + `IME_FLAG_NO_PERSONALIZED_LEARNING`, tymczasowe odblokowanie eksportu per czat oraz powiadomienia na ekranie blokady pokazujące wyłącznie nazwę profilu.
- **Autonomiczny cykl życia `--follow-hermes`:** PC Bridge otwiera port Tailscale HTTPS tylko wtedy, gdy działa stockowy Hermes Desktop, weryfikuje SID bieżącego użytkownika na nazwanym potoku Windows (lub `0600` + `SO_PEERCRED` na POSIX), zamyka strumień powiadomień kodem WS `4408` i zwalnia port po zamknięciu Hermesa, a usługa powiadomień na Androidzie zatrzymuje się automatycznie (użyj `-KeepAlive` tylko jeśli świadomie chcesz utrzymywać port zawsze otwarty).
- **Bezpośrednie powiadomienia w tle (zero Firebase):** beztreściowe sygnały budzące wędrują tym samym prywatnym kanałem Tailscale z wydzielonym tokenem wake-only `wk1_*` (`403 WAKE_TOKEN_SCOPE_DENIED` na wszystkich endpointach czatu i sterowania). Zero Firebase, zero konta Google i brak `RECEIVE_BOOT_COMPLETED`.
- **Instalacja APK przez QR i nienachalne aktualizacje:** Krok 3 kreatora PC daje kod QR do GitHub Releases (po skonfigurowaniu `apk_release_url` / `GITHUB_APK_RELEASE_URL`) albo jednorazowy kod QR po Tailscale powiązany z `expected_sha256` (`.\setup.ps1 apk-qr`). Android pokazuje opcjonalny, zamykalny (`X`) baner aktualizacji chroniony weryfikacją kryptograficzną APK Signature Scheme v2/v3 + binarnego `AndroidManifest.xml` (AXML).
- **Lokalny głos i czyste załączniki:** opcjonalny zewnętrzny adapter lokalny **VoiceStudio PC** (`voice_studio_dir`, niedołączony do repozytorium) i Live Voice Chat (stabilny lokalny VAD z przełącznikiem w UI, ciągły FGS w tle i opcjonalny pływający dymek na odblokowanym ekranie dla profili nie-Sealed), opcjonalny ElevenLabs wyłącznie na PC (zero cichego fallbacku), polski normalizator TTS, pobieranie mediów i plików wynikowych (zapis oryginalnych bajtów, „Otwórz” przez `FileProvider`, panel „Pliki w tej rozmowie”, 30-dniowe okno workspace) oraz do **5 załączników** w jednej wiadomości z ochroną przed bombami dekompresyjnymi.
- **Edycja Remote Workstation & Tablet (`v1.1.0`):** odporne powiadomienia w tle + powiadomienie `InboxStyle` aktywnych rozmów (wyłącznie nie-Sealed), odświeżanie czatu i listy na żywo (`WSS /mobile/v1/live`), rozwijana chronologiczna lista operacji narzędziowych, 2-kolumnowy **Split View** na tablecie (`≥ 840 dp`), skrót **`Ctrl+Enter`** + rozwijany edytor promptów, filtr **Aktywne / Decyzje**, wybór projektu w nowej rozmowie oraz karta **Zdrowie PC i certyfikat TLS** w Ustawieniach.

## Szybki start (Windows PC)

### Opcja A — 1-klikowy kreator graficzny (Zalecane)
- **Gotowy kreator (`HermesMobileSetup.exe`, osobny artefakt wydania):** pobierz i rozpakuj archiwum źródłowe **tego samego wydania**, a następnie uruchom **`HermesMobileSetup.exe`** (albo zbuduj go lokalnie w Pythonie 3.13 przez `python tools\build_setup_exe.py`). Plik `.exe` zawiera interfejs (z przełącznikiem **5 języków na żywo: EN / PL / DE / ES / FR**, domyślnie angielski UK), logikę konfiguracji i `segno` do kodów QR, i korzysta z rozpakowanego folderu projektu — jeśli go nie wykryje automatycznie, wskaż folder przyciskiem **Zmień…**.
- **Ze źródeł:** uruchom `.\setup.ps1 wizard` (lub `python tools\hermes_mobile_wizard.py`) systemowym **Pythonem 3.13** z `tkinter`. Kreator sam utworzy `bridge\.venv` w Kroku 2.

5-krokowy kreator sprawdza wymagania, tworzy `bridge\.venv`, blokuje uprawnienia NTFS `.private/`, konfiguruje Tailscale HTTPS w trybie **Stock Hermes** bez patchy (`backend_mode: "stock"`), rejestruje opcjonalny autostart, uruchamia Bridge w tle w trybie `--follow-hermes`, pomaga zainstalować APK przez QR i paruje telefon z automatycznie otwieranym oknem potwierdzenia 64-znakowego odcisku klucza na PC.

### Opcja B — PowerShell CLI
1. Sprawdź środowisko:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 doctor
   ```
2. Utwórz izolowane środowisko Python 3.13 dla Bridge:
   ```powershell
   Set-Location .\bridge
   uv sync --frozen --no-dev --python 3.13
   Set-Location ..
   ```
3. Skonfiguruj PC w trybie Stock z blokadą `.private/` i certyfikatem Tailscale:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 init --interactive --generate-tls --apply
   ```
4. Uruchom Bridge w tle (`--follow-hermes`; dodaj `-RegisterAutostart` dla autostartu lub `-KeepAlive` dla stałego nasłuchu):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Start-HermesBridge.ps1 -Background
   ```
5. Zainstaluj APK na Androidzie (z GitHub Releases lub przez jednorazowy QR po Tailscale):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 apk-qr
   ```
6. Wygeneruj 2-minutowe zaproszenie i zatwierdź telefon:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair-ui
   # lub wyłącznie w terminalu:
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair
   ```

Kompletny przewodnik krok po kroku znajduje się w **[docs/i18n/pl/INSTALL.md](INSTALL.md)** (dokumentacja techniczna Bridge: [bridge/README.md](../../../bridge/README.md), bezpieczeństwo: [SECURITY.md](../../../SECURITY.md)).

## Bezpieczeństwo

Zgłaszaj podatności prywatnie przez GitHub Security Advisories zgodnie z **[SECURITY.md](../../../SECURITY.md)**. Przed publikacją własnego forka uruchom skaner wycieków:

```powershell
.\bridge\.venv\Scripts\python.exe tools\pre_opensource_audit.py --strict
```
