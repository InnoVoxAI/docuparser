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


def test_extraction_timeout_defaults_to_300_seconds() -> None:
    # Antes eram 120 s fixos: a chamada ao LLM passava disso e o ReadTimeout
    # (permanente) derrubava o job na primeira tentativa.
    assert _timeout_used() == 300


def test_extraction_timeout_comes_from_settings(settings) -> None:
    settings.DOCUPARSE_EXTRACTION_TIMEOUT_SECONDS = 180
    assert _timeout_used() == 180
