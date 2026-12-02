"""AR-88: o read timeout do OCR vem de DOCUPARSE_OCR_TIMEOUT_SECONDS."""

from __future__ import annotations

import io
from unittest import mock

from documents.services import ocr_client
from documents.services.ocr_client import OCRClient


def _timeout_used() -> int:
    with mock.patch.object(ocr_client, "request_json", return_value={}) as request_json:
        OCRClient().process_document(io.BytesIO(b"%PDF"), "doc.pdf")
    return request_json.call_args.kwargs["timeout"]


def test_ocr_timeout_defaults_to_300_seconds() -> None:
    assert _timeout_used() == 300


def test_ocr_timeout_comes_from_settings(settings) -> None:
    settings.DOCUPARSE_OCR_TIMEOUT_SECONDS = 240
    assert _timeout_used() == 240
