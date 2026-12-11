# Hermes Mobile — Guía de instalación y configuración

**Idiomas:** [English (UK)](../../INSTALL.md) · [Polski](../pl/INSTALL.md) · [Deutsch](../de/INSTALL.md) · **Español** · [Français](../fr/INSTALL.md)

Esta guía explica paso a paso cómo instalar y configurar **Hermes Mobile** (PC Bridge + app Android + notificaciones en segundo plano directamente por Tailscale — **cero Firebase, cero parches a Hermes Core, cero cambios en `app.asar` y cero nube de chats**; solo necesitas tu propia cuenta de **Tailscale** para el túnel VPN privado entre tu PC y tu teléfono). Todos los secretos, certificados y ajustes locales se guardan únicamente en rutas excluidas por `.gitignore` (`.private/`, `desktop/desktop-app.json`, `android/signing.properties`).

> **Compatibilidad total con Hermes 1.0 oficial en Windows (`backend_mode: "stock"`):** Cada usuario ejecuta su propio Bridge local en su PC. Bridge se conecta exclusivamente a tu Hermes Desktop / Gateway local sin modificar mediante la tubería nombrada del mismo usuario (`\\.\pipe\hermes-gateway-<hash>` con verificación de SID y `SECURITY_IDENTIFICATION`) y tickets efímeros `session-ticket`. Por defecto funciona en **modo autónomo `--follow-hermes`**: abre el puerto HTTPS en Tailscale solo mientras Hermes Desktop está abierto y cierra el flujo de notificaciones (`4408`) y el puerto al cerrarse Hermes.

---

## Ruta recomendada (Asistente gráfico en 1 clic `HermesMobileSetup.exe`)

El asistente gráfico de 5 pasos configura todo sin usar comandos (incluye selector de **5 idiomas en vivo: EN / PL / DE / ES / FR** arriba a la derecha; inicia en inglés UK y con un clic en `ES` cambia a español):
- **Asistente `.exe` precompilado (artefacto independiente):** descarga y descomprime el código fuente **del mismo release** y ejecuta **`HermesMobileSetup.exe`** (o compílalo localmente con `python tools\build_setup_exe.py` en Python 3.13). Si no detecta automáticamente la carpeta descomprimida, selecciónala con **Cambiar…**. *(Nota: los ejecutables PyInstaller sin firma comercial EV pueden mostrar un aviso de Windows Defender SmartScreen; puedes verificar el SHA-256 del release o ejecutar `.\setup.ps1 wizard` directamente desde el código fuente.)*
- **Desde el código fuente (sin `.venv`):** ejecuta `.\setup.ps1 wizard` (o `python tools\hermes_mobile_wizard.py`) con **Python 3.13** (`tkinter`). El asistente crea `bridge\.venv` en el Paso 2.
- **Resumen de los 5 pasos:**
  1. **Diagnóstico del equipo (`doctor`)** — detecta Python 3.13, Tailscale (host e IP), carpeta de Hermes Desktop y estado de configuración.
  2. **Instalación y configuración en PC (1 clic)** — crea `bridge\.venv` con verificación SHA-256, bloquea ACL NTFS de `.private\`, obtiene el certificado Tailscale HTTPS, guarda `desktop\desktop-app.json` en modo Stock, registra el inicio automático opcional e **inicia Bridge en segundo plano** (`--follow-hermes`).
  3. **Instalar la app Android (QR APK)** — muestra un código QR a GitHub Releases (cuando `apk_release_url` / `GITHUB_APK_RELEASE_URL` está configurado) o un QR de un solo uso por Tailscale (válido 2 min, `max_uses=1`, vinculado al `SHA-256` exacto). *(Los APK instalados fuera de Play Store requieren permitir fuentes desconocidas; en teléfonos Samsung puede ser necesario desactivar temporalmente el Bloqueador automático / Auto Blocker.)*
  4. **Vincular tu teléfono** — genera un QR/enlace `hermes-mobile://pair?...` de 2 minutos y abre automáticamente el diálogo de aprobación en el PC con la huella SHA-256. Por defecto solo se concede el perfil predeterminado; puedes habilitar todos los perfiles al aprobar o en cualquier momento en **Gestionar dispositivos**.
  5. **Resumen + Herramienta de reparación** — el botón **🔧 Reparación** ofrece 9 comprobaciones y correcciones automáticas seguras.

---

## Requisitos previos

| Componente | Requisito |
|---|---|
| Sistema PC | Windows 11 / 10 (64 bits) con **Hermes Desktop (Agent 1.0)** |
| Python | Python **3.13** (`>=3.13,<3.14`, se recomienda `uv`) |
| Red privada | **Tailscale** instalado y conectado en PC y Android (con **MagicDNS** y **HTTPS Certificates** activados en la consola de Tailscale) |
| Android | Android **12+** (`minSdk 31`) **con bloqueo de pantalla activo (PIN / patrón / biometría)** — obligatorio para Hardware Vault; opcionalmente **JDK 17** + Android SDK para compilar APK localmente |

---

## Paso 1 — Diagnóstico del entorno (`doctor`)

```powershell
.\setup.ps1 doctor
```

100 % **solo lectura**: verifica Python, `bridge\.venv`, Hermes Desktop Stock, Tailscale, ACL de `.private\`, `desktop\desktop-app.json`, pin TLS y muestra `next_actions`.

## Paso 2 — Entorno Python aislado para Bridge

```powershell
Set-Location .\bridge
uv sync --frozen --no-dev --python 3.13
Set-Location ..
```

*(Alternativa sin `uv`: `python -m venv bridge\.venv`, `.\bridge\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: --no-deps -r bridge\requirements-runtime.lock`, `(Resolve-Path .\bridge\src).Path | Set-Content -Encoding utf8 bridge\.venv\Lib\site-packages\hermes_mobile_bridge.pth` — o ejecuta `.\setup.ps1 repair --apply`.)*

## Paso 3 — Configuración del PC (`init`)

```powershell
.\setup.ps1 init --interactive
.\setup.ps1 init --interactive --generate-tls --apply
```

> `init` nunca sobrescribe `desktop\desktop-app.json` sin `--force` y nunca cierra `Hermes.exe`.

## Paso 4 — Iniciar Bridge (modo autónomo `--follow-hermes`)

1. Abre **Hermes Desktop** oficial.
2. Inicia Bridge en segundo plano (o registra el inicio automático de usuario sin permisos de administrador):
   ```powershell
   .\tools\Start-HermesBridge.ps1 -Background
   .\tools\Start-HermesBridge.ps1 -RegisterAutostart
   ```
   Añade `-KeepAlive` solo si deseas mantener el puerto abierto incluso con Hermes cerrado.
3. Ejecuta `.\setup.ps1 doctor` y verifica la conexión con el comando `--bridge-url` indicado.

---

## Hardware Vault y Perfiles Sealed

- **Hardware Vault (siempre activo en Android):** Exige bloqueo de pantalla del sistema, prioriza claves hardware (`StrongBox`/`TEE`, verificado mediante `KeyInfo.securityLevel`), mantiene los tokens Bearer exclusivamente en RAM (borrado inmediato en `ACTION_SCREEN_OFF` + revocación en PC), impone `FLAG_SECURE` permanente y bloquea Autofill/ContentCapture/Assist. Los perfiles normales permanecen en RAM al bloquear y se borran al cerrar completamente la app.
- **Perfiles Sealed (por perfil en Ajustes de Android):** Cero escritura en disco (sin caché, sin bandeja offline en disco, imágenes y vídeos desde RAM con `ByteArrayMediaDataSource`, cámara a disco bloqueada), borrado inmediato de RAM al bloquear o cambiar de chat, bloqueo de portapapeles + `IME_FLAG_NO_PERSONALIZED_LEARNING`, desbloqueo temporal de exportación por chat y notificaciones que muestran únicamente el nombre del perfil.

---

## Privacidad, voz (`VoiceStudio` / `ElevenLabs`) y cifrado de disco

- **Cifrado en PC:** `.private/bridge/metadata.sqlite3` está protegido mediante ACL NTFS; en equipos portátiles o compartidos se recomienda **BitLocker**.
- **Voz local (`VoiceStudio`, adaptador externo opcional):** No incluido en el repositorio; se activa mediante `"voice_studio_dir"` en `desktop/desktop-app.json` o `HERMES_VOICE_STUDIO_DIR` (carpeta absoluta sin symlinks con `voice_bridge.py` y `request(payload: dict, timeout: int = 280) -> dict` para `stt`/`tts`).
- **Voz en la nube (`ElevenLabs`, opcional):** Desactivado por defecto (`"allow_cloud_voice": false`); clave API cifrada con DPAPI solo en el PC, cero fallback silencioso.

---

## Paso 5 — Instalar, compilar localmente el APK y OTA

- **GitHub Releases:** Descarga el APK firmado (para OTA automático, el nombre de archivo del APK en el release debe coincidir exactamente con `apk_filename` en `manifest.json`).
- **Compilación local (`assembleDebug` preview `org.hermesmobile.app.preview` o `assembleRelease` `org.hermesmobile.app`):**

### Compilación local preview

```powershell
& .\android\gradlew.bat -p .\android assembleDebug
if ($LASTEXITCODE -ne 0) { throw 'Error al compilar APK.' }

$apk = '.\android\app\build\outputs\apk\debug\app-debug.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota-preview'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app.preview'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'SHA-256 del certificado preview').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Huella no válida.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'No se pudo publicar el APK.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Revisa el arranque de Bridge.' }
$endpoint = (Read-Host 'URL HTTPS con puerto del Paso 3').TrimEnd('/')
$state = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $state.ready) { throw 'Espera a que Bridge conecte con Hermes Desktop y reintenta.' }
.\setup.ps1 apk-qr
```

### Compilación local release

```powershell
& .\android\gradlew.bat -p .\android assembleRelease
if ($LASTEXITCODE -ne 0) { throw 'Error al compilar APK.' }

$apk = '.\android\app\build\outputs\apk\release\app-release.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'SHA-256 del certificado release').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Huella no válida.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'No se pudo publicar el APK.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Revisa el arranque de Bridge.' }
$endpoint = (Read-Host 'URL HTTPS con puerto del Paso 3').TrimEnd('/')
$state = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $state.ready) { throw 'Espera a que Bridge conecte con Hermes Desktop y reintenta.' }
.\setup.ps1 apk-qr
```

---

## Paso 6 — Vincular el teléfono sin cables (`pair-ui` / `pair`)

1. Ejecuta `.\setup.ps1 pair-ui` (o `.\setup.ps1 pair`).
2. En el teléfono (la app inicia en inglés UK con el selector de 5 banderas directamente en la primera pantalla de vinculación), escanea el QR o pega el enlace y toca **«Pair • confirm on PC»** (ES: **«Vincular • confirmar en PC»**).
3. Compara la huella SHA-256 de 64 caracteres en el PC y aprueba el dispositivo (automáticamente en el asistente o desde terminal):
   ```powershell
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" status
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" approve-pairing <PAIRING_ID> --fingerprint <FINGERPRINT>
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" grant-local-profiles <DEVICE_ID> --app-config ".\desktop\desktop-app.json"
   ```

---

## Paso 7 — Notificaciones en segundo plano (Tailscale `wk1_*`, cero Firebase)

Las notificaciones (solicitud de aprobación con acción única **«Revisar solicitud» / «Review request»**, `clarify` y respuestas completadas) llegan directamente por Tailscale (`/mobile/v1/notifications/stream`) con un token dedicado **`wk1_*`** solo de aviso (`403 WAKE_TOKEN_SCOPE_DENIED` en todos los endpoints de chat).

1. En Android: **Ajustes → Notificaciones** → concede permiso de notificaciones y deja activas las «Notificaciones en segundo plano (Tailscale)».
2. Desactiva la optimización de batería para Hermes para evitar que Android congele la conexión.
3. `RECEIVE_BOOT_COMPLETED` se omite deliberadamente; el servicio arranca tras desbloquear la app, en perfiles **Sealed** muestra solo el nombre del perfil y se detiene automáticamente al cerrar Hermes Desktop en tu PC.

---

## Herramienta de reparación (`repair`) y recuperación de base de datos

```powershell
.\setup.ps1 repair            # solo diagnóstico
.\setup.ps1 repair --apply    # aplica correcciones automáticas seguras
```

Código de salida `2` indica verificación de base de datos incompleta (p. ej. ocupada), `1` errores, `0` sin errores.

### Recuperar la base de datos de Bridge
1. Detén por completo el proceso Bridge (cerrar solo Hermes Desktop deja Bridge en espera).
2. Conserva `metadata.sqlite3` junto con `-wal`, `-shm` y `-journal` en una carpeta protegida; nunca mezcles archivos WAL antiguos con una copia restaurada.
3. Comprueba `PRAGMA integrity_check` (`ok`) sobre una copia de tu respaldo.
4. Restaura la copia verificada en `.private\bridge\metadata.sqlite3` y ejecuta `.\setup.ps1 repair` sin `--apply` antes de volver a iniciar Bridge.

### Limpiar búfer de adjuntos y quitar inicio automático
```powershell
& ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" prune-submitted-artifacts --older-than-hours 24
.\tools\Start-HermesBridge.ps1 -RemoveAutostart
```
