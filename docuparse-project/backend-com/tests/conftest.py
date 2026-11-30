from __future__ import annotations

import sys
from pathlib import Path

import pytest

SERVICE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVICE_ROOT.parent
sys.path.insert(0, str(SERVICE_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "contracts"))
sys.path.insert(0, str(PROJECT_ROOT / "shared"))


@pytest.fixture(autouse=True)
def _no_core_sync_backoff(monkeypatch):
    """AR-60: as esperas do retry (0,5 s e 1,5 s) não rodam de verdade nos testes."""
    from services import document_ingest

    delays: list[float] = []
    monkeypatch.setattr(document_ingest, "_sleep", delays.append)
    return delays


@pytest.fixture(autouse=True)
def _dev_environment(monkeypatch):
    """AR-94: sem token, o com só abre em dev/local/test. Os testes rodam como `test`
    (o CI já define isso); quem testa a falha fechada troca com monkeypatch."""
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "test")
