"""O escritor só faz a escrita permitida, nunca reenvia sozinho e nunca vaza segredo."""

from __future__ import annotations

import logging

import pytest
import requests

from erp_export.errors import ExportError
from erp_export.writer import ALLOWED_WRITES, SuperlogicaWriter, WriteNotAllowed

from .helpers import FakeResponse, FakeSession

APP_TOKEN = "app-token-secreto"
ACCESS_TOKEN = "access-token-secreto"
BODY = {"campo": "valor-do-corpo-secreto"}


def writer(session: FakeSession) -> SuperlogicaWriter:
    return SuperlogicaWriter(
        APP_TOKEN, ACCESS_TOKEN, "https://sandbox.erp.test/v2/condor", session=session
    )


def test_only_the_expense_and_its_attachments_can_be_written():
    assert ALLOWED_WRITES == frozenset(
        {("POST", "despesas"), ("POST", "arquivos"), ("POST", "despesas/anexar")}
    )


@pytest.mark.parametrize(
    "path", ["fornecedores", "condominios/get", "despesas/cancelar", ""]
)
def test_any_other_path_is_refused_before_touching_the_network(path):
    session = FakeSession()
    with pytest.raises(WriteNotAllowed):
        writer(session).post(path, BODY)
    assert session.calls == []


def test_successful_post_returns_the_expense_id():
    session = FakeSession({("POST", "despesas"): [{"id_despesa_des": "9001"}]})
    result = writer(session).post("despesas", BODY)
    assert result.external_id == "9001"
    assert session.methods() == ["POST"]
    assert session.calls[0]["data"] == BODY
    assert "json" not in session.calls[0]


def test_id_is_found_inside_a_data_envelope():
    session = FakeSession({("POST", "despesas"): {"data": [{"id_despesa_des": 55}]}})
    assert writer(session).post("despesas", BODY).external_id == "55"


def test_success_without_a_readable_id_is_retryable_and_flagged_unknown():
    session = FakeSession({("POST", "despesas"): FakeResponse(200, {"ok": True})})
    with pytest.raises(ExportError) as raised:
        writer(session).post("despesas", BODY)
    assert raised.value.code == "unexpected_response"
    assert raised.value.outcome_unknown is True
    assert raised.value.retryable is True


@pytest.mark.parametrize("status", [401, 403])
def test_auth_rejection_is_not_retryable(status):
    session = FakeSession({("POST", "despesas"): FakeResponse(status, {})})
    with pytest.raises(ExportError) as raised:
        writer(session).post("despesas", BODY)
    assert raised.value.code == "auth_rejected"
    assert raised.value.retryable is False


@pytest.mark.parametrize("status", [400, 404, 422])
def test_validation_rejection_is_not_retryable_and_the_outcome_is_known(status):
    session = FakeSession({("POST", "despesas"): FakeResponse(status, {"x": 1})})
    with pytest.raises(ExportError) as raised:
        writer(session).post("despesas", BODY)
    assert raised.value.code == "erp_rejected"
    assert raised.value.retryable is False
    assert raised.value.outcome_unknown is False


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_server_trouble_is_retryable_with_unknown_outcome(status):
    session = FakeSession({("POST", "despesas"): FakeResponse(status, {})})
    with pytest.raises(ExportError) as raised:
        writer(session).post("despesas", BODY)
    assert raised.value.retryable is True
    assert raised.value.outcome_unknown is True


def test_network_failure_is_retryable_with_unknown_outcome():
    session = FakeSession(
        {("POST", "despesas"): requests.ConnectTimeout("tempo esgotado")}
    )
    with pytest.raises(ExportError) as raised:
        writer(session).post("despesas", BODY)
    assert raised.value.code == "network_error"
    assert raised.value.retryable is True
    assert raised.value.outcome_unknown is True


def test_a_failed_post_is_never_repeated_by_the_writer():
    session = FakeSession({("POST", "despesas"): FakeResponse(503, {})})
    with pytest.raises(ExportError):
        writer(session).post("despesas", BODY)
    assert len(session.posts()) == 1


def test_default_session_has_no_retrying_adapter():
    # Sem sessão injetada, o POST também não pode ser reenviado pela biblioteca.
    real = SuperlogicaWriter("a", "b", "https://sandbox.erp.test/v2/condor")
    adapter = real._session.get_adapter("https://sandbox.erp.test")
    assert adapter.max_retries.total == 0


def test_neither_logs_nor_errors_expose_tokens_or_body(caplog):
    caplog.set_level(logging.DEBUG)
    cases = [
        FakeResponse(200, [{"id_despesa_des": "1"}]),
        FakeResponse(422, {"detalhe": BODY["campo"]}),
        FakeResponse(503, {"detalhe": BODY["campo"]}),
        FakeResponse(401, {}),
        requests.ConnectionError(f"falha com {ACCESS_TOKEN} e {BODY['campo']}"),
    ]
    messages = []
    for case in cases:
        session = FakeSession({("POST", "despesas"): case})
        try:
            writer(session).post("despesas", BODY)
        except ExportError as error:
            messages.append(str(error))
    everything = "\n".join([caplog.text, *messages])
    for secret in (APP_TOKEN, ACCESS_TOKEN, BODY["campo"]):
        assert secret not in everything


def test_tokens_travel_only_in_headers_never_in_the_url_or_body():
    session = FakeSession({("POST", "despesas"): [{"id_despesa_des": "1"}]})
    writer(session).post("despesas", BODY)
    assert session.headers["app_token"] == APP_TOKEN
    assert session.headers["access_token"] == ACCESS_TOKEN
    call = session.calls[0]
    assert APP_TOKEN not in call["url"] and ACCESS_TOKEN not in call["url"]
    assert APP_TOKEN not in str(call["data"])


def test_the_conftest_blocks_any_real_http_call():
    real = requests.Session()
    with pytest.raises(AssertionError, match="bloqueada"):
        real.get("https://api.superlogica.net/v2/condor/despesas")


def test_a_refusal_inside_a_2xx_body_is_a_known_rejection():
    # Formato real do Superlógica (2026-12-02): HTTP 206 com status 500 no corpo.
    refusal = [{"status": "500", "msg": "Erro: Nenhuma parcela enviada."}]
    session = FakeSession({("POST", "despesas"): FakeResponse(206, refusal)})
    with pytest.raises(ExportError) as raised:
        writer(session).post("despesas", BODY)
    assert raised.value.code == "erp_rejected"
    assert raised.value.retryable is False
    assert raised.value.outcome_unknown is False
    assert "Nenhuma parcela enviada" in raised.value.message



def test_reads_the_id_from_the_real_success_reply():
    # Formato real do Superlógica (2026-12-02), com valores fictícios.
    reply = [
        {
            "status": "200",
            "msg": "Sucesso.",
            "data": {"id_despesa_des": "351", "id_parcela_pdes": "368"},
        }
    ]
    session = FakeSession({("POST", "despesas"): FakeResponse(200, reply)})
    assert writer(session).post("despesas", BODY).external_id == "351"


def test_upload_sends_the_pdf_as_an_expense_attachment_and_returns_its_id():
    # Resposta da documentação de "Salvar novo arquivo".
    session = FakeSession(
        {("POST", "arquivos"): [{"status": "200", "data": {"id_arquivo_arq": "184291"}}]}
    )
    file_id = writer(session).upload_file(
        "nota.pdf", b"%PDF-1.4", "application/pdf", responsible_id="321"
    )
    assert file_id == "184291"
    call = session.calls[0]
    assert call["data"] == {"FL_TIPO_ARQ": "9", "ID_RESPONSAVEL_ARQ": "321"}
    assert call["files"] == {"ARQUIVO": ("nota.pdf", b"%PDF-1.4", "application/pdf")}


def test_attach_links_every_file_to_the_expense_in_one_call():
    session = FakeSession({("POST", "anexar"): [{"status": "200", "msg": "ok"}]})
    writer(session).attach_files("51389", ["184291", "184292"])
    assert len(session.calls) == 1
    assert session.calls[0]["url"].endswith("/despesas/anexar")
    assert session.calls[0]["params"] == {
        "ID_DESPESA_DES": "51389",
        "ARQUIVOS[0][ID_ARQUIVO_ARQ]": "184291",
        "ARQUIVOS[1][ID_ARQUIVO_ARQ]": "184292",
    }


def test_a_refused_upload_names_the_file_not_the_expense():
    session = FakeSession(
        {("POST", "arquivos"): FakeResponse(206, [{"status": "500", "msg": "Tipo inválido"}])}
    )
    with pytest.raises(ExportError) as raised:
        writer(session).upload_file(
            "nota.pdf", b"x", "application/pdf", responsible_id="1"
        )
    assert raised.value.code == "erp_rejected"
    assert "arquivo" in raised.value.message
    assert "Tipo inválido" in raised.value.message
