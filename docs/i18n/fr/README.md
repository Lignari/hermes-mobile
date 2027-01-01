# Hermes Mobile

**Langues :** [English (UK)](../../../README.md) · [Polski](../pl/README.md) · [Deutsch](../de/README.md) · [Español](../es/README.md) · **Français**

Application compagnon Android native, axée sur la confidentialité et 100 % auto-hébergée, avec passerelle PC privée pour **Hermes Agent 1.0 (*The Olympus Release*)** sous Windows.

> **Projet indépendant :** Hermes Mobile est un projet open-source indépendant créé par la communauté et **n’est en aucun cas affilié à, soutenu par ou sponsorisé par Nous Research**.

## Téléchargement et installation (Windows — 1 fichier)

1. **[Télécharger `Hermes-Mobile-Windows-v1.1.0.zip`](https://github.com/Lignari/hermes-mobile/releases/latest/download/Hermes-Mobile-Windows-v1.1.0.zip)** *(pack tout-en-un : `HermesMobileSetup.exe` + PC Bridge local — aucun téléchargement séparé du code source requis ; tous les fichiers et sommes de contrôle sont aussi sur [GitHub Releases](https://github.com/Lignari/hermes-mobile/releases/latest))*.
2. **Décompressez** dans le dossier de votre choix (ex. `C:\HermesMobile`) et double-cliquez sur **`HermesMobileSetup.exe`** *(si un ancien Bridge est déjà installé ou actif, l’assistant le détecte automatiquement et le met à jour en 1 clic — en migrant le certificat TLS, les appareils jumelés et les réglages sans re-jumelage ; CLI : `.\setup.ps1 upgrade --apply`)*.
3. Suivez l’assistant en 5 étapes (sélecteur de langue **EN / PL / DE / ES / FR** en haut) — l’Étape 3 affiche un code QR pour installer l’APK Android directement sur votre téléphone.

- **Zéro cloud Nous / zéro serveur central :** Aucun compte Nous Portal, aucun relais cloud et aucune base de données distante. Votre Hermes Desktop / Gateway local reste l’unique source de vérité pour vos discussions, historiques, fichiers et approbations.
- **Transport privé Tailscale HTTPS :** TLS 1.3 uniquement + épinglage strict SPKI (`sha256/...`), aucune exposition publique ni redirection de port. *(Tailscale coordonne le tunnel WireGuard sans accès aux données chiffrées en TLS 1.3 ; le trafic API LLM dépend uniquement du fournisseur configuré dans Hermes sur votre PC.)*
- **Hardware Vault (`Sejf Sprzętowy`) sur Android :** Verrouillage biométrique/PIN permanent à l’ouverture et sur `ACTION_SCREEN_OFF`, clés ECDSA P-256 dans AndroidKeyStore (priorité StrongBox/TEE avec badge `KeyInfo` en direct dans les Paramètres ; jumelage `td1_` uniquement), jetons Bearer éphémères exclusivement en RAM (aucun jeton de session sur disque), `FLAG_SECURE` obligatoire et blocage Autofill/ContentCapture/Assist. Les profils normaux restent en RAM pendant le verrouillage et sont effacés à la fermeture complète de l’application.
- **Profils Sealed (`Sealed`) :** Mode zéro disque par profil — messages, images et vidéos (`ByteArrayMediaDataSource`) restent strictement en RAM et sont effacés immédiatement au verrouillage ou au changement de discussion ; aucun cache ni file d’attente disque, appareil photo vers disque bloqué, presse-papiers bloqué + `NoCopyTextToolbar` + `IME_FLAG_NO_PERSONALIZED_LEARNING`, déverrouillage temporaire d’export par discussion et notifications d’écran verrouillé affichant uniquement le nom du profil.
- **Cycle de vie autonome `--follow-hermes` :** Le PC Bridge n’ouvre son port Tailscale HTTPS que lorsque Hermes Desktop officiel tourne, vérifie le SID Windows du même utilisateur sur le tube nommé (ou `0600` + `SO_PEERCRED` sous POSIX), ferme les flux de notification avec WS `4408` et libère le port à la fermeture de Hermes (utilisez `-KeepAlive` uniquement si vous souhaitez un port ouvert en permanence).
- **Notifications directes en arrière-plan (zéro Firebase) :** Signaux de réveil sans contenu acheminés sur le même canal privé Tailscale via un jeton dédié `wk1_*` (`403 WAKE_TOKEN_SCOPE_DENIED` sur toutes les routes de discussion/contrôle). Zéro Firebase, zéro compte Google et absence de `RECEIVE_BOOT_COMPLETED`.
- **Installation APK par QR et mises à jour optionnelles :** L’Étape 3 de l’assistant fournit un QR GitHub Releases (si `apk_release_url` / `GITHUB_APK_RELEASE_URL` est configuré) ou un QR à usage unique lié à `expected_sha256` via Tailscale (`.\setup.ps1 apk-qr`). Android affiche une bannière de mise à jour non intrusive (`X`) protégée par vérification cryptographique APK Signature Scheme v2/v3 + AXML.
- **Voix locale et pièces jointes propres :** Adaptateur vocal local externe optionnel **VoiceStudio PC** (`voice_studio_dir`, non inclus dans le dépôt) & Live Voice Chat (VAD local stable avec bouton dédié, FGS continu et bulle flottante optionnelle sur écran déverrouillé non-Sealed), ElevenLabs optionnel côté PC uniquement (zéro bascule silencieuse), normaliseur TTS polonais, téléchargement à la demande (octets d’origine, « Ouvrir » via `FileProvider`, panneau des fichiers par discussion, fenêtre de 30 jours) et jusqu’à **5 pièces jointes** par message protégées contre les bombes de décompression.
- **Édition Remote Workstation & Tablet (`v1.1.0`) :** Notifications d’arrière-plan résilientes + résumé `InboxStyle` des discussions actives (hors Sealed), synchronisation en direct via `WSS /mobile/v1/live`, liste chronologique dépliable des opérations, **Split View** 2 colonnes sur tablette (`≥ 840 dp`), **`Ctrl+Enter`** + éditeur plein écran, filtre **Actives / Décisions**, choix de projet à la création et carte **Santé PC et certificat TLS** dans les Paramètres.

## Démarrage rapide (Windows PC)

### Option A — Assistant graphique en 1 clic (Recommandé)
- **Assistant précompilé (`HermesMobileSetup.exe`, artefact séparé de la release) :** téléchargez et extrayez l’archive source de **la même release**, puis lancez **`HermesMobileSetup.exe`** (ou compilez-le localement sous Python 3.13 via `python tools\build_setup_exe.py`). L’exécutable embarque l’interface (avec **sélecteur 5 langues en direct : EN / PL / DE / ES / FR**, anglais UK par défaut), la logique d’installation et `segno` pour les QR codes, et utilise votre dossier projet extrait (si besoin, sélectionnez-le via **Modifier…**).
- **Depuis les sources :** exécutez `.\setup.ps1 wizard` (ou `python tools\hermes_mobile_wizard.py`) avec votre **Python 3.13** système (`tkinter`). L’assistant crée `bridge\.venv` à l’Étape 2.

L’assistant en 5 étapes vérifie les prérequis, crée `bridge\.venv`, verrouille les ACL NTFS de `.private/`, configure Tailscale HTTPS en mode **Stock Hermes** sans patch (`backend_mode: "stock"`), enregistre le démarrage automatique optionnel, lance le Bridge en mode `--follow-hermes`, facilite l’installation APK par QR et jumele votre téléphone via la boîte de confirmation d’empreinte SHA-256.

### Option B — PowerShell CLI
1. Vérifier l’environnement :
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 doctor
   ```
2. Créer l’environnement Python 3.13 isolé du Bridge :
   ```powershell
   Set-Location .\bridge
   uv sync --frozen --no-dev --python 3.13
   Set-Location ..
   ```
3. Configurer le PC en mode Stock avec ACL `.private/` et certificat Tailscale :
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 init --interactive --generate-tls --apply
   ```
4. Démarrer le Bridge en arrière-plan (`--follow-hermes` ; ajoutez `-RegisterAutostart` ou `-KeepAlive` au besoin) :
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Start-HermesBridge.ps1 -Background
   ```
5. Installer l’APK sur Android (depuis GitHub Releases ou via QR à usage unique Tailscale) :
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 apk-qr
   ```
6. Générer une invitation de 2 minutes et approuver votre téléphone :
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair-ui
   # ou en terminal uniquement :
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 pair
   ```

Retrouvez le guide complet étape par étape dans **[docs/i18n/fr/INSTALL.md](INSTALL.md)** (documentation technique Bridge : [bridge/README.md](../../../bridge/README.md), sécurité : [SECURITY.md](../../../SECURITY.md)).

## Sécurité

Signalez toute vulnérabilité en privé via GitHub Security Advisories selon **[SECURITY.md](../../../SECURITY.md)**. Avant de publier un fork, exécutez le scanner de fuites :

```powershell
.\bridge\.venv\Scripts\python.exe tools\pre_opensource_audit.py --strict
```
