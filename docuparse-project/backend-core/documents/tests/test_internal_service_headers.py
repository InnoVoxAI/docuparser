"""AR-64: o core manda o token interno ao backend-ocr e ao langextract."""

from __future__ import annotations

from io import BytesIO
from unittest import mock

import pytest

from documents.services import langextract_client, ocr_client
from documents.services.langextract_client import LangExtractClient
from documents.services.ocr_client import OCRClient


def _calls(module, call):
    with mock.patch.object(module, "request_json", return_value={}) as request_json:
        call()
    return request_json.call_args.kwargs["headers"]


CALLS = [
    (ocr_client, lambda: OCRClient().list_engines()),
    (ocr_client, lambda: OCRClient().process_document(BytesIO(b"x"), "a.pdf")),
    (
        langextract_client,
        lambda: LangExtractClient().extract_with_schema("t", {"schema_id": "x"}),
    ),
]


@pytest.mark.parametrize("module,call", CALLS)
def test_sends_bearer_when_token_configured(settings, module, call) -> None:
    settings.DOCUPARSE_INTERNAL_SERVICE_TOKEN = "svc-token"
    assert _calls(module, call) == {"Authorization": "Bearer svc-token"}


@pytest.mark.parametrize("module,call", CALLS)
def test_no_header_without_token(settings, module, call) -> None:
    settings.DOCUPARSE_INTERNAL_SERVICE_TOKEN = ""
    assert _calls(module, call) == {}
