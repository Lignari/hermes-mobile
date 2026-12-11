# Hermes Mobile — Guide d’installation et de configuration

**Langues :** [English (UK)](../../INSTALL.md) · [Polski](../pl/INSTALL.md) · [Deutsch](../de/INSTALL.md) · [Español](../es/INSTALL.md) · **Français**

Ce guide vous accompagne pas à pas pour installer et configurer **Hermes Mobile** (PC Bridge + application Android + notifications en arrière-plan directement via Tailscale — **zéro Firebase, zéro patch de Hermes Core, zéro modification d’`app.asar` et zéro cloud de discussions** ; seul votre propre compte **Tailscale** est nécessaire pour le tunnel VPN privé entre votre PC et votre téléphone). Tous les secrets, certificats et réglages locaux restent exclusivement dans des chemins exclus par `.gitignore` (`.private/`, `desktop/desktop-app.json`, `android/signing.properties`).

> **Compatibilité totale avec Hermes 1.0 officiel sous Windows (`backend_mode: "stock"`) :** Chaque utilisateur exécute son propre Bridge local sur son PC. Le Bridge se connecte exclusivement à votre Hermes Desktop / Gateway local non modifié via le tube nommé du même utilisateur (`\\.\pipe\hermes-gateway-<hash>` avec vérification SID et `SECURITY_IDENTIFICATION`) et des tickets éphémères `session-ticket`. Par défaut il fonctionne en **mode autonome `--follow-hermes`** : il n’ouvre le port Tailscale HTTPS que lorsque Hermes Desktop est actif, puis ferme le flux de notifications (`4408`) et libère le port à sa fermeture.

---

## Parcours recommandé (Assistant graphique en 1 clic `HermesMobileSetup.exe`)

L’assistant graphique en 5 étapes configure tout sans ligne de commande (avec **sélecteur 5 langues en direct : EN / PL / DE / ES / FR** en haut à droite ; anglais UK par défaut, un clic sur `FR` passe tout en français) :
- **Assistant `.exe` précompilé (artefact séparé) :** téléchargez et extrayez l’archive source de **la même release**, puis lancez **`HermesMobileSetup.exe`** (ou compilez-le localement avec `python tools\build_setup_exe.py` sous Python 3.13). S’il ne détecte pas automatiquement le dossier extrait, indiquez-le via **Modifier…**. *(Remarque : les binaires PyInstaller non signés par un certificat EV peuvent déclencher Windows Defender SmartScreen ; vous pouvez vérifier le SHA-256 de la release ou exécuter `.\setup.ps1 wizard` directement depuis les sources.)*
- **Depuis les sources (sans `.venv`) :** lancez `.\setup.ps1 wizard` (ou `python tools\hermes_mobile_wizard.py`) avec **Python 3.13** (`tkinter`). L’assistant crée `bridge\.venv` automatiquement à l’Étape 2.
- **Aperçu des 5 étapes :**
  1. **Diagnostic système (`doctor`)** — détecte Python 3.13, Tailscale (hôte et IP), dossier Hermes Desktop et état de configuration.
  2. **Installation et configuration PC (1 clic)** — crée `bridge\.venv` avec vérification SHA-256, verrouille les ACL NTFS de `.private\`, récupère le certificat Tailscale HTTPS, écrit `desktop\desktop-app.json` en mode Stock, enregistre le démarrage automatique optionnel et **lance le Bridge en arrière-plan** (`--follow-hermes`).
  3. **Installer l’app Android (QR APK)** — affiche un QR GitHub Releases (si `apk_release_url` / `GITHUB_APK_RELEASE_URL` est défini) ou un QR à usage unique via Tailscale (valable 2 min, `max_uses=1`, lié au `SHA-256` exact). *(L’installation d’APK hors Play Store nécessite d’autoriser les sources inconnues ; sur Samsung, il peut être nécessaire de désactiver temporairement le Bloqueur automatique / Auto Blocker.)*
  4. **Jumeler votre téléphone** — génère un QR/lien `hermes-mobile://pair?...` valable 2 minutes et ouvre automatiquement la boîte d’approbation sur PC avec l’empreinte SHA-256. Par défaut seul le profil par défaut est accordé ; l’accès à tous les profils s’active lors de l’approbation ou à tout moment dans **Gérer les appareils**.
  5. **Résumé + Outil de réparation** — le bouton **🔧 Outil de réparation** exécute 9 contrôles et applique des corrections automatiques sûres.

---

## Prérequis

| Composant | Exigence |
|---|---|
| OS PC | Windows 11 / 10 (64 bits) avec **Hermes Desktop (Agent 1.0)** |
| Python | Python **3.13** (`>=3.13,<3.14`, `uv` recommandé) |
| Réseau privé | **Tailscale** installé et connecté sur PC et Android (**MagicDNS** et **HTTPS Certificates** activés dans la console Tailscale) |
| Android | Android **12+** (`minSdk 31`) **avec verrouillage d’écran actif (PIN / schéma / biométrie)** — requis par Hardware Vault ; optionnellement **JDK 17** + Android SDK pour compiler l’APK localement |

---

## Étape 1 — Diagnostic de l’environnement (`doctor`)

```powershell
.\setup.ps1 doctor
```

100 % **lecture seule** : vérifie Python, `bridge\.venv`, Hermes Desktop Stock, Tailscale, ACL `.private\`, `desktop\desktop-app.json`, pin TLS et liste `next_actions`.

## Étape 2 — Environnement Python isolé pour Bridge

```powershell
Set-Location .\bridge
uv sync --frozen --no-dev --python 3.13
Set-Location ..
```

*(Alternative sans `uv` : `python -m venv bridge\.venv`, `.\bridge\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: --no-deps -r bridge\requirements-runtime.lock`, `(Resolve-Path .\bridge\src).Path | Set-Content -Encoding utf8 bridge\.venv\Lib\site-packages\hermes_mobile_bridge.pth` — ou `.\setup.ps1 repair --apply`.)*

## Étape 3 — Configuration du PC (`init`)

```powershell
.\setup.ps1 init --interactive
.\setup.ps1 init --interactive --generate-tls --apply
```

> `init` n’écrase jamais `desktop\desktop-app.json` sans `--force` et ne ferme jamais `Hermes.exe`.

## Étape 4 — Démarrer le Bridge (mode autonome `--follow-hermes`)

1. Lancez **Hermes Desktop** officiel.
2. Démarrez le Bridge en arrière-plan (ou enregistrez le démarrage automatique utilisateur sans droits administrateur) :
   ```powershell
   .\tools\Start-HermesBridge.ps1 -Background
   .\tools\Start-HermesBridge.ps1 -RegisterAutostart
   ```
   Ajoutez `-KeepAlive` uniquement si vous souhaitez garder le port ouvert même lorsque Hermes est fermé.
3. Exécutez `.\setup.ps1 doctor` et suivez la commande `--bridge-url` affichée.

---

## Hardware Vault et Profils Sealed

- **Hardware Vault (toujours actif sur Android) :** Exige un verrouillage d’écran OS, privilégie les clés matérielles (`StrongBox`/`TEE`, vérifiées via `KeyInfo.securityLevel`), conserve les jetons Bearer exclusivement en RAM (effacement immédiat sur `ACTION_SCREEN_OFF` + révocation serveur), impose `FLAG_SECURE` permanent et bloque Autofill/ContentCapture/Assist. Les profils normaux restent en RAM pendant le verrouillage et sont effacés à la fermeture complète de l’app.
- **Profils Sealed (par profil dans les Paramètres Android) :** Zéro écriture sur disque (aucun cache, aucune file d’attente disque, images et vidéos lues depuis la RAM via `ByteArrayMediaDataSource`, appareil photo vers disque bloqué), effacement immédiat de la RAM au verrouillage ou changement de discussion, presse-papiers bloqué + `IME_FLAG_NO_PERSONALIZED_LEARNING`, déverrouillage temporaire d’export par discussion et notifications affichant uniquement le nom du profil.

---

## Confidentialité, voix (`VoiceStudio` / `ElevenLabs`) et chiffrement disque

- **Chiffrement PC :** `.private/bridge/metadata.sqlite3` est protégé par ACL NTFS ; sur machine portable ou partagée, activez **BitLocker**.
- **Voix locale (`VoiceStudio`, adaptateur externe optionnel) :** Non inclus dans le dépôt ; activé via `"voice_studio_dir"` dans `desktop/desktop-app.json` ou `HERMES_VOICE_STUDIO_DIR` (dossier absolu sans lien symbolique contenant `voice_bridge.py` et `request(payload: dict, timeout: int = 280) -> dict` pour `stt`/`tts`).
- **Voix cloud (`ElevenLabs`, optionnelle) :** Désactivée par défaut (`"allow_cloud_voice": false`) ; clé API chiffrée par DPAPI uniquement sur PC, zéro bascule silencieuse.

---

## Étape 5 — Installer, compiler localement l’APK et OTA

- **GitHub Releases :** Téléchargez l’APK signé (pour les mises à jour OTA automatiques, le nom du fichier APK dans la release doit correspondre exactement au champ `apk_filename` de `manifest.json`).
- **Compilation locale (`assembleDebug` preview `org.hermesmobile.app.preview` ou `assembleRelease` `org.hermesmobile.app`) :**

### Build preview local

```powershell
& .\android\gradlew.bat -p .\android assembleDebug
if ($LASTEXITCODE -ne 0) { throw 'Échec de compilation APK.' }

$apk = '.\android\app\build\outputs\apk\debug\app-debug.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota-preview'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app.preview'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'SHA-256 du certificat preview').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Empreinte invalide.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'Publication APK échouée.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Vérifiez le démarrage du Bridge.' }
$endpoint = (Read-Host 'Adresse HTTPS avec port de l’Étape 3').TrimEnd('/')
$state = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $state.ready) { throw 'Attendez la connexion du Bridge à Hermes Desktop puis réessayez.' }
.\setup.ps1 apk-qr
```

### Build release local

```powershell
& .\android\gradlew.bat -p .\android assembleRelease
if ($LASTEXITCODE -ne 0) { throw 'Échec de compilation APK.' }

$apk = '.\android\app\build\outputs\apk\release\app-release.apk'
$env:HERMES_OTA_DIR = Join-Path (Get-Location).Path '.private\ota'
$env:HERMES_OTA_PACKAGE_ID = 'org.hermesmobile.app'
$env:HERMES_OTA_SIGNER_SHA256 = (Read-Host 'SHA-256 du certificat release').Replace(':', '').Trim()
if ($env:HERMES_OTA_SIGNER_SHA256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'Empreinte invalide.' }

& .\bridge\.venv\Scripts\python.exe .\tools\publish_ota_release.py $apk --expected-package $env:HERMES_OTA_PACKAGE_ID --expected-signer $env:HERMES_OTA_SIGNER_SHA256
if ($LASTEXITCODE -ne 0) { throw 'Publication APK échouée.' }

.\tools\Start-HermesBridge.ps1 -Background
if ($LASTEXITCODE -ne 0) { throw 'Vérifiez le démarrage du Bridge.' }
$endpoint = (Read-Host 'Adresse HTTPS avec port de l’Étape 3').TrimEnd('/')
$state = .\setup.ps1 doctor --bridge-url "$endpoint/mobile/v1/health" --json | ConvertFrom-Json
if (-not $state.ready) { throw 'Attendez la connexion du Bridge à Hermes Desktop puis réessayez.' }
.\setup.ps1 apk-qr
```

---

## Étape 6 — Jumeler votre téléphone sans câble (`pair-ui` / `pair`)

1. Lancez `.\setup.ps1 pair-ui` (ou `.\setup.ps1 pair`).
2. Sur votre téléphone (l’application démarre en anglais UK avec le sélecteur 5 drapeaux directement sur le premier écran de jumelage), scannez le QR ou collez le lien, puis touchez **« Pair • confirm on PC »** (FR : **« Jumeler • confirmer sur PC »**).
3. Comparez l’empreinte SHA-256 de 64 caractères sur PC et approuvez l’appareil (automatiquement dans l’assistant ou via CLI) :
   ```powershell
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" status
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" approve-pairing <PAIRING_ID> --fingerprint <FINGERPRINT>
   & ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" grant-local-profiles <DEVICE_ID> --app-config ".\desktop\desktop-app.json"
   ```

---

## Étape 7 — Notifications en arrière-plan (Tailscale `wk1_*`, zéro Firebase)

Les notifications (demande d’approbation avec action unique **« Examiner la demande » / « Review request »**, `clarify`, réponses terminées) arrivent directement par Tailscale (`/mobile/v1/notifications/stream`) via un jeton dédié **`wk1_*`** (`403 WAKE_TOKEN_SCOPE_DENIED` sur toutes les routes de discussion).

1. Sur Android : **Paramètres → Notifications** → autorisez les notifications système et laissez activées les « Notifications en arrière-plan (Tailscale) ».
2. Désactivez l’optimisation de batterie pour Hermes afin qu’Android ne suspende pas le flux.
3. `RECEIVE_BOOT_COMPLETED` est volontairement absent ; le flux démarre après déverrouillage, n’affiche que le nom du profil pour les profils **Sealed** et s’arrête automatiquement lorsque vous fermez Hermes Desktop sur votre PC.

---

## Outil de réparation (`repair`) et récupération de base de données

```powershell
.\setup.ps1 repair            # diagnostic seul
.\setup.ps1 repair --apply    # applique des corrections automatiques sûres
```

Le code de sortie `2` signale une vérification de base incomplète (ex. base occupée), `1` des erreurs, `0` aucune erreur.

### Récupérer la base de données Bridge
1. Arrêtez complètement le processus Bridge (fermer uniquement Hermes Desktop laisse le Bridge en attente).
2. Conservez `metadata.sqlite3` avec ses fichiers `-wal`, `-shm` et `-journal` dans un dossier protégé ; ne mélangez jamais d’anciens fichiers WAL avec une sauvegarde restaurée.
3. Vérifiez `PRAGMA integrity_check` (`ok`) sur une copie de votre sauvegarde.
4. Restaurez la copie vérifiée vers `.private\bridge\metadata.sqlite3` et lancez `.\setup.ps1 repair` sans `--apply` avant de redémarrer le Bridge.

### Nettoyer le tampon de pièces jointes et retirer le démarrage auto
```powershell
& ".\bridge\.venv\Scripts\python.exe" -m hermes_mobile_bridge.cli --data-dir ".\.private\bridge" prune-submitted-artifacts --older-than-hours 24
.\tools\Start-HermesBridge.ps1 -RemoveAutostart
```
