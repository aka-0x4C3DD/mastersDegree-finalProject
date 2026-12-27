# Sanitized AI Agent, MCP & Review Tooling Setup (`main-alt`)

ClinicalGPT separates **repository-bundled, secret-free agent templates and review rules** from **host-local credentials, caches, and private session state**.

## 1. Repository-Bundled vs Host-Local State

| Scope | Path | Tracked in Git? | Contains Secrets or History? | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| **Repo instructions** | [`AGENTS.md`](../AGENTS.md) | Yes | No | Core repository map, non-negotiable invariants, and verification gate for AI coding assistants. |
| **Copilot review guide** | [`.github/copilot-instructions.md`](../.github/copilot-instructions.md) | Yes | No | Summary of ClinicalGPT invariants for GitHub Copilot code review. |
| **`.gitar/` PR review rules** | [`.gitar/review/clinicalgpt-invariants.md`](../.gitar/review/clinicalgpt-invariants.md), [`.gitar/rules/security-and-ci-verification.md`](../.gitar/rules/security-and-ci-verification.md) | Yes | No | Automated PR review checks enforcing `main-alt` scope, SSRF/crypto/CSP invariants, `models.toml` pins, and SHA-pinned workflows. |
| **Graphify rule** | [`.agents/rules/graphify.md`](../.agents/rules/graphify.md) | Yes | No | Instructs agents to query local AST graph `graphify-out/graph.json` when present without overriding `~/.config/git/hooks`. |
| **Sanitized agent templates** | [`.agents/templates/README.md`](../.agents/templates/README.md), [`.agents/templates/mcp-servers.example.json`](../.agents/templates/mcp-servers.example.json), [`.agents/templates/skills-manifest.json`](../.agents/templates/skills-manifest.json) | Yes | No | Portable, host-agnostic MCP server configuration template (`${ENV_VAR}` placeholders only) and recommended skill manifest. |
| **Host-local AI & scanner caches** | `~/.gemini/`, `graphify-out/`, `.qlty/{logs,out,results,plugin_cachedir}`, `.codacy/generated/` | **No** (gitignored / out-of-repo) | May contain tokens, local paths, or session logs | Never committed, bundled into wheels/sdists/containers, or referenced by hardcoded paths in repo files. |

---

## 2. Bootstrapping MCP Servers from Sanitized Templates

1. Review [`.agents/templates/README.md`](../.agents/templates/README.md) and [`.agents/templates/mcp-servers.example.json`](../.agents/templates/mcp-servers.example.json).
2. Copy the example entries into your host-local AI client configuration outside the repository (never commit active client configs into git).
3. Supply required credentials and workspace path exclusively via runtime environment variables (`WORKSPACE_ROOT`, `SONARQUBE_TOKEN`, `SONARQUBE_ORG`, `AIKIDO_API_KEY`, `GITHUB_PERSONAL_ACCESS_TOKEN`).
4. Recommended optional MCP servers listed in `mcp-servers.example.json`:
   - `graphify-local`: queries the local AST-only knowledge graph (`graphify-out/graph.json`) for architecture, callers, and impact analysis (`graphify update .` refreshes it; never run `graphify hook install`).
   - `sonarqube`: local/cloud static quality checks aligned with [`.sonarcloud.properties`](../.sonarcloud.properties) (SonarQube Cloud Automatic Analysis; never add `sonar-project.properties` or `sonarqube-scan-action`).
   - `aikido`: security scanning on generated or modified first-party code aligned with [`.aikido`](../.aikido).
   - `github`: read/PR inspection scoped to `main-alt` with least-privilege tokens.

---

## 3. Recommended Skills & Quality Gates

[`.agents/templates/skills-manifest.json`](../.agents/templates/skills-manifest.json) documents portable capabilities aligned with this repository (without shipping private plugin binaries or session transcripts):

- `python-fastapi-development`: `ruff format`, `ruff check`, `mypy --strict src scripts tests`, 100% AST docstring coverage (`src/clinicalgpt` + `scripts`), and `100.00%` pytest statement/branch coverage.
- `differential-review` & `code-reviewer`: verifying `SafeEgressClient`, OIDC PKCE + `__Host-` + CSRF, AES-256-GCM SQLite stores, strict CSP, `models.toml` 40-char SHAs, complexity `<= 10`, and unsuppressed `pillow 13.0.0` `CVE-2026-137940` reporting.
- `sast-scanning`: Bandit, Semgrep, Gitleaks, Aikido, and SonarQube static checks.
- `dependency-and-runtime-hygiene`: `actionlint`, `zizmor --offline .github/workflows/`, `shellcheck scripts/*.sh`, `scripts/check-upstream-drift.sh --offline`, `scripts/verify-vendor.py`, `qlty check`, and `codacy-analysis`.

---

## 4. Secret-Hygiene & Git Hook Boundaries

- **Zero secrets in repo or templates**: Never commit `.env`, API keys, OAuth client secrets, `CLINICALGPT_MASTER_KEY`, private keys, `~/.gemini/` transcripts, or machine-specific `/home/<user>` paths.
- **Respect global Git hooks**: Keep `~/.config/git/hooks` authoritative; never run `qlty githooks install`, `graphify hook install`, `--no-verify`, or commit-bypassing flags.
- **Protected files & branches**: Always target **`main-alt` strictly** and never touch legacy `main`, PR `#5`, `mastersDegree-finalYearProject.pptx.url`, `LICENSE`, `LICENSE-APACHE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, or `.sonar-config.json`.
