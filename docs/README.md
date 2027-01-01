# Hermes Mobile — Documentation

Private, 100% self-hosted native Android companion app for your local **Hermes Agent 1.0 (Desktop / Gateway)** on Windows over a private Tailscale HTTPS tunnel (TLS 1.3-only + SPKI certificate pinning). Your PC remains the sole owner of sessions, history, files, and local voice processing — zero chat cloud, zero Firebase, and zero modifications to Hermes files.

The app runs permanently in **Hardware Vault (`Sejf Sprzętowy`)** mode (biometric/PIN gate, RAM-only session tokens, mandatory `FLAG_SECURE`), supports zero-disk **Sealed Profiles** (RAM-only media, clipboard & keyboard learning guards, redacted notifications), and uses an **autonomous `--follow-hermes` Bridge lifecycle** that closes the Tailscale port whenever Hermes Desktop exits.

## Guides

| Document | Scope |
|---|---|
| [../README.md](../README.md) | Project overview, Hardware Vault, Sealed Profiles, architecture, and Quick Start ([PL](i18n/pl/README.md) · [DE](i18n/de/README.md) · [ES](i18n/es/README.md) · [FR](i18n/fr/README.md)). |
| [INSTALL.md](INSTALL.md) | Complete step-by-step setup guide (`HermesMobileSetup.exe` with 5-language selector, `setup.ps1`, autonomous `Start-HermesBridge.ps1`, QR APK, Tailscale TLS, direct `wk1_*` notifications without Firebase, pairing, and Repair tool) ([PL](i18n/pl/INSTALL.md) · [DE](i18n/de/INSTALL.md) · [ES](i18n/es/INSTALL.md) · [FR](i18n/fr/INSTALL.md)). |
| [../bridge/README.md](../bridge/README.md) | PC Bridge technical documentation (`backend_mode: "stock"`, SQLite schema v6, `--follow-hermes`, OTA v2/v3 + AXML verification, and CLI commands). |
| [../SECURITY.md](../SECURITY.md) | Vulnerability disclosure policy and security architecture / trust boundaries. |
| [../LICENSE](../LICENSE) | Project licence (Apache License 2.0). |

## Architecture & Product Specifications (SSOT, Polish)

| Document | Scope |
|---|---|
| [PRD.md](PRD.md) | Canonical product requirements contract (`FR-001`–`FR-065`, `NFR-001`–`NFR-018`) and Pre-Open-Source Gate. |
| [PLAN_AGENTOWY.md](PLAN_AGENTOWY.md) | Sprint roadmap (`Sprint A–I`), including the planned **Sprint I (`v1.1.0`)** Remote Workstation & Tablet Edition work block. |
| [TECH_STACK.md](TECH_STACK.md) | Technical architecture, `/mobile/v1` HTTP/WSS contract, security boundaries, and Stock Hermes integration. |
| [UI_DESIGN_SYSTEM.md](UI_DESIGN_SYSTEM.md) | Canonical UI/UX visual, typography, tablet Split View, operations, and localization specification. |
| [ODBIOR.md](ODBIOR.md) | Acceptance test matrix (`T-001`–`T-137`), Polish TTS corpus, and pre-travel L3/L4 readiness checklist. |
| [operations/stan-integracji.md](operations/stan-integracji.md) | Verified release log (`v1.0.0` / `v1.0.1`) and current integration status. |
