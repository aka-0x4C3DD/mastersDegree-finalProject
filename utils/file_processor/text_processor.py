"""Analyze text through the application's configured inference manager."""

from .medical_terms import detect_medical_terms
from .utils import split_text_into_chunks, summarize_text_results


def process_text_file(file, model_manager):
    content = file.read().decode('utf-8').strip()
    chunks = split_text_into_chunks(content)
    results = [process_text_chunk(chunk, model_manager) for chunk in chunks]
    medical_terms = detect_medical_terms(content, model_manager)
    return {
        "file_type": "text",
        "chunks_processed": len(chunks),
        "medical_terms_detected": medical_terms[:20],
        "medical_term_count": len(medical_terms),
        "response": summarize_text_results(results, content),
    }


def process_text_chunk(text, model_manager):
    if not text:
        return {"response": "No text to analyze"}
    prompt = f"User: Please analyze the following medical text and provide insights:\n\n{text}\n\nAssistant:"
    return {"response": model_manager.generate_response(prompt)}
