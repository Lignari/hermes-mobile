# Hermes Mobile — Instrukcja instalacji i konfiguracji

**Języki:** [English (UK)](../../INSTALL.md) · **Polski** · [Deutsch](../de/INSTALL.md) · [Español](../es/INSTALL.md) · [Français](../fr/INSTALL.md)

Ten przewodnik prowadzi krok po kroku przez czystą instalację i konfigurację **Hermes Mobile** (PC Bridge + aplikacja Android + powiadomienia w tle bezpośrednio po Tailscale, **bez Firebase, bez patchy Hermes Core, bez przebudowy `app.asar` i bez chmury czatów** — wymagane jest jedynie własne konto **Tailscale** do prywatnej sieci VPN między Twoim PC a telefonem). Wszystkie sekrety, certyfikaty i konfiguracje lokalne trafiają wyłącznie do katalogów i plików objętych `.gitignore` (`.private/`, `desktop/desktop-app.json`, `android/signing.properties`).

> **Pełna zgodność ze stockowym Hermesem 1.0 na Windows (`backend_mode: "stock"`):** Każdy użytkownik uruchamia własny, lokalny Bridge na swoim komputerze PC. Bridge łączy się wyłącznie z lokalnym, niezmodyfikowanym Hermes Desktop / Gateway przez nazwany potok tego samego użytkownika (`\\.\pipe\hermes-gateway-<hash>` z weryfikacją SID i `SECURITY_IDENTIFICATION` na Windows) oraz krótkotrwałe bilety `session-ticket`. Domyślnie działa w trybie **autonomicznym (`--follow-hermes`)** — otwiera port HTTPS na Tailscale wyłącznie wtedy, gdy Hermes Desktop jest uruchomiony, a po jego zamknięciu zamyka strumień powiadomień (`4408`) i zwalnia port.

---

## Ścieżka zalecana (1-klikowy kreator graficzny `HermesMobileSetup.exe`)

Dla użytkowników nietechnicznych dostępny jest 5-krokowy kreator okienkowy bez wpisywania żadnych komend (z przełącznikiem **5 języków na żywo: EN / PL / DE / ES / FR** w prawym górnym rogu — startuje po angielsku UK, jednym kliknięciem przełączysz na `PL`):
- **Gotowy kreator `.exe` (osobny artefakt wydania):** rozpakuj archiwum źródłowe **tego samego wydania** Hermes Mobile, a następnie uruchom **`HermesMobileSetup.exe`** (albo zbuduj go lokalnie poleceniem `python tools\build_setup_exe.py` w Pythonie 3.13 — paczka EXE zawiera interfejs, tłumaczenia, logikę instalacyjną i `segno` do generowania kodów QR). Sam plik `.exe` potrzebuje rozpakowanego folderu projektu (`bridge\`, `tools\desktop_port_server.py` itd.) — jeśli kreator nie wykryje go automatycznie, wskaż go przyciskiem **Zmień…**. *(Uwaga: niepodpisane komercyjnym certyfikatem EV pliki PyInstaller mogą wywołać komunikat Windows Defender SmartScreen — zawsze możesz zweryfikować SHA-256 wydania lub uruchomić `.\setup.ps1 wizard` bezpośrednio ze źródeł.)*
- **Uruchomienie bezpośrednio ze źródeł (bez `.venv`):** uruchom `.\setup.ps1 wizard` (lub `python tools\hermes_mobile_wizard.py`) systemowym **Pythonem 3.13** z `tkinter`. Sam kreator utworzy izolowane środowisko `bridge\.venv` w Kroku 2.
- **Przebieg 5 kroków kreatora:**
  1. **Diagnostyka komputera (`doctor`)** — wykrywa Pythona 3.13, Tailscale (host i IP), folder Hermesa Desktop i stan konfiguracji.
  2. **Instalacja i konfiguracja PC (1 kliknięcie)** — tworzy `bridge\.venv` z weryfikacją hashy SHA-256, blokuje NTFS ACL dla `.private\`, pobiera certyfikat Tailscale HTTPS, zapisuje `desktop\desktop-app.json` w trybie Stock Hermes, rejestruje autostart i **automatycznie uruchamia Bridge w tle** (`--follow-hermes`).
  3. **Instalacja aplikacji na Androidzie (QR APK)** — pokazuje kod QR do `Hermes-Mobile-release.apk` na GitHub Releases (gdy skonfigurowano `apk_release_url` / `GITHUB_APK_RELEASE_URL`) albo jednorazowy kod QR (ważny 2 min, `max_uses=1`, powiązany z dokładnym `SHA-256`) pobierający lokalny build bezpośrednio z PC po Tailscale. *(Instalacja APK spoza Sklepu Play wymaga zezwolenia na nieznane źródła; na telefonach Samsung może wymagać czasowego wyłączenia funkcji Automatyczna blokada.)*
  4. **Parowanie telefonu z PC** — generuje 2-minutowy kod QR/link `hermes-mobile://pair?...`, a po zeskanowaniu go na telefonie **automatycznie otwiera okno zatwierdzenia z odciskiem klucza SHA-256**. Domyślnie nadawany jest profil domyślny (zasada najmniejszych uprawnień); pełny dostęp do wszystkich profili można zaznaczyć przy zatwierdzaniu albo przełączyć w każdej chwili w oknie **„Zarządzaj urządzeniami”**.
  5. **Gotowe + Narzędzie naprawy** — z każdego kroku dostępny jest przycisk **„🔧 Narzędzie naprawy”** (9 kontroli środowiska i bezpieczne auto-naprawy).

*(Poniżej opisano równoważną ścieżkę terminalową dla zaawansowanych użytkowników.)*

---

## Wymagania wstępne

| Komponent | Wymaganie |
|---|---|
| System PC | Windows 11 / 10 (64-bit) z działającym **Hermes Desktop (Agent 1.0)** |
| Python | Python **3.13** (`>=3.13,<3.14`, zalecane z `uv`) |
| Sieć prywatna | **Tailscale** zainstalowany i zalogowany na PC oraz na telefonie Android (z włączonym MagicDNS i HTTPS Certificates w panelu Tailscale) |
| Android | Android **12+** (`minSdk 31`) **z ustawioną blokadą ekranu (PIN / wzór / biometria)** — wymagane przez Sejf Sprzętowy; opcjonalnie **JDK 17** (lub Android Studio JBR) + Android SDK do lokalnego budowania APK |

---

## Krok 1 — Diagnostyka środowiska (`doctor`)

W katalogu głównym repozytorium uruchom:

```powershell
.\setup.ps1 doctor
```

Narzędzie jest w 100% **tylko do odczytu** — sprawdza Pythona, `bridge\.venv`, połączenie ze stockowym Hermes Desktop, wykrywa host i IP Tailscale, sprawdza uprawnienia NTFS dla `.private\`, ważność `desktop\desktop-app.json`, pin TLS `sha256/...` oraz wypisuje dokładną listę `next_actions`.

---

## Krok 2 — Izolowane środowisko Python dla Bridge

Utwórz osobne `.venv` wyłącznie dla Bridge (nigdy nie współdziel z innymi środowiskami):

```powershell
Set-Location .\bridge
uv sync --frozen --no-dev --python 3.13
Set-Location ..
```

*(Alternatywa ręczna bez `uv`, wykonywana z katalogu głównego repozytorium: `python -m venv bridge\.venv`, następnie `.\bridge\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: --no-deps -r bridge\requirements-runtime.lock`, a na końcu `(Resolve-Path .\bridge\src).Path | Set-Content -Encoding utf8 bridge\.venv\Lib\site-packages\hermes_mobile_bridge.pth` — albo uruchom `.\setup.ps1 repair --apply`.)*

---

## Krok 3 — Kreator konfiguracji PC (`init`)

Uruchom kreator najpierw w bezpiecznym trybie podglądu (**dry-run**, zero zmian na dysku):

```powershell
.\setup.ps1 init --interactive
```

Gdy podgląd jest poprawny, zapisz konfigurację (tworzy `.private\`, blokuje ACL NTFS na `.private\` wyłącznie dla Twojego konta, `SYSTEM` i `Administratorów`, generuje `desktop\desktop-app.json` w trybie `backend_mode: "stock"`, a z flagą `--generate-tls` pobiera certyfikat Tailscale HTTPS):

```powershell
.\setup.ps1 init --interactive --generate-tls --apply
```

> **Uwaga:** Kreator nigdy nie nadpisuje istniejącego `desktop\desktop-app.json` bez jawnej flagi `--force` i nigdy nie zamyka `Hermes.exe`.

---

## Krok 4 — Uruchomienie Bridge (tryb autonomiczny `--follow-hermes`)

1. Uruchom oficjalny **Hermes Desktop** (bez żadnych wtyczek i modyfikacji).
2. Uruchom Bridge w tle (albo zarejestruj lekki autostart użytkownika w menu Start — bez uprawnień administratora):
   ```powershell
   .\tools\Start-HermesBridge.ps1 -Background
   .\tools\Start-HermesBridge.ps1 -RegisterAutostart
   ```
   Domyślnie Bridge działa w trybie **`--follow-hermes`**: otwiera port HTTPS na Tailscale wyłącznie wtedy, gdy wykryje działającego stockowego Hermesa Desktop tego samego użytkownika, a po jego zamknięciu zamyka strumień powiadomień kodem `4408` i zamyka port. Jeśli świadomie chcesz utrzymywać port otwarty również przy zamkniętym Hermesie, dodaj przełącznik `-KeepAlive`.
3. Uruchom `.\setup.ps1 doctor` i wykonaj podane polecenie z `--bridge-url`. Pole `configuration_ready` opisuje konfigurację, a `ready` wymaga także potwierdzonego połączenia z Bridge i Hermes Desktop. Jeśli po zmianie katalogu Hermesa, adresu lub portu kreator zgłasza poprzednią konfigurację, zatrzymaj wyłącznie proces Bridge i uruchom go ponownie. Drugi start przy aktywnej instancji nie przeładowuje konfiguracji.

---

## Sejf Sprzętowy (`Hardware Vault`) i Profile `Sealed`

- **Sejf Sprzętowy (zawsze aktywny na Androidzie):**
  - Wymaga systemowej blokady ekranu (PIN / wzór / biometria), preferuje sprzętowe klucze P-256 (`StrongBox` / `TEE`) i weryfikuje ich rzeczywisty status przy starcie przez `KeyInfo.securityLevel` (z jawną odznaką sprzętową lub fallbacku programowego w Ustawieniach).
  - Tokeny sesyjne (Bearer) istnieją **wyłącznie w pamięci RAM** — nigdy nie są zapisywane na dysku telefonu. Wygaszenie ekranu (`ACTION_SCREEN_OFF`) zawsze natychmiast czyści token z RAM i uruchamia asynchroniczne unieważnienie na PC w trybie best-effort (`POST /mobile/v1/device-auth/lock`). Przejście aplikacji w tło również natychmiast blokuje sesję, z dwoma celowymi wyjątkami: aktywny systemowy selektor pliku/aparatu (okno ≤ 90 s) oraz jawnie uruchomiona rozmowa Live Voice w trybie FGS na profilu bez trybu Sealed.
  - `FLAG_SECURE` (blokada zrzutów i podglądu w Recents), blokada Autofill, Content Capture i Assist są na stałe włączone.
  - Dla profili **normalnych** otwarta rozmowa pozostaje w RAM przez blokadę ekranu (odblokowanie biometrią wraca w to samo miejsce) i jest czyszczona przy całkowitym zamknięciu aplikacji.
- **Profile `Sealed` (zamknięte — przełączane w Ustawieniach na telefonie):**
  - Zero zapisu na dysk: brak cache rozmów, brak outboxa na dysku, podgląd obrazów i odtwarzanie wideo odbywa się w 100% z pamięci RAM (`ByteArrayMediaDataSource`), a aparat zapisujący plik na dysk jest zablokowany.
  - Pamięć RAM profilu Sealed jest czyszczona natychmiast przy wygaszeniu/blokadzie telefonu lub zmianie rozmowy.
  - Pola tekstowe blokują kopiowanie/wycinanie do schowka systemowego (w tym `Ctrl+C`/`Ctrl+X`), ukrywają menu schowka i wyłączają personalizowane uczenie klawiatury (`IME_FLAG_NO_PERSONALIZED_LEARNING`).
  - Eksport pliku z konkretnego czatu Sealed wymaga jawnego, tymczasowego odblokowania eksportu w nagłówku tej jednej rozmowy i natychmiast wygasa po jej opuszczeniu lub blokadzie telefonu.
  - Powiadomienia na ekranie blokady dla profilu Sealed ujawniają **wyłącznie nazwę profilu** (nigdy tytułu rozmowy).

---

## Prywatność danych, głos (`VoiceStudio` / `ElevenLabs`) i szyfrowanie dysku

- **Szyfrowanie dysku PC:** baza metadanych `.private/bridge/metadata.sqlite3` chroniona jest uprawnieniami NTFS (wyłącznie bieżący SID użytkownika, `SYSTEM` i `Administratorzy`). Na komputerach współdzielonych lub przenośnych zalecamy włączenie **BitLocker**.
- **Głos lokalny (`VoiceStudio`, opcjonalny zewnętrzny adapter):** nie jest dołączony do publicznego repozytorium Hermes Mobile i pozostaje nieaktywny (`local_available: false`), dopóki nie wskażesz własnego lokalnego katalogu w `desktop/desktop-app.json` (`"voice_studio_dir": "C:\\sciezka\\do\\voice-studio"`) lub zmiennej `HERMES_VOICE_STUDIO_DIR`. Wymagana minimalna struktura katalogu: bezwzględna ścieżka bez symlinków/reparse points zawierająca zwykły plik `voice_bridge.py` z funkcją `request(payload: dict, timeout: int = 280) -> dict` obsługującą `{"op": "stt", "wav": "<base64 PCM16 WAV>"}` → `{"text": "..."}` oraz `{"op": "tts", "text": "..."}` → `{"wav": "<base64 PCM16 WAV>"}`. Gotowość można sprawdzić przez `GET /mobile/v1/voice/providers` (`"local_available": true`) oraz w aplikacji Android (**Ustawienia → Głos**). Całe przetwarzanie audio odbywa się wyłącznie lokalnie na PC.
- **Głos w chmurze (`ElevenLabs`, opcjonalny):** domyślnie wyłączony (`"allow_cloud_voice": false`). Po jawnym włączeniu na PC i zapisaniu własnego klucza API Bridge (DPAPI w `.private/bridge/elevenlabs.dpapi` lub `ELEVENLABS_API_KEY` — Bridge nigdy nie czyta `.env` Hermesa) nagrania STT i tekst wybranej odpowiedzi TTS są wysyłane po HTTPS do `api.elevenlabs.io` wyłącznie dla urządzenia, które jawnie wybrało tego dostawcę.

---

## Krok 5 — Instalacja i budowanie aplikacji Android (oraz aktualizacje OTA)

### Instalacja gotowego APK lub przez jednorazowy QR z PC
- **Z wydania GitHub Releases:** do ręcznego pobrania na telefon służy podpisany APK z wydania (kod QR w Kroku 3 kreatora pojawia się, gdy skonfigurowano `apk_release_url` w `desktop/desktop-app.json` lub `GITHUB_APK_RELEASE_URL`). **Ważne dla automatycznego OTA:** Bridge odczytuje z GitHub Releases zasób `manifest.json` i wymaga, aby w tym samym wydaniu znajdował się plik APK o **dokładnie takiej samej nazwie**, jaka widnieje w polu `apk_filename` tego manifestu (np. `Hermes-Mobile-1.0.0-vc100-<sha256[:12]>.apk` wygenerowany przez `tools\publish_ota_release.py` — nie zmieniaj nazwy pliku po wygenerowaniu manifestu).
- **Bezpośrednio z lokalnego PC po Tailscale:** wybierz jedną z dwóch procedur poniżej. Publikator przygotuje manifest i APK pod nazwą `Hermes-Mobile-<wersja>-vc<kod>-<sha256[:12]>.apk`. Polecenie `.\setup.ps1 apk-qr` wypisze jednorazowy link `apk_url` ważny 2 minuty oraz SHA-256 (albo zeskanuj QR w Kroku 3 kreatora).
- **Opcjonalne powiadomienia o nowszej wersji:** gdy w konfiguracji ustawiono repozytorium wydań (`github_updates_repo` / `DEFAULT_GITHUB_UPDATES_REPO`), pin certyfikatu wydawcy (`HERMES_OTA_SIGNER_SHA256` / `DEFAULT_RELEASE_SIGNER_SHA256`) oraz `check_github_updates: true`, aplikacja wyświetla nad listą rozmów nienachalny baner z przyciskiem **`X`** po prawej stronie. PC Bridge przed wydaniem pliku weryfikuje kryptograficznie podpis **APK Signature Scheme v2/v3** i binarny **`AndroidManifest.xml`** (`package_id` + `versionCode`), zapisując plik pod niezmienną nazwą pod blokadą `.ota-publish.lock`.
- **Ochrona przed duplikatem Bridge (`bridge.lock`):** Bridge zakłada nieblokującą blokadę systemową w `.private/bridge/bridge.lock` (Windows `msvcrt.locking` / POSIX `flock`), dzięki czemu ponowne uruchomienie skryptu lub autostartu nigdy nie koliduje z działającą instancją.

### Budowanie lokalne z kodu źródłowego
Dostępne są dwa warianty APK (oba `isDebuggable = false` i zminimalizowane przez R8):
- **Wariant podglądowy (`assembleDebug`):** pakiet `org.hermesmobile.app.preview`, wyjście `android\app\build\outputs\apk\debug\app-debug.apk` (nie wymaga `signing.properties`).
- **Wariant wydaniowy (`assembleRelease`):** pakiet `org.hermesmobile.app`, wyjście `android\app\build\outputs\apk\release\app-release.apk` (wymaga `android\signing.properties` na podstawie `android\signing.properties.example` albo zmiennych `HERMES_RELEASE_STORE_FILE`, `HERMES_RELEASE_STORE_PASSWORD`, `HERMES_RELEASE_KEY_ALIAS`, `HERMES_RELEASE_KEY_PASSWORD`).

Wybierz **jedną** procedurę. Wymagane są JDK 17 i Android SDK z Build Tools. Odcisk SHA-256 certyfikatu uzyskaj z `.\android\gradlew.bat -p .\android signingReport` dla wybranego wariantu (nie wpisuj sumy samego pliku APK).

### Lokalny wariant preview

Ten wariant instaluje się obok wydania produkcyjnego. Użyj odcisku własnego certyfikatu debug oraz osobnego katalogu `.private\ota-preview`:

```powershell
& .\android\gradlew.bat -p .\android assembleDebug
if ($LASTEXITCODE -ne 0) { throw 'Budowanie APK nie powiodło się.' }

$apk = '.\android\app\build\outputs\apk\debug\app-debug.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota-preview'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app.preview'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'SHA-256 zaufanego certyfikatu preview').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Niepoprawny odcisk.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'Nie opublikowano APK.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Sprawdź uruchomienie Bridge.' }
$endpoint = (Read-Host 'Adres HTTPS z portem z kroku 3').TrimEnd('/')
$stan = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $stan.ready) { throw 'Poczekaj na połączenie Bridge z Hermes Desktop i ponów kontrolę.' }
.\setup.ps1 apk-qr
```

### Lokalny wariant release

Przygotuj podpis wydania i użyj odcisku certyfikatu release:

```powershell
& .\android\gradlew.bat -p .\android assembleRelease
if ($LASTEXITCODE -ne 0) { throw 'Budowanie APK nie powiodło się.' }

$apk = '.\android\app\build\outputs\apk\release\app-release.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'SHA-256 zaufanego certyfikatu release').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Niepoprawny odcisk.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'Nie opublikowano APK.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Sprawdź uruchomienie Bridge.' }
$endpoint = (Read-Host 'Adres HTTPS z portem z kroku 3').TrimEnd('/')
$stan = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $stan.ready) { throw 'Poczekaj na połączenie Bridge z Hermes Desktop i ponów kontrolę.' }
.\setup.ps1 apk-qr
```

---

## Krok 6 — Parowanie telefonu z PC (`pair-ui` / `pair`) — bez kabla

Parowanie odbywa się **bezprzewodowo, przez Tailscale**. Zaproszenie `td1_` jest jednorazowe, ważne 2 minuty i zawiera adres PC, pin certyfikatu TLS oraz kod.

1. Na PC otwórz okno parowania (albo przejdź do Kroku 4 kreatora):
   ```powershell
   .\setup.ps1 pair-ui
   # lub wyłącznie w terminalu:
   .\setup.ps1 pair
   ```
2. Na telefonie (z włączonym Tailscale i ustawioną blokadą ekranu; aplikacja startuje domyślnie po angielsku UK, a selektor 5 flag języka jest dostępny od razu na pierwszym ekranie parowania) otwórz zaproszenie przez:
   - **Kod QR:** zeskanuj aparatem telefonu i dotknij linku `hermes-mobile://pair?...` — otworzy Hermes Mobile z wypełnionym formularzem.
   - **Link lub wpis ręczny:** wklej link albo wpisz **Endpoint**, **Pin TLS** i **Kod zaproszenia**.
3. Dotknij **„Pair • confirm on PC”** (PL: **„Paruj • potwierdź na komputerze”**) i potwierdź biometrią/PIN-em telefonu utworzenie klucza sprzętowego.
4. Na PC porównaj 64-znakowy odcisk klucza (`fingerprint`) i zatwierdź telefon:
   - **W kreatorze (`pair-ui`):** okno zatwierdzenia wyskoczy automatycznie; możesz od razu zaznaczyć dostęp do wszystkich profili (lub zmienić go później w **„Zarządzaj urządzeniami”**).
   - **W terminalu (PowerShell, z katalogu projektu):**
     ```powershell
     # 1. Odczytaj PAIRING_ID, DEVICE_ID i 64-znakowy FINGERPRINT z pending_device_keys:
     & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" status
     # 2. Wymagane (profil domyślny):
     & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" approve-pairing <PAIRING_ID> --fingerprint <FINGERPRINT>
     # 3. Opcjonalnie (wszystkie profile lokalne):
     & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" grant-local-profiles <DEVICE_ID> --app-config ".\desktop\desktop-app.json"
     ```

---

## Krok 7 — Powiadomienia w tle (Tailscale `wk1_*`, bez Firebase)

Powiadomienia (oczekująca zgoda z pojedynczą akcją **„Przejrzyj prośbę” / „Review request”**, `clarify`, koniec odpowiedzi) docierają **bezpośrednio z PC na telefon prywatnym kanałem Tailscale** (uwierzytelniony, przypięty TLS WebSocket `/mobile/v1/notifications/stream`) za pomocą oddzielnego tokenu **`wk1_*` (wake-only)**, który nie ma dostępu do żadnych rozmów, historii ani plików (każdy endpoint czatu zwraca `403 WAKE_TOKEN_SCOPE_DENIED`).

1. W aplikacji: **Ustawienia → Powiadomienia** → zezwól na powiadomienia systemowe i zostaw włączone „Powiadomienia w tle (Tailscale)”.
2. Dotknij **„Wyłącz oszczędzanie baterii dla Hermesa”**, aby system Android nie usypiał strumienia podczas pracy Hermesa na PC.
3. **Prywatność i cykl życia:** aplikacja celowo nie używa uprawnienia `RECEIVE_BOOT_COMPLETED` (nie startuje samoczynnie po restarcie telefonu). Strumień powiadomień uruchamia się po odblokowaniu aplikacji, działa w tle także przy zablokowanym ekranie telefonu (dla profili normalnych pokazuje profil + tytuł rozmowy, dla profili **Sealed** wyłącznie nazwę profilu) i **wyłącza się automatycznie**, gdy zamkniesz Hermes Desktop na PC.

---

## Narzędzie naprawy (`repair`) — diagnostyka i bezpieczna auto-naprawa

Gdy coś nie działa, kliknij **„🔧 Narzędzie naprawy”** w kreatorze lub uruchom w terminalu:

```powershell
.\setup.ps1 repair            # tylko diagnostyka (nic nie zmienia)
.\setup.ps1 repair --apply    # dodatkowo wykonuje bezpieczne, automatyczne poprawki
```

Sprawdzane jest 9 obszarów: pliki projektu, środowisko `bridge\.venv` (Python 3.13), uprawnienia NTFS `.private\`, **Tailscale**, **certyfikat TLS**, `desktop-app.json`, baza Bridge (w tym zajętość bufora załączników względem 100 plików / 100 MiB), dostępność stockowego Hermes Desktop oraz odpowiedź Bridge na żywo. Raport z przycisku „Kopiuj raport” automatycznie redaguje hosty, IP, piny i tokeny.

Kod wyjścia `2` oznacza nieukończoną weryfikację bazy (np. baza zajęta — powtórz po zwolnieniu), kod `1` inne błędy (np. uszkodzenie bazy), a kod `0` brak błędów (raport może zawierać ostrzeżenia).

### Odzyskiwanie bazy Bridge

Polecenie `cli backup` tworzy nową kopię bieżącej bazy. W przypadku błędu integralności skorzystaj z wcześniejszej, sprawdzonej kopii tej samej instalacji:

1. Zatrzymaj proces Bridge i upewnij się, że nie działa w tle. Samo zamknięcie Hermesa Desktop pozostawia proces oczekujący na jego powrót.
2. Zachowaj uszkodzoną bazę `metadata.sqlite3` razem z plikami `-wal`, `-shm` i `-journal` w osobnym chronionym katalogu. Nie mieszaj starych dzienników z przywróconą bazą.
3. Zweryfikuj na oddzielnej kopii zapasowej wynik `PRAGMA integrity_check` w SQLite i kontynuuj wyłącznie po wyniku `ok`.
4. Przy wyłączonym Bridge odtwórz zweryfikowaną kopię jako `.private\bridge\metadata.sqlite3` i uruchom `.\setup.ps1 repair` bez `--apply`. Sprawdź kontrolę bazy i listę sparowanych urządzeń przed ponownym uruchomieniem Bridge.

### Bufor załączników (retencja i ręczne czyszczenie)
Zakończone wysłane załączniki są automatycznie sprzątane po **14 dniach** (oraz najstarsze przy zbliżeniu się do limitu 100 plików / 100 MiB). Ręczne czyszczenie:

```powershell
& ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" prune-submitted-artifacts --older-than-hours 24
```

---

## Cofnięcie zmian (Autostart, kopie konfiguracji i Rollback legacy)

W trybie Stock Hermes żadne pliki Hermesa nie są modyfikowane:
- usunięcie autostartu Windows: `.\tools\Start-HermesBridge.ps1 -RemoveAutostart`
- kopie poprzednich plików `desktop-app.json` (przy `--force`): `.private\setup-backups\desktop-app-*.json` (domyślnie zachowuje głos, aktualizacje i własny port; pełny reset daje `--reset-options`).

Starsze instalacje z wycofanego trybu `desktop_link` można cofnąć poleceniami:

```powershell
.\setup.ps1 status
.\setup.ps1 rollback --backup "<SCIEZKA_DO_BACKUPU>" --apply
```
