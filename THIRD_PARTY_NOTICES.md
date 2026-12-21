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

Frontend assets under `src/clinicalgpt/static/vendor/` are self-hosted (no runtime CDNs) and integrity-pinned via `src/clinicalgpt/static/vendor/vendor-manifest.json` (version, upstream source URL, SHA-384):
- **Bootstrap 5** (MIT License)
- **Font Awesome Free** (Icons: CC-BY-4.0; Fonts: SIL OFL 1.1; Code: MIT)
- **Marked** (MIT License)
- **DOMPurify** (Apache-2.0 OR MPL-2.0)
