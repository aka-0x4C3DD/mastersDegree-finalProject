# Third-Party Notices & Model Terms

This file documents third-party libraries, machine learning models, medical data APIs, and vendored frontend assets used by ClinicalGPT (`main-alt`). Application code in `src/clinicalgpt/` is licensed under Apache-2.0 (`LICENSE-APACHE`), while original upstream material remains CC0-1.0 (`LICENSE`). Third-party weights are **not** committed to this repository and remain subject to their respective upstream terms.

## 1. Hugging Face Model Licenses

Pinned commit SHAs and profiles are single-sourced in [`models.toml`](models.toml).

### Health AI Developer Foundations (HAI-DEF) Models
Models governed by the Google Health AI Developer Foundations Terms of Use:
- `google/medgemma-2-E4B-it` (`gated=auto`, `safetensors`)
- `google/medgemma-2-26B-A4B-it` (`gated=auto`, `safetensors`)
- `google/medgemma-1.5-4b-it` (`gated=auto`, `safetensors`)
- `google/medsiglip-448` (`gated=auto`, `safetensors`)

**HAI-DEF Notice & Section 3.2 Pass-Through Terms:**
- Official Terms: <https://developers.google.com/health-ai-developer-foundations/terms>
- Users accessing, downloading, or running derivative weights (including community GGUF quantizations) must accept the HAI-DEF Terms of Use, adhere to the Prohibited Use Policy, include a copy of the license and notice when distributing weights or derivatives, clearly mark any modified files, and pass through Section 3.2 restrictions to downstream users.
- Use of HAI-DEF models must not cause regulators to deem Google a medical device manufacturer.

### Apache-2.0 Models
- `Qwen/Qwen3.5-9B`, `Qwen/Qwen3.5-4B`, `Qwen/Qwen3.5-27B`
- `ibm-granite/granite-docling-v2-500m`, `ibm-granite/granite-docling-v2-2b`, `ibm-granite/granite-docling-258M`
- `OpenMed/OpenMed-NER-DiseaseDetect-SuperClinical-434M`
- `OpenMed/OpenMed-NER-PharmaDetect-SuperClinical-434M`
- `OpenMed/GLiNER2.5-PII-Multilingual-v1`
- `d4data/biomedical-ner-all`
- `Qwen/Qwen3-Embedding-0.6B`
- `BAAI/bge-reranker-v2-m3`

All Apache-2.0 models retain their original copyright and attribution notices per Apache License, Version 2.0.

### Public-Domain / U.S. Government Works
- `ncbi/MedCPT-Query-Encoder` (National Library of Medicine / NCBI)
- `ncbi/MedCPT-Article-Encoder` (National Library of Medicine / NCBI)

## 2. Official Medical Knowledge APIs

- **NCBI PubMed E-utilities** (`https://eutils.ncbi.nlm.nih.gov/entrez/eutils/`): Subject to NLM/NCBI usage policies (rate limit 3 req/s without key, 10 req/s with `NCBI_API_KEY`; descriptive `tool` and `email` parameters).
- **Europe PMC REST API** (`https://www.ebi.ac.uk/europepmc/webservices/rest/`): Provided by EMBL-EBI; open-access content retains individual article licenses (typically CC-BY).
- **MedlinePlus Health Topics / Connect API** (`https://wsearch.nlm.nih.gov/ws/query`): Provided by the U.S. National Library of Medicine (NLM).

## 3. Core Python Dependencies

Exact resolved versions and hashes are locked in `uv.lock`. Primary packages include:
- `fastapi`, `starlette`, `pydantic`, `pydantic-settings`, `uvicorn` (MIT / BSD-3-Clause)
- `httpx`, `openai`, `huggingface-hub`, `typer`, `defusedxml` (BSD / Apache-2.0 / MIT)
- `pillow` (MIT-CMU), `pypdfium2` (Apache-2.0 / BSD-3-Clause, PDFium BSD-3-Clause)
- `python-multipart` (Apache-2.0), `cryptography` (Apache-2.0 / BSD-3-Clause)
- `authlib`, `joserfc` (BSD-3-Clause)
- `lancedb`, `pyarrow` (Apache-2.0)

Optional extras (`[local-torch]`, `[office]`, `[dev]`):
- `torch` (BSD-3-Clause), `transformers`, `accelerate`, `safetensors`, `sentence-transformers`, `openmed` (Apache-2.0), `numpy` (BSD-3-Clause)
- `docling` (MIT)
- `pytest`, `ruff`, `mypy`, `bandit`, `pip-audit` (MIT / Apache-2.0)

## 4. Self-Hosted Frontend Vendor Assets

Frontend assets under `src/clinicalgpt/static/vendor/` are self-hosted (zero runtime CDNs, offline-ready) and integrity-pinned via [`src/clinicalgpt/static/vendor/vendor-manifest.json`](src/clinicalgpt/static/vendor/vendor-manifest.json) (verified by `python3 scripts/verify-vendor.py`):

- **Bootstrap `5.3.9`** (`MIT`)
  - `vendor/bootstrap/css/bootstrap.min.css` — `sha384-yEPZ7jP9S0QKiUQ0m3jjsO4ProIW7wvR9gXkI7JOGa2XVsw53Yke2bsdkBbjmmiX`
  - `vendor/bootstrap/js/bootstrap.bundle.min.js` — `sha384-WyOxWvTyr1QaMPfiPJSv76iReVthorl5uWlFtZPyK0IEB0hGzo9y5Bp9mYanr8Bu`
- **Font Awesome Free `6.7.2`** (`CC-BY-4.0 AND OFL-1.1 AND MIT` — Icons: CC-BY-4.0; Fonts: SIL OFL 1.1; Code: MIT)
  - `vendor/fontawesome/css/all.min.css` — `sha384-nRgPTkuX86pH8yjPJUAFuASXQSSl2/bBUiNV47vSYpKFxHJhbcrGnmlYpYJMeD7a`
  - `vendor/fontawesome/webfonts/fa-brands-400.ttf` — `sha384-sVbZUNVZWPj8bqWYhryjUx8yliiq0NTMCDoGRhWBdl9049SfaNwMH4zKcYUCHYsC`
  - `vendor/fontawesome/webfonts/fa-brands-400.woff2` — `sha384-5bQWftm2RhZySCFP7cLHM9Q0J7z6ky5sbicvUH56HGBRUDIGyAj52Py3qqJcISlb`
  - `vendor/fontawesome/webfonts/fa-regular-400.ttf` — `sha384-k2+OiOWuJnJ+ykFVRnXlmenTtZk09Iyc9bQxTdLsGHVb5z94VFyPDZcc8KoTfhTQ`
  - `vendor/fontawesome/webfonts/fa-regular-400.woff2` — `sha384-Z05gtC6+ONF8+7LTo5Vz1F6CZZS7YFou0LyBMChIU/hvIv6nbDo9UpXr8qKbFUPq`
  - `vendor/fontawesome/webfonts/fa-solid-900.ttf` — `sha384-BgBSLF2YWxewkUxcUBiIIkLEfhga95l3wB6uwJJTqOK9KrccAVTfGj2+U8ZI6KpY`
  - `vendor/fontawesome/webfonts/fa-solid-900.woff2` — `sha384-77y8nNGW9eYPJKjLxoeFrOIkHDBkRk9yWR1JHddn++xVgG4hAQIyuDbKcPV/Cjh5`
  - `vendor/fontawesome/webfonts/fa-v4compatibility.ttf` — `sha384-4QZPVj3VMwLrdBjvahsaEjW6vK17Fiq8Kr0f923UmlvNhw5mTPgv4RZ7/M4B9b1O`
  - `vendor/fontawesome/webfonts/fa-v4compatibility.woff2` — `sha384-Uy/KccGyZLu1jwi6YCDR9/POuHg5TwhzCxLClb5wnGswbKJAibUvdHlrv0ixldrp`
- **Marked `18.4.2`** (`MIT`)
  - `vendor/marked/marked.min.js` — `sha384-QvXNYvhpa+lukFijvdYPjJP+Qm5GmSdn1bMcP3nmWpGuIacZRn49EQA41RxKqYFT`
- **DOMPurify `3.5.2`** (`Apache-2.0 OR MPL-2.0`)
  - `vendor/dompurify/purify.min.js` — `sha384-Zde7GXYEqivtf6MDEdlJYlSvFw8HvMuFNe97MxA/ZaALvsMNSB/+vUheqcIZyTlL`
