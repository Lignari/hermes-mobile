# Hermes Mobile

**Idiomas:** [English (UK)](../../../README.md) · [Polski](../pl/README.md) · [Deutsch](../de/README.md) · **Español** · [Français](../fr/README.md)

Aplicación complementaria nativa de Android, centrada en la privacidad y 100 % autoalojada, junto con un PC Bridge privado para **Hermes Agent 1.0 (*The Olympus Release*)** en Windows.

> **Aviso de proyecto independiente:** Hermes Mobile es un proyecto open-source independiente de la comunidad y **no está afiliado, respaldado ni patrocinado por Nous Research** de ninguna manera.

## Descarga e instalación (Windows — 1 archivo)

1. **[Descargar `Hermes-Mobile-Windows-v1.1.0.zip`](https://github.com/Lignari/hermes-mobile/releases/latest/download/Hermes-Mobile-Windows-v1.1.0.zip)** *(paquete completo: `HermesMobileSetup.exe` + PC Bridge local — no necesitas descargar el código fuente por separado; todos los archivos y sumas de verificación también están en [GitHub Releases](https://github.com/Lignari/hermes-mobile/releases/latest))*.
2. **Descomprime** en cualquier carpeta (p. ej. `C:\HermesMobile`) y haz doble clic en **`HermesMobileSetup.exe`** *(si ya existe una versión anterior de Bridge instalada o en ejecución, el asistente la detecta automáticamente y actualiza en 1 clic — migrando el certificado TLS, los dispositivos vinculados y la configuración sin volver a vincular; CLI: `.\setup.ps1 upgrade --apply`)*.
3. Sigue el asistente de 5 pasos (selector de idioma **EN / PL / DE / ES / FR** arriba) — el Paso 3 muestra un código QR para instalar el APK de Android directamente en tu teléfono.

- **Cero nube de Nous / cero servidor central:** Sin cuenta en Nous Portal, sin relé en la nube y sin base de datos remota de chats. Tu Hermes Desktop / Gateway local sigue siendo la única autoridad para conversaciones, historial, archivos y aprobaciones.
- **Transporte privado Tailscale HTTPS:** Solo TLS 1.3 + fijación estricta de certificado SPKI (`sha256/...`), sin exposición pública ni apertura de puertos. *(Tailscale coordina el túnel WireGuard sin acceso al tráfico cifrado con TLS 1.3; el tráfico de API LLM depende únicamente del proveedor que configures en Hermes en tu PC.)*
- **Hardware Vault (`Sejf Sprzętowy`) en Android:** Bloqueo biométrico/PIN permanente al entrar y con `ACTION_SCREEN_OFF`, claves de dispositivo ECDSA P-256 en AndroidKeyStore (preferencia por StrongBox/TEE con verificación en vivo `KeyInfo` en Ajustes; solo vinculación `td1_`), tokens Bearer efímeros exclusivamente en RAM (cero tokens de sesión en disco), `FLAG_SECURE` obligatorio y bloqueo de Autofill/ContentCapture/Assist. Los perfiles normales permanecen en RAM al bloquear la pantalla y se limpian al cerrar la app por completo.
- **Perfiles Sealed (`Sealed`):** Modo cero disco por perfil — mensajes, imágenes y vídeos (`ByteArrayMediaDataSource`) residen solo en RAM y se borran al instante al bloquear el teléfono o cambiar de chat; sin caché ni bandeja de salida en disco, cámara a disco bloqueada, portapapeles bloqueado + `NoCopyTextToolbar` + `IME_FLAG_NO_PERSONALIZED_LEARNING`, desbloqueo temporal de exportación por chat y notificaciones en pantalla de bloqueo mostrando solo el nombre del perfil.
- **Ciclo autónomo `--follow-hermes`:** PC Bridge abre su puerto Tailscale HTTPS únicamente mientras Hermes Desktop oficial está en ejecución, verifica el SID del mismo usuario en la tubería nombrada de Windows (o `0600` + `SO_PEERCRED` en POSIX), cierra los flujos de notificación con WS `4408` y libera el puerto al cerrarse Hermes (usa `-KeepAlive` solo si deseas mantener el puerto abierto siempre).
- **Notificaciones en segundo plano directas (cero Firebase):** Señales de aviso sin contenido viajan por el mismo canal privado Tailscale con un token dedicado `wk1_*` solo para aviso (`403 WAKE_TOKEN_SCOPE_DENIED` en todos los endpoints de chat y control). Sin Firebase, sin cuenta de Google y sin `RECEIVE_BOOT_COMPLETED`.
- **Instalación de APK por QR y actualizaciones opcionales:** El Paso 3 del asistente ofrece un QR de GitHub Releases (cuando `apk_release_url` / `GITHUB_APK_RELEASE_URL` está configurado) o un QR de un solo uso vinculado a `expected_sha256` por Tailscale (`.\setup.ps1 apk-qr`). Android muestra un aviso de actualización descartable (`X`) respaldado por verificación criptográfica APK Signature Scheme v2/v3 + AXML.
- **Voz local y adjuntos limpios:** Adaptador local externo opcional **VoiceStudio PC** (`voice_studio_dir`, no incluido en el repositorio) y Live Voice Chat (VAD local estable con selector en UI, FGS continuo y burbuja flotante opcional en pantalla desbloqueada no-Sealed), ElevenLabs opcional solo en PC (cero fallback silencioso), normalizador TTS en polaco, descarga bajo demanda (bytes originales, «Abrir» vía `FileProvider`, panel de archivos por chat, ventana de 30 días) y hasta **5 adjuntos** por mensaje con protección contra bombas de descompresión.
- **Edición Remote Workstation & Tablet (`v1.1.0`):** Notificaciones en segundo plano resilientes + resumen `InboxStyle` de chats activos (solo no-Sealed), sincronización en vivo por `WSS /mobile/v1/live`, lista cronológica desplegable de operaciones, **Split View** de 2 columnas en tablet (`≥ 840 dp`), **`Ctrl+Enter`** + editor ampliable, filtro **Activos / Decisiones**, selección de proyecto en nuevos chats y tarjeta de **Salud del PC y certificado TLS** en Ajustes.

## Inicio rápido (Windows PC)

### Opción A — Asistente gráfico en 1 clic (Recomendado)
- **Asistente precompilado (`HermesMobileSetup.exe`, artefacto independiente del release):** descarga y descomprime el archivo fuente **del mismo release** y abre **`HermesMobileSetup.exe`** (o compílalo localmente con Python 3.13 ejecutando `python tools\build_setup_exe.py`). El `.exe` incluye la interfaz (con selector de **5 idiomas en vivo: EN / PL / DE / ES / FR**, por defecto inglés UK), la lógica de configuración y soporte QR `segno`, y usa tu carpeta descomprimida del proyecto (si no la detecta, selecciónala con **Cambiar…**).
- **Desde el código fuente:** ejecuta `.\setup.ps1 wizard` (o `python tools\hermes_mobile_wizard.py`) con tu **Python 3.13** del sistema (`tkinter`). El asistente crea `bridge\.venv` en el Paso 2.

El asistente de 5 pasos verifica requisitos, crea `bridge\.venv`, bloquea las ACL NTFS de `.private/`, configura Tailscale HTTPS en modo **Stock Hermes** sin parches (`backend_mode: "stock"`), registra el inicio automático opcional, inicia Bridge en modo `--follow-hermes`, facilita la instalación del APK por QR y vincula tu teléfono con diálogo automático de huella SHA-256.

### Opción B — PowerShell CLI
1. Comprobar entorno:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 doctor
   ```
2. Crear el entorno aislado de Python 3.13 para Bridge:
   ```powershell
   Set-Location .\bridge
   uv sync --frozen --no-dev --python 3.13
   Set-Location ..
   ```
3. Configurar PC en modo Stock con ACL `.private/` y certificado Tailscale:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 init --interactive --generate-tls --apply
   ```
4. Iniciar Bridge en segundo plano (`--follow-hermes`; añade `-RegisterAutostart` o `-KeepAlive` si lo necesitas):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Start-HermesBridge.ps1 -Background
   ```
5. Instalar APK en Android (desde GitHub Releases o mediante QR de un solo uso por Tailscale):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 apk-qr
   ```
6. Generar invitación de 2 minutos y aprobar tu teléfono:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair-ui
   # o solo terminal:
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair
   ```

Consulta la guía completa paso a paso en **[docs/i18n/es/INSTALL.md](INSTALL.md)** (documentación técnica de Bridge: [bridge/README.md](../../../bridge/README.md), seguridad: [SECURITY.md](../../../SECURITY.md)).

## Seguridad

Informa de vulnerabilidades de forma privada mediante GitHub Security Advisories siguiendo **[SECURITY.md](../../../SECURITY.md)**. Antes de publicar cualquier fork, ejecuta el escáner de fugas:

```powershell
.\bridge\.venv\Scripts\python.exe tools\pre_opensource_audit.py --strict
```
