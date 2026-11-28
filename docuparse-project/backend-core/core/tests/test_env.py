"""`core/env.py:env_choice` (AR-31, DOCUPARSE_PROCESSING_MODE)."""

from __future__ import annotations

import pytest
from core.env import env_choice
from django.core.exceptions import ImproperlyConfigured

NAME = "DOCUPARSE_TEST_CHOICE"
CHOICES = {"thread", "queue"}


class TestEnvChoice:
    def test_missing_or_empty_is_the_default(self, monkeypatch) -> None:
        monkeypatch.delenv(NAME, raising=False)
        assert env_choice(NAME, CHOICES, default="thread") == "thread"
        monkeypatch.setenv(NAME, "  ")
        assert env_choice(NAME, CHOICES, default="thread") == "thread"

    def test_value_is_normalized(self, monkeypatch) -> None:
        monkeypatch.setenv(NAME, " Queue ")
        assert env_choice(NAME, CHOICES, default="thread") == "queue"

    def test_unknown_value_fails_at_startup(self, monkeypatch) -> None:
        monkeypatch.setenv(NAME, "queu")
        with pytest.raises(ImproperlyConfigured, match="queu"):
            env_choice(NAME, CHOICES, default="thread")
