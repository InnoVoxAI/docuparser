"""AR-39: o read timeout da extração vem de DOCUPARSE_EXTRACTION_TIMEOUT_SECONDS."""

from __future__ import annotations

from unittest import mock

from documents.services import langextract_client
from documents.services.langextract_client import LangExtractClient


def _timeout_used() -> int:
    with mock.patch.object(
        langextract_client, "request_json", return_value={"fields": {}}
    ) as request_json:
        LangExtractClient().extract_with_schema("texto", {"schema_id": "x"})
    return request_json.call_args.kwargs["timeout"]


def test_extraction_goes_to_backend_ocr(settings) -> None:
    # AR-51: o langextract-service foi fundido no backend-ocr (D-02).
    settings.BACKEND_OCR_URL = "http://ocr:8080"
    with mock.patch.object(
        langextract_client, "request_json", return_value={"fields": {}}
    ) as request_json:
        LangExtractClient().extract_with_schema("texto", {"schema_id": "x"})
    assert request_json.call_args.args[2] == "http://ocr:8080/api/v1/extract"


def test_extraction_timeout_defaults_to_300_seconds() -> None:
    # Antes eram 120 s fixos: a chamada ao LLM passava disso e o ReadTimeout
    # (permanente) derrubava o job na primeira tentativa.
    assert _timeout_used() == 300


def test_extraction_timeout_comes_from_settings(settings) -> None:
    settings.DOCUPARSE_EXTRACTION_TIMEOUT_SECONDS = 180
    assert _timeout_used() == 180


def test_metadata_goes_in_the_payload() -> None:
    # AR-68: sem isto o langextract logava tenant=unknown.
    with mock.patch.object(
        langextract_client, "request_json", return_value={"fields": {}}
    ) as request_json:
        LangExtractClient().extract_with_schema(
            "texto",
            {"schema_id": "x"},
            metadata={"tenant_id": "tenant_demo", "document_id": "abc"},
        )
    assert request_json.call_args.kwargs["json"]["metadata"] == {
        "tenant_id": "tenant_demo",
        "document_id": "abc",
    }


def test_metadata_defaults_to_empty() -> None:
    with mock.patch.object(
        langextract_client, "request_json", return_value={"fields": {}}
    ) as request_json:
        LangExtractClient().extract_with_schema("texto", {"schema_id": "x"})
    assert request_json.call_args.kwargs["json"]["metadata"] == {}


def test_extraction_metadata_uses_the_current_schema() -> None:
    document = mock.Mock(id="0b5e7a7e-0000-0000-0000-000000000001")
    with mock.patch.object(langextract_client, "connection") as conn:
        conn.schema_name = "tenant_demo"
        assert langextract_client.extraction_metadata(document) == {
            "tenant_id": "tenant_demo",
            "document_id": "0b5e7a7e-0000-0000-0000-000000000001",
        }
