# Code Signing Policy & Privacy Policy

## Code Signing Policy

Free code signing is provided by [SignPath.io](https://signpath.io), certificate by [SignPath Foundation](https://signpath.org).

### Purpose
All official Windows release binaries of **Custom Stream Deck** are built transparently and reproducibly via GitHub Actions directly from this public repository and signed via SignPath Foundation to guarantee binary integrity and user trust on Windows.

### Team Roles
- **Authors / Committers:** Repository maintainers contributing to the public `main` branch.
- **Reviewers & Approvers:** Project owner(s) reviewing release tags (`v*`) before approving signing requests in SignPath.

### Build Transparency
- No local developer builds are submitted for signing.
- Every signed binary originates strictly from an automated, publicly auditable `.github/workflows/release.yml` workflow run on GitHub-hosted `windows-latest` runners.

---

## Privacy Policy

- **Custom Stream Deck** runs locally on the user's Windows PC and communicates directly with the user's own mobile/tablet browser over local Wi-Fi or an optional user-initiated Cloudflare Quick Tunnel.
- **Zero telemetry or tracking:** This program does **not** collect, store, or transmit analytics, personal information, keystrokes, or usage data to the developers or any third party.
- All button definitions and settings are stored strictly locally in `buttons.json` on the user's device.
