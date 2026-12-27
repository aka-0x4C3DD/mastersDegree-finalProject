# Sanitized AI Agent & Automation Templates

This directory provides host-agnostic, zero-secret starter templates for AI coding assistants working on **ClinicalGPT** (`main-alt`).

## Repository-Bundled vs. Host-Local Boundaries

- **Committed in repository (safe to share):**
  - `AGENTS.md` — repository guidelines, security invariants, and verification gate.
  - `.agents/rules/graphify.md` — Graphify AST knowledge graph query workflow.
  - `.agents/templates/` — sanitized MCP server and skill templates (`mcp-servers.example.json`, `skills-manifest.json`).
  - `.gitar/` and `.github/copilot-instructions.md` — PR review invariants.
- **Host-local / gitignored (NEVER commit or bundle):**
  - `~/.gemini/` — personal global rules, private session transcripts, API credentials, and plugin caches.
  - `graphify-out/` — locally generated AST knowledge graph cache (`graph.json`, `graph.html`).
  - `.qlty/{logs,out,results,plugin_cachedir}` — local cache symlinks managed by `qlty`.
  - `.codacy/generated/` — downloaded Codacy analyzer runtime artifacts.

## Safe Bootstrap Instructions

1. Copy `.agents/templates/mcp-servers.example.json` into your local AI client configuration outside the repository (or into a gitignored path).
2. Populate required environment variables in your shell or secret manager (`GITHUB_PERSONAL_ACCESS_TOKEN`, `SONARQUBE_TOKEN`, `SONARQUBE_ORG`, `AIKIDO_API_KEY`, `WORKSPACE_ROOT`).
3. Verify your local environment with `uv run --no-sync --env-file .env.example clinicalgpt doctor --no-check-endpoints`.

## Secret-Hygiene Rules

- Never store API keys, OAuth tokens, passwords, or session cookies in tracked files; use `${ENV_VAR}` placeholders only.
- Never embed machine-specific absolute home paths (such as `/home/<username>` or `/Users/<username>`).
- Never commit private chat logs, agent transcripts, or host-specific cache directories.
