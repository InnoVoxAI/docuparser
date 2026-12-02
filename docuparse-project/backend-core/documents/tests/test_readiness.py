"""AR-72: `/api/ocr/ready` do core checa o banco."""

from __future__ import annotations

from unittest.mock import patch

from django.db.utils import OperationalError
from django.test import TestCase


class ReadinessTests(TestCase):
    def test_ready_with_database(self) -> None:
        response = self.client.get("/api/ocr/ready")

        assert response.status_code == 200
        assert response.json() == {
            "status": "ready",
            "service": "docuparse-backend-core",
            "database": "ok",
        }

    def test_not_ready_without_database(self) -> None:
        with patch(
            "django.db.backends.utils.CursorWrapper.execute",
            side_effect=OperationalError("connection refused"),
        ):
            response = self.client.get("/api/ocr/ready")

        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "not_ready"
        assert body["database"].startswith("OperationalError")

    def test_ready_ignores_tenant_headers(self) -> None:
        # Probe não depende de resolver tenant: um X-Tenant inexistente não vira 400.
        response = self.client.get("/api/ocr/ready", HTTP_X_TENANT="nao-existe")

        assert response.status_code == 200
