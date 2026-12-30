"""Contrato de escrita da despesa no Superlógica.

Fonte: a documentação pública da API (coleção Postman em apicondominios.superlogica.com,
"Despesas > Cadastrar nova despesa" e "Cadastrar nova despesa parcelada"), lida em
2026-12-02. O que ela fixa e este módulo segue:

- `POST /v2/condor/despesas`, corpo `application/x-www-form-urlencoded`, nomes em
  maiúsculas, listas na notação `CAMPO[0][SUBCAMPO]`, datas `MM/DD/AAAA`.
- Obrigatórios: `ID_CONDOMINIO_COND`, `ST_NOME_CON` e `ID_CONTATO_CON` (fornecedor, de
  `fornecedores/index`), `DT_VENCIMENTOPRIMEIRAPARCELA`, `ID_FORMA_PAG` e a apropriação
  `APROPRIACAO[n][ST_CONTA_CONT]` + `[ST_DESCRICAO_CONT]`, com o valor em
  `APROPRIACAO[n][VL_VALOR_PDES]`.
- Mais de uma parcela: `NM_PARCELAS` e `DESPESA_PARCELA[n][DT_VENCIMENTO_PDES]`,
  `[VL_VALOR_PDES]`, `[ST_NOMERECEBEDOR_FAV]`, `[ID_FAVORECIDO_CON]`.

As tentativas anteriores (JSON, `DT_VENCIMENTO_PDES` no topo, lista `PARCELAS`) foram
todas recusadas com "Data do vencimento: Este campo não pode ser vazio".

`CONTRACT_VERIFIED` continua `False` até uma despesa de teste ser aceita, conferida no
ERP e excluída, inclusive o caminho com várias parcelas. Enquanto for `False`, a
política (`policy.py`) recusa o modo `live`.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import NamedTuple

from erp_export.draft import ExpenseDraft

CONTRACT_VERIFIED = False

# Endpoints de escrita que o conector pode chamar (ver writer.ALLOWED_WRITES).
EXPENSE_PATH = "despesas"

# Comprovantes da despesa, em dois passos (documentação "Documentos e Arquivos > Salvar
# novo arquivo" e "Despesas > Anexar arquivos", conferida em 2026-12-12; caminho testado
# por roteiro em 2026-12-03): `POST arquivos/` multipart devolve `id_arquivo_arq`;
# `POST despesas/anexar` liga os arquivos à despesa pela query string. Os anexos se
# somam a cada chamada: anexar duas vezes duplica.
FILE_UPLOAD_PATH = "arquivos"
ATTACH_PATH = "despesas/anexar"
FILE_FIELD = "ARQUIVO"
FILE_TYPE_KEY = "FL_TIPO_ARQ"
# 9 = "Despesas anexo".
FILE_TYPE_EXPENSE = "9"
# "ID do contato responsável por este arquivo": o fornecedor da despesa.
FILE_RESPONSIBLE_KEY = "ID_RESPONSAVEL_ARQ"
FILE_ID_KEY = "id_arquivo_arq"
ATTACH_EXPENSE_KEY = "ID_DESPESA_DES"
# Limite da API por arquivo.
MAX_FILE_BYTES = 15 * 1024 * 1024


def attach_query(expense_id: str, file_ids: list[str]) -> dict[str, str]:
    """Query string de `despesas/anexar`: `ARQUIVOS[n][ID_ARQUIVO_ARQ]`."""
    query = {ATTACH_EXPENSE_KEY: expense_id}
    for index, file_id in enumerate(file_ids):
        query[f"ARQUIVOS[{index}][ID_ARQUIVO_ARQ]"] = file_id
    return query

# Leitura de fornecedores, verificada com GET em 2026-12-02: `pesquisa` aceita o CNPJ
# ou CPF (com ou sem pontuação) e devolve o fornecedor. O fornecedor é um contato: o id
# é `id_contato_con` e o CNPJ ou CPF vem em `st_cpf_con` (o mesmo nome enganoso do
# condomínio) ou em `st_cpfcnpjrecebedor_con`. `st_cgc_con` veio sempre vazio.
SUPPLIER_LIST_PATH = "fornecedores"
SUPPLIER_SEARCH_PARAM = "pesquisa"
SUPPLIER_ID_KEY = "id_contato_con"
SUPPLIER_TAX_ID_KEYS = ("st_cpf_con", "st_cpfcnpjrecebedor_con")
SUPPLIER_NAME_KEY = "st_nome_con"


class Supplier(NamedTuple):
    """Fornecedor como está cadastrado no ERP."""

    id: str
    name: str

# Chave do condomínio no corpo do POST (conferida de novo pelo conector antes de enviar).
CONDOMINIUM_KEY = "ID_CONDOMINIO_COND"

# Forma de pagamento (documentação): 0 boleto, 1 cheque, 2 dinheiro, 8 transferência,
# 9 DOC/TED, 12 Pix... O documento capturado é um boleto ou uma nota paga por boleto.
PAYMENT_BOLETO = "0"
# Tipo do documento (documentação): 1 nota fiscal, 3 fatura, 6 outros...
DOC_TYPE_INVOICE = "1"
# Ação de impressão: 1 só registra (2 e 3 imprimem cheque/recibo).
PRINT_ONLY_REGISTER = "1"


def _us_date(value: date) -> str:
    """O Superlógica recebe a data como MM/DD/AAAA."""
    return value.strftime("%m/%d/%Y")


def _money(value: Decimal) -> str:
    return f"{value:.2f}"


def build_expense_body(draft: ExpenseDraft, supplier: Supplier) -> dict[str, str]:
    """Campos do formulário do POST de despesa (ver o contrato no topo do módulo)."""
    first_due = draft.installments[0].due_date
    body: dict[str, str] = {
        CONDOMINIUM_KEY: draft.condominium_external_id,
        "ST_NOME_CON": supplier.name,
        "ID_CONTATO_CON": supplier.id,
        "DT_VENCIMENTOPRIMEIRAPARCELA": _us_date(first_due),
        "ID_FORMA_PAG": PAYMENT_BOLETO,
        "FL_ACAO_IMPRESSAO": PRINT_ONLY_REGISTER,
        "DT_DESPESA_DES": _us_date(draft.issue_date or first_due),
        "ST_DOCUMENTO_DES": draft.document_number,
        "APROPRIACAO[0][ST_CONTA_CONT]": draft.account_code,
        "APROPRIACAO[0][ST_DESCRICAO_CONT]": f"{draft.account_code} {draft.account_name}",
        "APROPRIACAO[0][VL_VALOR_PDES]": _money(draft.amount),
        "APROPRIACAO[0][ST_COMPLEMENTO_APRO]": draft.description,
    }
    if draft.kind == "invoice":
        body["ID_TIPO_DOC"] = DOC_TYPE_INVOICE
    if len(draft.installments) > 1:
        # Despesa parcelada: cada parcela com vencimento, valor e favorecido.
        body["NM_PARCELAS"] = str(len(draft.installments))
        for index, installment in enumerate(draft.installments):
            prefix = f"DESPESA_PARCELA[{index}]"
            body[f"{prefix}[DT_VENCIMENTO_PDES]"] = _us_date(installment.due_date)
            body[f"{prefix}[VL_VALOR_PDES]"] = _money(installment.amount)
            body[f"{prefix}[ST_NOMERECEBEDOR_FAV]"] = supplier.name
            body[f"{prefix}[ID_FAVORECIDO_CON]"] = supplier.id
    return {key: value for key, value in body.items() if value not in ("", None)}
