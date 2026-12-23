# SPDX-License-Identifier: Apache-2.0
"""Security tests verifying PHI/token redaction in structured JSON log output."""

from __future__ import annotations

import json
import logging
import time

from clinicalgpt.security.logging import (
    PHIRedactionFilter,
    RedactingJsonFormatter,
    redact_sensitive_text,
    set_request_id,
)


def test_structured_json_logger_redacts_secrets_and_phi() -> None:
    formatter = RedactingJsonFormatter()
    filt = PHIRedactionFilter()
    set_request_id("req-opaque-123")

    record = logging.LogRecord(
        name="clinicalgpt.test",
        level=logging.INFO,
        pathname="x.py",
        lineno=1,
        msg=(
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig "
            "hf_AbCdEfGhIjKlMnOpQrStUv "
            "email=patient.alice@example.org "
            "ssn=123-45-6789 MRN: 987654 phone=555-123-4567"
        ),
        args=(),
        exc_info=None,
    )
    record.route = "/api/v1/chat"
    record.status = 200
    record.secret_extra_field = "must_not_appear"  # not allowlisted

    assert filt.filter(record) is True
    rendered = formatter.format(record)
    parsed = json.loads(rendered)

    assert parsed["request_id"] == "req-opaque-123"
    assert parsed["route"] == "/api/v1/chat"
    assert parsed["status"] == 200
    assert "secret_extra_field" not in parsed

    for leaked in (
        "eyJhbGciOiJIUzI1NiJ9",
        "hf_AbCdEfGhIjKlMnOpQrStUv",
        "patient.alice@example.org",
        "123-45-6789",
        "987654",
        "555-123-4567",
    ):
        assert leaked not in rendered

    set_request_id(None)


def test_redacts_structured_arguments_and_exception_details() -> None:
    from clinicalgpt.security.logging import get_logger

    logger = get_logger("clinicalgpt.synthetic")
    assert logger.name == "clinicalgpt.synthetic"
    secret = "person@example.org"
    for msg, args in [
        ("contact %s %s", (secret, 42)),
        ("contact %(addr)s %(n)s", ({"addr": secret, "n": 12},)),
        ({"contact": secret}, ()),
    ]:
        record = logging.LogRecord(
            logger.name,
            logging.ERROR,
            "test.py",
            1,
            msg,
            args,
            (ValueError, ValueError(secret), None),
        )
        record.event = [secret]
        assert PHIRedactionFilter().filter(record)
        rendered = RedactingJsonFormatter().format(record)
        assert secret not in rendered
        assert json.loads(rendered)["error_type"] == "ValueError"


def test_custom_log_record_mapping_is_redacted() -> None:
    from collections import UserDict

    record = logging.LogRecord(
        "test",
        logging.INFO,
        "test.py",
        1,
        "%(contact)s",
        (UserDict({"contact": "person@example.org"}),),
        None,
    )
    assert PHIRedactionFilter().filter(record)
    assert "person@example.org" not in RedactingJsonFormatter().format(record)


def test_phi_redaction_regex_is_linear_and_matches_expected_markers() -> None:
    for sample in ("MRN: 12345", "patient_id = P-99", "dob 1980-01-01"):
        assert redact_sensitive_text(sample) == "[REDACTED_PHI]"

    benign = "dob " + (" " * 40000) + "!"
    started = time.monotonic()
    result = redact_sensitive_text(benign)
    elapsed = time.monotonic() - started
    assert result.endswith("!")
    assert "[REDACTED_PHI]" not in result
    assert elapsed < 0.5
