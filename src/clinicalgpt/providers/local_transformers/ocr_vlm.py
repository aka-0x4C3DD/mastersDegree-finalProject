# SPDX-License-Identifier: Apache-2.0
"""PDF text-layer fast path (pypdfium2) with lazy Granite-Docling VLM OCR fallback."""

from __future__ import annotations

import asyncio
import io
from typing import Any

import pypdfium2 as pdfium

from clinicalgpt.config.defaults import ModelEntry
from clinicalgpt.providers.base import OCRPageResult, ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.local_transformers.device import detect_device, resolve_torch_dtype
from clinicalgpt.providers.local_transformers.runtime import (
    build_safe_load_kwargs,
    build_tokenizer_kwargs,
    is_local_torch_installed,
    require_local_torch,
    resolve_dtype_kwarg,
    validate_model_entry,
)

DEFAULT_MIN_TEXT_LAYER_CHARS = 40


def extract_pdf_text_fast_path(
    pdf_bytes: bytes,
    *,
    max_pages: int = 20,
) -> tuple[list[tuple[int, str]], int]:
    """Extract embedded PDF text layers via pypdfium2 within page cap.

    Returns (list of (page_number, text), total_page_count).
    """
    try:
        pdf = pdfium.PdfDocument(pdf_bytes)
    except Exception as exc:
        # Never leak raw pdfium exception details; surface actionable error.
        raise ValueError("PDF could not be opened (corrupt or password-protected)") from exc
    try:
        total_pages = len(pdf)
        limit = min(total_pages, max(1, max_pages))
        pages: list[tuple[int, str]] = []
        for idx in range(limit):
            page = pdf.get_page(idx)
            try:
                textpage = page.get_textpage()
                try:
                    text = str(textpage.get_text_range() or "").strip()
                finally:
                    textpage.close()
            finally:
                page.close()
            pages.append((idx + 1, text))
        return pages, total_pages
    finally:
        pdf.close()


def render_pdf_page_png(
    pdf_bytes: bytes,
    page_number: int,
    *,
    dpi: int = 150,
    max_dpi: int = 300,
) -> bytes:
    """Render a single 1-indexed PDF page to PNG bytes within DPI cap."""
    clamped_dpi = max(72, min(dpi, max_dpi))
    scale = clamped_dpi / 72.0
    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        page = pdf.get_page(page_number - 1)
        try:
            bitmap = page.render(scale=scale)
            try:
                pil_image = bitmap.to_pil()
                buf = io.BytesIO()
                pil_image.save(buf, format="PNG")
                return buf.getvalue()
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        pdf.close()


class LocalDocumentOCRProvider:
    """Runs pypdfium2 text-layer extraction first, invoking VLM OCR only on scanned pages."""

    def __init__(
        self,
        *,
        entry: ModelEntry,
        hf_token: str | None = None,
        min_text_chars: int = DEFAULT_MIN_TEXT_LAYER_CHARS,
    ) -> None:
        """Initialize the local PDF text-layer and VLM OCR provider."""
        self._entry = validate_model_entry(entry)
        self._hf_token = hf_token
        self._min_text_chars = min_text_chars
        self._processor: Any = None
        self._model: Any = None
        self._device_info = detect_device()

    @property
    def model_id(self) -> str:
        """Return the configured VLM OCR repository identifier."""
        return self._entry.repo_id

    def _ensure_loaded(self) -> tuple[Any, Any]:
        """Lazily load and cache the VLM processor and safetensors model."""
        require_local_torch()
        if self._processor is not None and self._model is not None:
            return self._processor, self._model

        from transformers import AutoProcessor

        try:
            from transformers import AutoModelForImageTextToText as vlm_auto_cls
        except ImportError:
            from transformers import AutoModelForVision2Seq as vlm_auto_cls

        proc_kwargs = build_tokenizer_kwargs(self._entry, hf_token=self._hf_token)
        proc_kwargs.pop("revision", None)
        proc_kwargs.pop("trust_remote_code", None)
        model_kwargs = build_safe_load_kwargs(
            self._entry,
            hf_token=self._hf_token,
            device_map=self._device_info.device_map,
            low_cpu_mem_usage=self._device_info.low_cpu_mem_usage,
        )
        model_kwargs.pop("revision", None)
        model_kwargs.pop("trust_remote_code", None)
        model_kwargs.pop("use_safetensors", None)
        model_kwargs.update(
            resolve_dtype_kwarg(vlm_auto_cls, resolve_torch_dtype(self._device_info))
        )

        self._processor = AutoProcessor.from_pretrained(
            self._entry.repo_id,
            revision=self._entry.revision,
            trust_remote_code=False,
            **proc_kwargs,
        )
        self._model = vlm_auto_cls.from_pretrained(
            self._entry.repo_id,
            revision=self._entry.revision,
            trust_remote_code=False,
            use_safetensors=True,
            **model_kwargs,
        )
        if self._device_info.device_map is None and self._device_info.device != "cpu":
            self._model = self._model.to(self._device_info.device)
        self._model.eval()
        return self._processor, self._model

    def _ocr_image_sync(self, image_bytes: bytes, page_number: int) -> OCRPageResult:
        """Run VLM OCR synchronously on a single encoded page image."""
        import torch
        from PIL import Image

        processor, model = self._ensure_loaded()
        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb_image = img.convert("RGB")

        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image"},
                    {
                        "type": "text",
                        "text": "Convert this page to accurate text/markdown preserving numbers.",
                    },
                ],
            }
        ]
        prompt = processor.apply_chat_template(messages, add_generation_prompt=True)
        inputs = processor(text=prompt, images=[rgb_image], return_tensors="pt")
        target_device = next(model.parameters()).device
        inputs = {k: v.to(target_device) for k, v in inputs.items()}
        input_len = int(inputs["input_ids"].shape[1])

        with torch.inference_mode():
            generated = model.generate(**inputs, max_new_tokens=2048, do_sample=False)

        text = str(processor.batch_decode(generated[:, input_len:], skip_special_tokens=True)[0])
        return OCRPageResult(
            page_number=page_number,
            text=text.strip(),
            ocr_used=True,
            warnings=["Verify OCR-extracted numbers and dosages against the original page."],
        )

    async def ocr_image(self, image_bytes: bytes, *, page_number: int = 1) -> OCRPageResult:
        """Run VLM OCR on a single image on a worker thread."""
        try:
            return await asyncio.to_thread(self._ocr_image_sync, image_bytes, page_number)
        except ProviderNotReadyError:
            raise
        except Exception as exc:
            raise ProviderNotReadyError("Local VLM OCR failed") from exc

    async def extract_pdf(
        self,
        pdf_bytes: bytes,
        *,
        max_pages: int = 20,
        dpi: int = 150,
    ) -> list[OCRPageResult]:
        """Extract PDF pages via pypdfium2 and fall back to VLM OCR on scanned pages."""
        try:
            fast_pages, total_pages = await asyncio.to_thread(
                extract_pdf_text_fast_path, pdf_bytes, max_pages=max_pages
            )
        except ValueError as exc:
            from clinicalgpt.security.uploads import UploadValidationError

            raise UploadValidationError(str(exc)) from exc
        results: list[OCRPageResult] = []
        trunc_warning = (
            f"PDF truncated to first {max_pages} of {total_pages} pages."
            if total_pages > max_pages
            else None
        )
        for page_number, text in fast_pages:
            if len(text) >= self._min_text_chars:
                warnings = [trunc_warning] if trunc_warning and page_number == 1 else []
                results.append(
                    OCRPageResult(
                        page_number=page_number,
                        text=text,
                        ocr_used=False,
                        warnings=warnings,
                    )
                )
            elif is_local_torch_installed():
                png_bytes = await asyncio.to_thread(
                    render_pdf_page_png, pdf_bytes, page_number, dpi=dpi
                )
                page_result = await self.ocr_image(png_bytes, page_number=page_number)
                if trunc_warning and page_number == 1:
                    page_result.warnings.append(trunc_warning)
                results.append(page_result)
            else:
                warnings = [
                    "Scanned/low-text page requires optional [local-torch] extra for VLM OCR."
                ]
                if trunc_warning and page_number == 1:
                    warnings.append(trunc_warning)
                results.append(
                    OCRPageResult(
                        page_number=page_number,
                        text=text,
                        ocr_used=False,
                        warnings=warnings,
                    )
                )
        return results

    async def health(self) -> ProviderHealth:
        """Report OCR readiness, noting whether the optional VLM extra is installed."""
        installed = is_local_torch_installed()
        return ProviderHealth(
            provider_id="local_document_ocr",
            role="ocr",
            ready=True,  # pypdfium2 text-layer fast path is always available
            model_id=self._entry.repo_id,
            mode="local_transformers",
            detail="text_layer_only" if not installed else None,
            extra={"revision": self._entry.revision, "vlm_available": installed},
        )

    async def aclose(self) -> None:
        """Release references to the loaded VLM model and processor."""
        self._model = None
        self._processor = None
