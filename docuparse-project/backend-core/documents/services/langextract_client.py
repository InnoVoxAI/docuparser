from typing import Any

from django.conf import settings
from django.db import connection

from documents.services.service_errors import internal_service_headers, request_json

# A extração roda no backend-ocr desde o AR-50 (D-02), que absorveu o
# langextract-service; o nome do cliente ficou.
SERVICE_NAME = "backend-ocr-extract"


class LangExtractClient:
    def __init__(self):
        self.base_url = settings.BACKEND_OCR_URL

    def extract_with_schema(
        self,
        raw_text: str,
        schema_definition: dict[str, Any],
        layout: str = "generic",
        document_type: str = "unknown",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Call the backend-ocr LLM extraction endpoint (/api/v1/extract) synchronously.

        `metadata` vai para os logs da extração (AR-68): use
        `extraction_metadata(document)` para mandar tenant e documento.

        Raises TransientServiceError / PermanentServiceError (ver service_errors).
        """
        url = f"{self.base_url}/api/v1/extract"
        payload = {
            "raw_text": raw_text,
            "layout": layout,
            "document_type": document_type,
            "schema_definition": schema_definition,
            "metadata": metadata or {},
        }
        timeout = getattr(settings, "DOCUPARSE_EXTRACTION_TIMEOUT_SECONDS", 300)
        return request_json(
            SERVICE_NAME,
            "POST",
            url,
            json=payload,
            headers=internal_service_headers(),
            timeout=timeout,
        )


def extraction_metadata(document) -> dict[str, str]:  # noqa: ANN001
    """Tenant (o schema, mesmo valor do `tenant=` do worker) e documento."""
    return {
        "tenant_id": connection.schema_name or "public",
        "document_id": str(document.id),
    }
