---
title: Superlógica escrita de despesa - spike pendente (2026-11-22)
type: note
permalink: docuparser/reference/superlogica-escrita-de-despesa-spike-pendente
tags:
- superlogica
- integracao
- escrita
- spike
---

Ticket 1 do épico "Escrita no Superlógica". Aberto em 2026-11-22 sem ambiente de teste.
**Em 2026-12-02 a despesa simples foi verificada ponta a ponta**: uma despesa fictícia foi
lançada pelo conector, reconciliada, recusada como duplicada e excluída. Sem dados de
cliente, tokens nem payload bruto nesta nota.

## Ambiente usado

Não existe licença de teste separada. Os tokens são os mesmos de antes, na licença de
produção do cliente (`api.superlogica.net`). Em 2026-12-02 a listagem de condomínios passou a
devolver um único condomínio, combinado com o cliente como condomínio de teste. **Esse
recorte não limita o token**: ele ainda lê fornecedores de toda a carteira e despesas de
outros condomínios (por exemplo, 2.000+ fornecedores). Por isso a trava é do lado do
DocuParser: `sandbox` no host de produção exige `SUPERLOGICA_SANDBOX_HOSTS` e
`SUPERLOGICA_SANDBOX_CONDOMINIUMS`, e o conector recusa qualquer outro condomínio.

## Verificado (2026-12-02)

- **Fonte do contrato:** a documentação pública (Postman) abre num navegador de verdade em
  apicondominios.superlogica.com. A coleção é servida em
  `/api/collections/6927989/S1TR5KkC`; as rotas de despesa ficam em "Despesas".
- **Criar despesa:** `POST /v2/condor/despesas`, formulário
  (`x-www-form-urlencoded`), nomes em maiúsculas, listas `CAMPO[0][SUBCAMPO]`, datas
  `MM/DD/AAAA`. Obrigatórios: `ID_CONDOMINIO_COND`, `ST_NOME_CON`, `ID_CONTATO_CON`,
  `DT_VENCIMENTOPRIMEIRAPARCELA`, `ID_FORMA_PAG` (0 boleto), `APROPRIACAO[n][ST_CONTA_CONT]`
  e `[ST_DESCRICAO_CONT]`; valor em `APROPRIACAO[n][VL_VALOR_PDES]`. Mapeamento em
  `erp_export/payload.py`.
- **Resposta de sucesso:** HTTP 200,
  `[{"status": "200", "msg": "Sucesso.", "data": {"id_despesa_des", "id_parcela_pdes", ...}}]`.
- **Recusa:** HTTP **2xx** (206) com `status: "500"` e `msg` no corpo. O escritor trata
  como recusa definitiva e mostra o `msg` ao analista.
- **Excluir:** `PUT /v2/condor/despesas/delete` com `ID_PARCELA_PDES` (id da parcela, não
  da despesa). Resposta `Despesa excluída.` Não está no escritor do app (só no roteiro).
- **Fornecedor:** `GET fornecedores` (ou `fornecedores/index`) com `pesquisa=<CNPJ>`; id em
  `id_contato_con`, nome em `st_nome_con`, CNPJ ou CPF em `st_cpf_con` (ou
  `st_cpfcnpjrecebedor_con`, que pode trazer outro recebedor). `st_cgc_con` vem vazio.
- **Leitura de despesas:** uma linha por parcela. Datas vêm `MM/DD/AAAA 00:00:00` (mês
  primeiro; esta nota dizia dd/mm, estava errado). O valor está em `vl_valor_pdes`;
  **`apropriacao[].vl_valor_apro` é a fração da conta (1.0 = 100%), não valor**.
  `dtInicio`/`dtFim` aceitam ISO e `MM/DD/AAAA`.
- **Ponta a ponta:** conector em `sandbox`, uma despesa de R$ 1,23 aceita; a resposta foi
  tratada como perdida (o id estava em `data`), a nova tentativa achou a despesa e marcou
  como enviada sem segundo POST; um envio novo do mesmo documento foi recusado como
  `duplicate_in_erp`; a despesa foi excluída e a leitura confirmou.

## Bugs que o spike achou (corrigidos em `erp_export`)

- A consulta de duplicidade lia a data dia primeiro, somava `vl_valor_apro` como valor e
  conferia só o primeiro campo de CNPJ preenchido: **nunca acharia uma despesa real**, e a
  reconciliação de resposta perdida lançaria a despesa duas vezes.
- Os nomes de fornecedor (`id_fornecedor_for`, `st_cnpj_for`...) não existiam: todo envio
  daria `supplier_not_found`.
- O escritor mandava JSON com campos inventados e tratava qualquer 2xx como sucesso.
- O escritor não achava o id dentro de `data`.
- Os testes repetiam os mesmos erros (datas dia primeiro, fração como valor), por isso
  passavam.

## Verificado em 2026-12-03

- **Várias parcelas** (`NM_PARCELAS` + `DESPESA_PARCELA[n][...]`): aceita, com as duas parcelas
  conferidas na leitura (valor e vencimento), reconciliação e recusa de duplicada funcionando.
- **Excluir despesa parcelada:** `despesas/delete` apaga uma parcela por chamada.
- **Anexo, em dois passos:** `POST arquivos/` multipart (`ARQUIVO`, `FL_TIPO_ARQ`,
  `ID_RESPONSAVEL_ARQ`) devolve `id_arquivo_arq`; depois `POST despesas/anexar` com
  `ID_DESPESA_DES` e `ARQUIVOS[0][ID_ARQUIVO_ARQ]` na query string. O arquivo ficou ligado às
  duas parcelas. Testado só por roteiro, o conector ainda não anexa.
- O teste usou `FL_TIPO_ARQ` 9. Não há rota para excluir arquivo, então o PDF fictício pode
  continuar na licença.

## Ainda pendente

- [x] Anexo do PDF no conector (2026-12-12): a nota e os boletos do processo vão anexados à
  despesa. Falta rodar contra o Superlógica de teste. Ver
  [[Despesa no Superlógica pelo processo de pagamento]].
- [ ] Limite de taxa e permissão de escrita de um token restrito de verdade.
- [ ] Trocar `CONTRACT_VERIFIED` para `True` em commit próprio (parcelas já verificadas).
- [ ] A importação (`erp_import/sources/superlogica.py`) tem os mesmos dois erros de
  leitura: data `%d/%m/%Y` e `vl_valor_apro` como valor. Corrigir exige reimportar.

## Roteiro repetível

Com o tenant de teste em `sandbox`, URL de produção, as duas variáveis listando só o
condomínio de teste e dry-run ligado: aprovar e confirmar um documento fictício, conferir o
resumo, desligar o dry-run e enviar um. Conferir pela leitura de despesas, testar a
reconciliação com um escritor que falhe se for chamado, e excluir pela rota `despesas/delete`
com o id da parcela.

## Relations

- relates_to [[docuparser/reference/superlogica-api-condominios-fatos-verificados]]
- relates_to [[docuparser/decisions/escrita-no-superlogica-conector-com-travas]]
