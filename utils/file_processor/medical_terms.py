"""Local term extraction and restricted outbound search vocabulary."""

import logging
import re

logger = logging.getLogger(__name__)

# More comprehensive medical terminology database
MEDICAL_TERMINOLOGY = {
    "conditions": [
        'diabetes', 'hypertension', 'cancer', 'asthma', 'arthritis', 'alzheimer', 
        'parkinson', 'obesity', 'depression', 'anxiety', 'schizophrenia', 'bipolar', 
        'adhd', 'autism', 'influenza', 'pneumonia', 'covid', 'insomnia', 'fibromyalgia',
        'osteoporosis', 'copd', 'anemia', 'leukemia', 'lymphoma', 'melanoma', 'eczema', 
        'psoriasis', 'lupus', 'epilepsy', 'sclerosis', 'hepatitis', 'cirrhosis', 'gastritis'
    ],
    "symptoms": [
        'pain', 'ache', 'nausea', 'dizziness', 'fatigue', 'fever', 'cough', 'rash',
        'swelling', 'inflammation', 'bleeding', 'bruising', 'numbness', 'tingling',
        'stiffness', 'weakness', 'shortness of breath', 'chest pain', 'congestion',
        'insomnia', 'headache', 'migraine', 'runny nose', 'sore throat', 'wheezing'
    ],
    "anatomy": [
        'heart', 'lung', 'liver', 'kidney', 'brain', 'spine', 'joint', 'artery', 'vein',
        'muscle', 'bone', 'tendon', 'ligament', 'cartilage', 'thyroid', 'pancreas',
        'intestine', 'colon', 'stomach', 'esophagus', 'skin', 'nerve', 'blood', 'tissue'
    ],
    "procedures": [
        'surgery', 'transplant', 'biopsy', 'scan', 'mri', 'ct scan', 'x-ray', 'ultrasound', 
        'therapy', 'vaccination', 'immunization', 'screening', 'dialysis', 'transfusion',
        'chemotherapy', 'radiation', 'bypass', 'stent', 'implant', 'laparoscopy', 'endoscopy'
    ],
    "medications": [
        'antibiotic', 'antiviral', 'analgesic', 'nsaid', 'steroid', 'insulin', 'statin',
        'diuretic', 'antihistamine', 'antidepressant', 'antipsychotic', 'sedative',
        'vaccine', 'opioid', 'bronchodilator', 'anticoagulant', 'antihypertensive'
    ]
}

# Frequency table of common medical terms (simplified)
MEDICAL_TERMS_FREQUENCY = {
    'diabetes': 0.95, 'hypertension': 0.93, 'cancer': 0.9, 'asthma': 0.85,
    'heart disease': 0.92, 'stroke': 0.88, 'alzheimer': 0.82, 'arthritis': 0.8,
    'depression': 0.78, 'anxiety': 0.75, 'infection': 0.85, 'inflammation': 0.7,
    'vaccine': 0.85, 'antibiotic': 0.75, 'surgery': 0.8, 'therapy': 0.7,
    'diagnosis': 0.9, 'prognosis': 0.85, 'treatment': 0.9, 'symptom': 0.88
}


_SEARCH_TERMS = frozenset(MEDICAL_TERMS_FREQUENCY).union(*MEDICAL_TERMINOLOGY.values())


def _model_terms(text, model_manager):
    """Keep only short, literal spans from the text, even if the model invents terms."""
    if not model_manager or not text.strip():
        return []
    sample = text[:1000]
    prompt = (
        "User: Extract medical terms from the text. Exclude names and identifiers. "
        "Return only a comma-separated list of terms found verbatim in the text."
        f"\n\n{sample}\n\nAssistant:"
    )
    try:
        response = model_manager.generate_response(prompt)
    except Exception as exc:
        logger.warning("Medical term extraction unavailable (%s)", type(exc).__name__)
        return []
    if not isinstance(response, str):
        return []
    terms = []
    for item in response.split(','):
        term = item.strip().lower()
        if (
            re.fullmatch(r"[a-z0-9][a-z0-9 -]{1,63}", term)
            and term not in terms
            and re.search(r"\b" + re.escape(term) + r"\b", sample.lower())
        ):
            terms.append(term)
    return terms


def detect_medical_terms(text, model_manager=None):
    """Supplement the existing local vocabulary with terms identified by the model."""
    normalized = text.lower()
    terms = set(_model_terms(text, model_manager))
    for term in _SEARCH_TERMS:
        if re.search(r"\b" + re.escape(term) + r"\b", normalized):
            terms.add(term)
    return sorted(terms)


def extract_search_keywords(text, model_manager, max_keywords=7):
    """Only recognized medical terms selected by the model can leave the server."""
    terms = [term for term in _model_terms(text, model_manager) if term in _SEARCH_TERMS]
    return " ".join(terms[:max_keywords])
