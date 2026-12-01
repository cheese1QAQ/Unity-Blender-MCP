# Code Signing Policy / 代码签名策略

Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

---

## 1. Overview / 概述

Official Windows release binaries for **Unity-Blender-MCP** (`cheese1QAQ/Unity-Blender-MCP`) are built exclusively on GitHub-hosted CI runners from this public repository and signed via the **SignPath Foundation** open-source code signing program.

- **License**: MIT License (OSI-approved, no proprietary components bundled)
- **Signing Service**: [SignPath.io](https://signpath.io/)
- **Certificate Issuer**: [SignPath Foundation](https://signpath.org/)
- **Build Environment**: GitHub Actions (`windows-latest` hosted runner, [.github/workflows/release.yml](../.github/workflows/release.yml))

## 2. Team Roles / 维护角色

| Role | GitHub Account | Responsibility |
|---|---|---|
| **Author / Committer** | `@cheese1QAQ` | Source code development and maintenance |
| **Reviewer** | `@cheese1QAQ` | Code review and release verification |
| **Approver** | `@cheese1QAQ` | Approves release-signing requests in SignPath |

## 3. Signed Artifacts / 签名产物范围

Only official release artifacts built by `.github/workflows/release.yml` on tagged releases (`v*`) are submitted for signing:

- `Unity-Blender-MCP-windows-x64.zip` (containing `Unity-Blender-MCP.exe`)

Unofficial, local developer, or third-party builds are never signed with the SignPath Foundation certificate.

## 4. Privacy Policy / 隐私政策

- **Application Privacy**: `Unity-Blender-MCP` runs 100% locally on the user's workstation (and optionally connects to a user-owned Relay server or user-configured Cloudflare Tunnel). This software does **not** collect, store, or transmit any telemetry, analytics, personal data, or user files to the project authors or any third-party service.
- **Signing Service Privacy**: During CI/CD release signing, build artifacts and workflow metadata are processed by SignPath solely for origin verification and cryptographic signing in accordance with the [SignPath Privacy Policy](https://signpath.io/privacy).

## 5. Verification / 签名与校验方式

Users can verify downloaded Windows releases by:
1. Right-clicking `Unity-Blender-MCP.exe` → **Properties → Digital Signatures** and confirming **SignPath Foundation** as the signer.
2. Verifying the archive SHA-256 hash against the `SHA256SUMS.txt` published alongside every GitHub Release.
