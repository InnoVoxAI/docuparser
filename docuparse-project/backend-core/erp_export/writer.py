"""Escritor do Superlógica: o único código que envia dados ao ERP.

Separado do `SuperlogicaClient` (que só faz GET) de propósito: a trava de somente
leitura da importação continua intacta.

- Lista fechada de escritas: a despesa e os seus comprovantes (enviar o arquivo e
  anexá-lo). Qualquer outro método ou caminho é recusado antes da rede.
- Nenhuma retentativa automática no POST: reenviar às cegas pode lançar a despesa duas
  vezes. Quem decide reenviar é o conector, depois de consultar o ERP.
- Nunca registra token, corpo da requisição nem corpo da resposta. A única parte da
  resposta que chega à mensagem de erro é o `msg` de uma recusa de validação, para o
  analista saber o que corrigir.
- O Superlógica devolve a recusa com HTTP 2xx (206) e `status: "500"` no corpo
  (verificado em 2026-12-02). Isso é recusa definitiva, não resposta perdida.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import requests

from erp_export import payload as contract
from erp_export.errors import ExportError
from erp_export.payload import EXPENSE_PATH

logger = logging.getLogger(__name__)

# Escritas permitidas. Ampliar esta lista exige um novo item do épico.
ALLOWED_WRITES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", EXPENSE_PATH),
        ("POST", contract.FILE_UPLOAD_PATH),
        ("POST", contract.ATTACH_PATH),
    }
)

# Chave do id da despesa criada (verificada em 2026-12-02); as outras são tolerância.
_ID_KEYS = ("id_despesa_des", "ID_DESPESA_DES", "id")
_FILE_ID_KEYS = (contract.FILE_ID_KEY, contract.FILE_ID_KEY.upper())

# O que cada escrita é, para a mensagem ao analista.
_SUBJECTS = {
    EXPENSE_PATH: "os dados da despesa",
    contract.FILE_UPLOAD_PATH: "o arquivo do comprovante",
    contract.ATTACH_PATH: "o anexo do comprovante",
}


class WriteNotAllowed(RuntimeError):
    """Método ou caminho fora da lista fechada de escritas."""


@dataclass(frozen=True)
class WriteResult:
    external_id: str
    status_code: int


class SuperlogicaWriter:
    def __init__(
        self,
        app_token: str,
        access_token: str,
        base_url: str,
        *,
        session: requests.Session | None = None,
        timeout: float = 20,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        # Sem HTTPAdapter com retry: o POST nunca é reenviado pela biblioteca.
        self._session = session or requests.Session()
        self._session.headers.update(
            {
                "app_token": app_token,
                "access_token": access_token,
                "Accept": "application/json",
            }
        )

    def post(self, path: str, body: dict[str, str]) -> WriteResult:
        """Envia `body` como formulário (`x-www-form-urlencoded`), como a API exige."""
        response = self._request(path, data=body)
        expense_id = self._read_id(response, _ID_KEYS, "da despesa criada")
        return WriteResult(expense_id, response.status_code)

    def upload_file(
        self, filename: str, content: bytes, content_type: str, *, responsible_id: str
    ) -> str:
        """Salva o arquivo no Superlógica como anexo de despesa e devolve o id dele."""
        response = self._request(
            contract.FILE_UPLOAD_PATH,
            data={
                contract.FILE_TYPE_KEY: contract.FILE_TYPE_EXPENSE,
                contract.FILE_RESPONSIBLE_KEY: responsible_id,
            },
            files={contract.FILE_FIELD: (filename, content, content_type)},
        )
        return self._read_id(response, _FILE_ID_KEYS, "do arquivo enviado")

    def attach_files(self, expense_id: str, file_ids: list[str]) -> None:
        """Liga os arquivos à despesa. Os anexos se somam: não chamar duas vezes."""
        self._request(
            contract.ATTACH_PATH, params=contract.attach_query(expense_id, file_ids)
        )

    def _request(
        self,
        path: str,
        *,
        data: dict[str, str] | None = None,
        files: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> requests.Response:
        normalized = path.strip("/")
        if ("POST", normalized) not in ALLOWED_WRITES:
            raise WriteNotAllowed(f"Escrita não permitida: POST {normalized}.")
        subject = _SUBJECTS[normalized]

        url = f"{self._base_url}/{normalized}"
        try:
            response = self._session.request(
                "POST",
                url,
                data=data,
                files=files,
                params=params,
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            # Só o tipo do erro: a mensagem da biblioteca pode ecoar a requisição.
            logger.warning(
                "superlogica_write path=%s error=%s", normalized, type(exc).__name__
            )
            raise ExportError(
                "network_error",
                "Não foi possível falar com o Superlógica. O pedido pode ou não ter sido aceito.",
                retryable=True,
                outcome_unknown=True,
            ) from None

        status = response.status_code
        logger.info("superlogica_write path=%s status=%s", normalized, status)
        if status in (401, 403):
            raise ExportError(
                "auth_rejected",
                f"O Superlógica recusou as credenciais (HTTP {status}).",
            )
        if status == 429 or status >= 500:
            raise ExportError(
                "erp_unavailable",
                f"O Superlógica não conseguiu processar agora (HTTP {status}). "
                "O pedido pode ou não ter sido aceito.",
                retryable=True,
                outcome_unknown=True,
            )
        if not response.ok:
            raise ExportError(
                "erp_rejected",
                f"O Superlógica recusou {subject} (HTTP {status}).",
            )
        refusal = self._body_refusal(response)
        if refusal is not None:
            raise ExportError(
                "erp_rejected",
                f"O Superlógica recusou {subject}: {refusal}"
                if refusal
                else f"O Superlógica recusou {subject}.",
            )
        return response

    @staticmethod
    def _body_refusal(response: requests.Response) -> str | None:
        """`msg` da recusa quando o corpo traz `status` diferente de 2xx; senão None."""
        try:
            data = response.json()
        except ValueError:
            return None
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict) or "status" not in item:
                continue
            if not str(item.get("status", "")).strip().startswith("2"):
                return str(item.get("msg") or "").strip()[:300]
        return None

    @staticmethod
    def _read_id(
        response: requests.Response, keys: tuple[str, ...], what: str
    ) -> str:
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            data = data["data"]
        if isinstance(data, list) and data:
            data = data[0]
        # Resposta real (2026-12-02): [{"status": "200", "msg": "Sucesso.",
        # "data": {"id_despesa_des": ..., "id_parcela_pdes": ...}}].
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            data = data["data"]
        if isinstance(data, dict):
            for key in keys:
                value = data.get(key)
                if value not in (None, ""):
                    return str(value)
        # Aceito, mas sem id legível: não dá para marcar como enviado com segurança.
        raise ExportError(
            "unexpected_response",
            f"O Superlógica respondeu, mas não foi possível ler o id {what}.",
            retryable=True,
            outcome_unknown=True,
        )
