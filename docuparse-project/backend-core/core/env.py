"""Leitura de variáveis de ambiente para o settings.py."""

import os

from django.core.exceptions import ImproperlyConfigured

_TRUE_VALUES = {"1", "true", "yes", "on"}


def env_flag(name: str, default: bool = False) -> bool:
    """Lê uma variável de ambiente como booleano.

    Só "1", "true", "yes" e "on" (sem diferenciar maiúsculas) contam como
    verdadeiro. Qualquer outro valor, inclusive "False" e a string vazia, é
    falso. Sem a variável, vale `default`.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_VALUES


def env_choice(name: str, choices: set[str], default: str) -> str:
    """Lê uma variável de ambiente que só aceita alguns valores.

    O valor é normalizado (sem espaços, minúsculo). Sem a variável, ou com ela
    vazia, vale `default`. Um valor fora de `choices` levanta
    `ImproperlyConfigured` na subida: um erro de digitação não pode cair calado
    no padrão.
    """
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw not in choices:
        allowed = ", ".join(sorted(choices))
        raise ImproperlyConfigured(f"{name}={raw!r} inválido; use um de: {allowed}")
    return raw
