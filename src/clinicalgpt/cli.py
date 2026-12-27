# SPDX-License-Identifier: Apache-2.0
"""Typer CLI: clinicalgpt {serve, doctor, clean, smoke}."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
from pathlib import Path
from typing import Annotated

import httpx
import typer

from clinicalgpt.config.defaults import load_models_manifest
from clinicalgpt.config.settings import ExecutionMode, Settings, is_loopback_host
from clinicalgpt.providers.registry import build_provider_registry
from clinicalgpt.schemas.chat import ChatMessage

app = typer.Typer(
    name="clinicalgpt",
    help="ClinicalGPT privacy-first clinical education and research assistant CLI.",
    no_args_is_help=True,
)


def _format_token_state(value: object) -> str:
    """Return a redacted presence indicator for a secret or string token value."""
    if value is None:
        return "unset"
    getter = getattr(value, "get_secret_value", None)
    raw = getter() if callable(getter) else str(value)
    return "set (redacted)" if isinstance(raw, str) and raw.strip() else "unset"


def _build_serve_settings(host: str, port: int, debug: bool) -> Settings:
    """Build Settings for `serve`, aligning loopback Origin/Host defaults to the chosen port."""
    overrides: dict[str, object] = {"host": host, "port": port, "debug": debug}
    if is_loopback_host(host):
        if "CLINICALGPT_ALLOWED_HOSTS" not in os.environ:
            normalized_host = host.strip().lower().strip("[]")
            hosts = ["127.0.0.1", "localhost", "::1"]
            if normalized_host and normalized_host not in hosts:
                hosts.append(normalized_host)
            overrides["allowed_hosts"] = hosts
        if "CLINICALGPT_ALLOWED_ORIGINS" not in os.environ:
            normalized_host = host.strip().lower().strip("[]")
            origins = [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
            if normalized_host == "::1":
                origins.append(f"http://[::1]:{port}")
            elif normalized_host not in {"127.0.0.1", "localhost"}:
                origins.append(f"http://{normalized_host}:{port}")  # NOSONAR
            overrides["allowed_origins"] = origins
    return Settings(**overrides)  # type: ignore[arg-type]


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind address (loopback default).")] = "127.0.0.1",
    port: Annotated[int, typer.Option(min=1, max=65535, help="TCP port.")] = 8000,
    debug: Annotated[bool, typer.Option(help="Enable debug OpenAPI (loopback only).")] = False,
) -> None:
    """Start the FastAPI server with fail-closed loopback/OIDC validation."""
    if debug and not is_loopback_host(host):
        typer.echo(
            f"Refusing --debug on non-loopback host {host!r}.",
            err=True,
        )
        raise typer.Exit(code=2)

    try:
        settings = _build_serve_settings(host=host, port=port, debug=debug)
    except ValueError as exc:
        typer.echo(f"Configuration rejected: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    import uvicorn

    from clinicalgpt.main import create_app

    fastapi_app = create_app(settings)
    uvicorn.run(fastapi_app, host=host, port=port, log_config=None)


async def _probe_openai_endpoint(url: str, *, timeout_s: float = 3.0) -> str:
    """Probe an OpenAI-compatible /models endpoint and summarize reachability."""
    models_url = f"{url.rstrip('/')}/models"
    try:
        async with httpx.AsyncClient(timeout=timeout_s, trust_env=False) as client:
            resp = await client.get(models_url)
        return f"reachable (HTTP {resp.status_code})"
    except httpx.HTTPError as exc:
        return f"unreachable ({type(exc).__name__})"


def _load_doctor_settings() -> Settings:
    """Load Settings and print a concise non-secret summary, exiting on failure."""
    try:
        settings = Settings()
    except Exception as exc:
        typer.echo(f"settings:       INVALID ({exc})", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"execution_mode: {settings.execution_mode.value}")
    typer.echo(f"model_profile:  {settings.model_profile}")
    typer.echo(f"auth_mode:      {settings.auth_mode.value}")
    typer.echo(f"hf_token:       {_format_token_state(settings.hf_token)}")
    typer.echo(f"persistence:    {'enabled' if settings.chat_persistence.enabled else 'disabled'}")
    return settings


def _check_doctor_manifest(manifest_path: Path, profile_name: str) -> bool:
    """Validate the pinned model manifest and active profile, echoing status."""
    try:
        loaded = load_models_manifest(manifest_path)
        profile = loaded.get_profile(profile_name)
    except Exception as exc:
        typer.echo(f"models.toml:    INVALID ({exc})", err=True)
        return False
    typer.echo(
        f"models.toml:    OK ({len(profile.models)} pinned entries, "
        f"phi_safe_local={profile.phi_safe_local})"
    )
    return True


def _echo_optional_extras() -> None:
    """Report installation status for optional local-torch and office extras."""
    torch_ok = importlib.util.find_spec("torch") is not None
    docling_ok = importlib.util.find_spec("docling") is not None
    typer.echo(f"extra local-torch: {'installed' if torch_ok else 'not installed'}")
    typer.echo(f"extra office:      {'installed' if docling_ok else 'not installed'}")


@app.command()
def doctor(
    manifest: Annotated[Path | None, typer.Option(help="Override the configured manifest.")] = None,
    check_endpoints: Annotated[
        bool, typer.Option(help="Probe configured local/remote endpoint reachability.")
    ] = True,
) -> None:
    """Validate configuration, models.toml pins, optional extras, and endpoint reachability."""
    settings = _load_doctor_settings()
    ok = _check_doctor_manifest(manifest or settings.models_manifest, settings.model_profile)
    _echo_optional_extras()

    if check_endpoints and settings.execution_mode == ExecutionMode.LOCAL_OPENAI:
        status_text = asyncio.run(_probe_openai_endpoint(settings.local_openai_base_url))
        typer.echo(f"local_openai:   {status_text}")

    if not ok:
        raise typer.Exit(code=1)


def _find_project_cache_targets(root: Path) -> list[Path]:
    """Identify strictly project-local cache/temp artifacts (NEVER global HF cache)."""
    candidate_names = (
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "htmlcov",
        "__pycache__",
        ".clinicalgpt_tmp",
    )
    resolved_root = root.resolve()
    targets = [item for item in resolved_root.iterdir() if item.name in candidate_names]
    return sorted(targets)


@app.command()
def clean(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run/--no-dry-run", help="List project-local paths without deleting."),
    ] = True,
    root: Annotated[Path, typer.Option(help="Project root directory.")] = Path(),
) -> None:
    """Clean ONLY project-local caches and temp folders (never global HF cache)."""
    targets = _find_project_cache_targets(root)
    if not targets:
        typer.echo("No project-local cache targets found.")
        return
    for target in targets:
        if dry_run:
            typer.echo(f"[dry-run] would remove: {target}")
        else:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
            typer.echo(f"removed: {target}")


@app.command()
def smoke(
    prompt: Annotated[str, typer.Option(help="De-identified smoke prompt.")] = (
        "Define hypertension in one educational sentence."
    ),
) -> None:
    """Run an end-to-end health + single-turn smoke check against the active mode."""

    async def _run() -> int:
        """Probe provider health, generate a smoke reply, and return an exit status."""
        settings = Settings()
        registry = build_provider_registry(settings)
        try:
            health_map = await registry.probe_health()
            llm_ok = health_map["llm"].ready
            typer.echo(f"llm_ready: {llm_ok} ({health_map['llm'].model_id})")
            if not llm_ok:
                return 1
            reply = await registry.llm.generate(
                [ChatMessage(role="user", content=prompt)],
                max_tokens=128,
                temperature=0.0,
            )
            typer.echo(f"reply_chars: {len(reply)}")
            return 0 if reply.strip() else 1
        finally:
            await registry.aclose()

    code = asyncio.run(_run())
    if code != 0:
        raise typer.Exit(code=code)
