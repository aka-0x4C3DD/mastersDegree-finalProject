## Target Branch Confirmation

- [ ] This PR targets **`main-alt`** strictly (never legacy Flask `main`, never reopening PR `#5`).
- [ ] No protected files were modified (`mastersDegree-finalYearProject.pptx.url`, `LICENSE`, `LICENSE-APACHE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`).

## Summary

<!-- Describe the problem, change, and clinical/security impact concisely. -->

## Security & Clinical Invariants

- [ ] `models.toml` pins remain 40-char commit SHAs with `safetensors = true` and `trust_remote_code = false`.
- [ ] `SafeEgressClient`, OIDC PKCE + `__Host-` session + OWASP Double-Submit CSRF, AES-256-GCM SQLite stores (`0600`, `busy_timeout=5000`), strict self-hosted CSP, and PHI-free logging remain intact.
- [ ] VLM OCR numeric/dosage/decimal warnings and emergency red-flag/citation checks remain intact.
- [ ] `pillow 13.0.0` (`CVE-2026-137940` / `GHSA-rr9w-vmjp-9cg9`) remains unsuppressed until an upstream patched release ships.
- [ ] Any `.github/workflows/**` changes use 40-char commit SHAs, Node 24+ runtimes, `persist-credentials: false`, and least-privilege `permissions` (no duplicate `codeql.yml`, `sonar-project.properties`, `sonarqube-scan-action`, or `.coderabbit.yaml`).

## Verification Checklist

- [ ] `uv run --no-sync ruff format --check src tests scripts && uv run --no-sync ruff check src tests scripts`
- [ ] `uv run --no-sync mypy --strict src scripts tests`
- [ ] `uv run --no-sync pytest -m "not live" --cov=clinicalgpt --cov-branch --cov-report=term-missing --cov-fail-under=100` (`100.00%` statement & branch coverage)
- [ ] `uv run --no-sync bandit -r src scripts`
- [ ] `qlty check` (when `.qlty/qlty.toml` applies)
- [ ] `actionlint` and `zizmor` (when touching `.github/workflows/**`)
- [ ] `uv run --no-sync python scripts/check-browser.py`
- [ ] `uv run --no-sync python scripts/verify-vendor.py`
- [ ] `bash scripts/check-upstream-drift.sh --offline`
