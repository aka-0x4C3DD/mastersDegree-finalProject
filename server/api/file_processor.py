"""File processing endpoints."""

from flask import jsonify, request

from utils.file_processor import process_file


def register_file_routes(app, model_manager, device_config):
    """Use the same inference manager as the query and medical-term routes."""

    @app.route('/api/process-file', methods=['POST'])
    def handle_file_upload():
        file = request.files.get('file')
        if file is None:
            return jsonify({'error': 'No file uploaded'}), 400
        if not file.filename:
            return jsonify({'error': 'No file selected'}), 400

        return jsonify(process_file(file, model_manager))
