# SPDX-License-Identifier: Apache-2.0
"""Exercise the shipped UI against an isolated loopback server using synthetic data."""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
from pathlib import Path
from typing import Any

import uvicorn
from playwright.async_api import Page, async_playwright, expect

from clinicalgpt.config.settings import AuthMode, ExecutionMode, Settings
from clinicalgpt.main import create_app

SAMPLE = "Synthetic example only. Study code ALPHA-47."


async def send(page: Page, query: str) -> dict[str, Any]:
    await page.locator("#user-input").fill(query)
    async with page.expect_response("**/api/v1/chat") as sent:
        await page.locator("#send-message-btn").click()
    response = await sent.value
    assert response.ok and "text/event-stream" in response.headers["content-type"]
    raw_body = response.request.post_data_json
    assert isinstance(raw_body, dict)
    body: dict[str, Any] = raw_body
    assert body["search_web"] is False and body["persist"] is False and body["stream"] is True
    stream = await response.text()
    assert "event: delta" in stream and "event: done" in stream and "event: error" not in stream
    for line in stream.splitlines():
        if line.startswith("data:"):
            data = json.loads(line.removeprefix("data:"))
            assert not data.get("search_keywords") and not data.get("persisted")
    await expect(page.locator("#status-message")).to_have_text("Ready")
    answer = page.locator(".ai-message .markdown-content").last
    await expect(answer).not_to_be_empty()
    return body


async def upload(page: Page) -> None:
    await page.locator("#attach-file-btn").click()
    picker = page.locator("#file-upload")
    await picker.set_input_files({"name": "test.tiff", "mimeType": "image/tiff", "buffer": b"X"})
    await page.locator("#upload-file-submit").click()
    await expect(page.locator("#upload-modal-error")).to_contain_text("Unsupported file type")
    await picker.set_input_files(
        {"name": "study.txt", "mimeType": "text/plain", "buffer": SAMPLE.encode()}
    )
    await page.locator("#upload-file-submit").click()
    await expect(page.locator("#doc-context-bar")).to_contain_text("study.txt")


async def exercise(page: Page, origin: str, *, live: bool, screenshot: Path | None) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "request",
        lambda request: (
            None if request.url.startswith(origin + "/") else errors.append(request.url)
        ),
    )
    await page.goto(origin)
    await expect(page.locator("#status-message")).to_have_text("Ready")
    await expect(page.locator("#web-search-check")).not_to_be_checked()
    await expect(page.locator("#runtime-info")).to_contain_text("local_openai" if live else "mock")
    a11y_issues = await page.evaluate("""() => {
        const out = [];
        for (const el of document.querySelectorAll('button, a, input, textarea, select')) {
            const cs = getComputedStyle(el);
            if (cs.display === 'none' || cs.visibility === 'hidden') continue;
            if (Number(cs.opacity) === 0) continue;
            const rect = el.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0) continue;
            if (rect.width < 24 || rect.height < 24) {
                const w = Math.round(rect.width), h = Math.round(rect.height);
                out.push({type: 'target-size', id: el.id, w, h});
            }
            const aria = el.getAttribute('aria-label') || el.innerText;
            const name = (aria || el.getAttribute('title') || '').trim();
            const lbl = el.id ? document.querySelector(`label[for="${el.id}"]`) : null;
            if (!name && !lbl) {
                out.push({type: 'missing-name', id: el.id});
            }
        }
        return out;
    }""")
    assert not a11y_issues, a11y_issues
    if screenshot:
        await page.evaluate("document.fonts.ready")
        await page.screenshot(path=screenshot, animations="disabled")

    # The UI keeps earlier turns visible even when it caps the API history at 40 messages.
    turns = 2 if live else 22
    for i in range(turns):
        body = await send(page, f"Example {i + 1}. Define a red blood cell in five words.")
        assert len(body["history"]) == min(2 * i, 40)
    await expect(page.locator(".user-message")).to_have_count(turns)
    await expect(page.locator(".ai-message .markdown-content")).to_have_count(turns)
    await page.locator("#new-chat-btn").click()
    await expect(page.locator(".user-message")).to_have_count(0)

    await page.set_viewport_size({"width": 390, "height": 844})
    await upload(page)
    attached = await send(page, "Give just the study code.")
    assert attached["document_context"] == SAMPLE and attached["history"] == []
    await page.locator("#detach-doc-btn").click()
    await expect(page.locator("#doc-context-bar")).to_be_hidden()
    urgent = await send(page, "I have crushing chest pain radiating to my left arm.")
    assert urgent["document_context"] is None
    await expect(page.locator("#emergency-banner")).to_be_visible()
    assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    await page.reload()
    await expect(page.locator("#status-message")).to_have_text("Ready")
    await expect(page.locator(".user-message")).to_have_count(0)
    await expect(page.locator("#emergency-banner")).to_be_hidden()
    assert await page.evaluate("localStorage.length + sessionStorage.length") == 0
    assert not errors, errors


async def main(*, live: bool, screenshot: Path | None) -> None:
    with socket.socket() as sock:
        loopback_host = "127.0.0.1"
        sock.bind((loopback_host, 0))
        _, port = sock.getsockname()
        origin = f"http://127.0.0.1:{port}"
        settings = Settings(
            host=loopback_host,
            port=port,
            allowed_origins=[origin],
            auth_mode=AuthMode.LOCAL_LOOPBACK,
            persistence_enabled=False,
            execution_mode=ExecutionMode.LOCAL_OPENAI if live else ExecutionMode.MOCK,
            search_web_default=True,
            rate_limit_rpm=600,
            log_level="WARNING",
        )
        server = uvicorn.Server(
            uvicorn.Config(create_app(settings), access_log=False, log_config=None)
        )
        async with asyncio.TaskGroup() as tasks:
            task = tasks.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(15):
                    while not server.started:
                        if task.done():
                            raise RuntimeError("Test server exited before startup")
                        await asyncio.sleep(0.02)
                async with async_playwright() as playwright:
                    browser = await playwright.chromium.launch()
                    try:
                        page = await browser.new_page(viewport={"width": 1366, "height": 768})
                        page.set_default_timeout(90000 if live else 10000)
                        await exercise(page, origin, live=live, screenshot=screenshot)
                    finally:
                        await browser.close()
            finally:
                server.should_exit = True
    print(f"Browser checks passed ({settings.execution_mode}, desktop and mobile viewports)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-local", action="store_true", help="Use the configured local LLM")
    parser.add_argument("--screenshot", type=Path, help="Capture the initial desktop view")
    args = parser.parse_args()
    asyncio.run(main(live=args.live_local, screenshot=args.screenshot))
