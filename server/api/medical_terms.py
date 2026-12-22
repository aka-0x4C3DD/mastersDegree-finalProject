"""Medical term detection endpoints."""

from flask import jsonify, request

from utils.file_processor import detect_medical_terms


def register_term_routes(app, model_manager):
    @app.route('/api/detect-medical-terms', methods=['POST'])
    def detect_medical_terms_endpoint():
        data = request.get_json(silent=True)
        text = data.get('text') if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip():
            return jsonify({'error': 'No text provided'}), 400

        return jsonify({'medical_terms': detect_medical_terms(text, model_manager)})
