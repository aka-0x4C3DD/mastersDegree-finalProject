# Clinical Safety & Regulatory Posture

## 1. Intended Use & Limitations

ClinicalGPT is an **educational and research prototype** only.

- It is **not** a medical device, Software as a Medical Device (SaMD), or clinical decision support (CDS) tool cleared by the FDA, EMA/CE, or any other regulatory authority.
- It must **not** be used for autonomous clinical diagnosis, treatment selection, medication dosing, triage, or emergency medical decisions.
- Outputs may be incomplete, outdated, or factually incorrect even when retrieved from official medical APIs. Always verify guidance with qualified clinicians and primary literature.

## 2. Built-In Safety Guardrails (`src/clinicalgpt/security/clinical_safety.py`)

Every chat and document response carries a structured `SafetyBanner`:

1. **Persistent non-diagnostic disclaimer**: Displayed continuously in the UI (never dismissed on the first message):
   > *"Educational and research information only — not medical advice or diagnosis. Consult a qualified healthcare professional."*
2. **Deterministic emergency red-flag detector**: Scans user text *before/alongside* generation for acute warning categories:
   - `chest_pain_cardiac` (crushing/severe chest pain, radiating symptoms, heart attack)
   - `stroke_signs` (facial droop, slurred speech, sudden numbness/weakness/confusion/vision loss)
   - `acute_dyspnea` (cannot breathe, severe shortness of breath, gasping, turning blue)
   - `anaphylaxis` (anaphylaxis, throat/tongue/lip swelling)
   - `severe_bleeding` (uncontrolled/severe bleeding, coughing up blood)
   - `suicidal_ideation` (self-harm or crisis language)

   Matches trigger `is_emergency_red_flag = true` with immediate local emergency-services guidance (`911 / 999 / 112` or local crisis helpline).
3. **Citation grounding check (`verify_cited_ids`)**: Compares bracketed citation references in model answers against actually retrieved source IDs (`PMID`, `PMC`, `DOI`, or connector IDs). Any fabricated or unmatched identifiers are surfaced in `unverified_citation_ids`.
4. **OCR numeric verification warning**: When a response incorporates OCR-extracted text or structured tables (`ocr_used=true` / `requires_numeric_verification=true`), users are explicitly warned to verify all digits, decimal points, units, and medication dosages against the original document or image.
5. **Remote inference warning**: Mode A (`hf_router`) attaches `remote_mode_warning` reminding users not to submit real PHI without an approved BAA/DPA and Zero Data Retention agreement.

## 3. Data & Privacy Responsibility

- **No PHI in default outbound traffic**: `search_web` defaults to `false`. When enabled, retrieve using de-identified medical search terms rather than patient identifiers.
- **No silent local PHI accumulation**: Chat history is ephemeral in memory by default (`CLINICALGPT_PERSISTENCE_ENABLED=false`). Logs omit prompts, answers, filenames, and OCR text.
- **Regulated deployments**: Processing real PHI or special-category health data under HIPAA, GDPR, India DPDP, FDA CDS guidance, or the EU AI Act requires organizational governance, formal clinical validation, risk management, single-tenant or on-prem hosting, signed BAAs/DPAs, and legal review beyond this repository.

## 4. Model Terms & Pass-Through Compliance

HAI-DEF models (`google/medgemma-*`, `google/medsiglip-448`) are governed by Google's Health AI Developer Foundations Terms of Use (including the Prohibited Use Policy and Section 3.2 pass-through obligations). See [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).
