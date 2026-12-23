---
title: "Security, Clinical Safety & CI Verification"
description: "Verify SSRF egress pinning, OIDC/CSRF/crypto invariants, strict CSP, OCR warnings, models.toml pins, SHA-pinned workflows, and main-alt branch targeting."
type: check
when: "PRs modifying src/clinicalgpt/**, scripts/**, models.toml, Dockerfile, docker-compose.yml, pyproject.toml, uv.lock, .github/workflows/**, .github/dependabot.yml, .github/actionlint.yaml, .aikido, .codacy.yml, codecov.yml, or .qlty/qlty.toml"
actions: "Verify every ClinicalGPT invariant checklist item and flag missing regression tests, CSP/CSRF/egress weakenings, workflow pinning gaps, or non-main-alt targeting."
---

# Security, Clinical Safety & CI Verification

When any listed path is changed:
- Confirm all changes, workflows, and `.github/dependabot.yml` target `main-alt` strictly, never modify legacy Flask `main` or protected files (`mastersDegree-finalYearProject.pptx.url`, `LICENSE`, `LICENSE-APACHE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`), and never reopen PR `#5`.
- Verify `SafeEgressClient` preserves HTTPS port `443` allowlisting, DNS IP pinning, `follow_redirects=False`, `trust_env=False`, and CIDR denylisting (private, loopback, link-local, CGNAT `100.64.0.0/10`, benchmark `198.18.0.0/15`, ULA, mapped IPv4).
- Verify OIDC Auth Code + PKCE (`S256`) + `nonce` + JWKS verification, `__Host-` `HttpOnly; Secure; SameSite=Strict` session cookies, the intentional OWASP Double-Submit CSRF cookie + `X-CSRF-Token` validation, and AES-256-GCM SQLite stores (`O_NOFOLLOW | 0o600`, `PRAGMA busy_timeout=5000`, HKDF-SHA256 + AAD).
- Confirm strict self-hosted CSP (zero inline scripts/styles or external CDNs), SHA-384 verified `src/clinicalgpt/static/vendor/vendor-manifest.json`, zero browser storage (`localStorage`/`sessionStorage`/`IndexedDB`), TIFF upload rejection, and unsuppressed `pillow 13.0.0` `CVE-2026-137940` / `GHSA-rr9w-vmjp-9cg9` reporting.
- Confirm every `models.toml` entry keeps a 40-char commit SHA, `safetensors = true`, and `trust_remote_code = false`, and VLM OCR (`ibm-granite/granite-docling-v2-500m` and variants) keeps numeric/dosage/decimal verification warnings.
- Confirm `Dockerfile` remains digest-pinned on `cgr.dev/chainguard/python` (`65532:65532`, read-only rootfs, `--no-build`) with strict Trivy settings (no `.trivyignore`).
- Confirm 100% docstring coverage (`src/clinicalgpt/` and `scripts/`), `100.00%` pytest statement & branch coverage, and `mypy --strict src scripts tests`.
- Confirm all `.github/workflows/**` actions use 40-char commit SHAs, Node 24+ runtimes, `persist-credentials: false`, and least-privilege `permissions`; reject duplicate `codeql.yml`, `sonar-project.properties`, `sonarqube-scan-action`, or `.coderabbit.yaml`.
