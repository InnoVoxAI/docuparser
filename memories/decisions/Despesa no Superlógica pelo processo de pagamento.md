---
title: Despesa no Superlógica pelo processo de pagamento
type: note
permalink: docuparser/decisions/despesa-no-superlogica-pelo-processo-de-pagamento
tags:
- superlogica
- erp
- pagamentos
- decisao
---

Decidido com o usuário em 2026-12-12 e implementado sobre `dev` (base 79cd151).

## O problema

O envio ao ERP era por documento: aprovar um documento (ou confirmar no painel do ERP dele)
lançava a despesa daquele documento. Mas no Superlógica não se envia documento: cria-se uma
**despesa** (fornecedor, conta, valor, parcelas com vencimento), e os PDFs são anexos
opcionais. Uma nota + os boletos que a pagam são **uma** despesa. Por documento, um boleto
aprovado ia sozinho e, quando a nota chegava, a despesa da nota esbarrava em
`duplicate_in_erp`; um boleto que chegava depois de a nota ter sido enviada nunca era lançado.

## Decisões do usuário

- **Aprovar só confere os campos.** Nada vai ao ERP documento a documento.
- **Confirmar o match envia.** Processo de pagamento confirmado + nota e todos os boletos
  aprovados = a despesa sai, sem outro clique (escolha do usuário entre "botão de envio no
  card" e "confirmar envia"). Se faltar aprovar algum documento, a aprovação que completa o
  processo é que envia.
- **Só processos de pagamento por enquanto.** Boleto sem nota (água, luz, taxas) e nota paga
  sem boleto (Pix) não vão ao ERP; ficam "Aguardando match". Desenhar esses casos depois.
- **Comprovantes anexados.** A nota e os boletos vão como anexo da despesa.

## Como ficou

- A despesa continua "da nota": a `ERPIntegrationAttempt`, a chave de idempotência e o status
  de ERP são os da nota; o boleto do processo segue o estado dela (`erp_states_for`,
  `erp_detail` com `invoice_id`, trava de correção junto com a nota). Sem migration e sem
  mudança de contrato de evento.
- `erp_flow.send_process_if_ready(process)`: chamada por `confirm_process` (inclusive na
  confirmação automática) e por `prepare_after_approval`. Só age sem tentativa (ou com uma
  `pending_confirmation` antiga); despesa com pendência fica `pending_confirmation`
  (estado `blocked`) e o analista envia pelo painel depois de corrigir.
- `POST /documents/:id/erp/confirm` (permissão `erp.send`) virou o envio manual da nota:
  depois de corrigir, de uma simulação ou de falha que pediu correção. Recusa boleto
  (`covered_by_invoice`), nota sem processo (`payment_process_missing`) e processo com
  documento não aprovado (`documents_pending`). Não há mais a confirmação obrigatória do
  `sandbox`/`live`: o match confirmado é a confirmação.
- `build_draft`: boleto nunca gera despesa própria (`payment_process_missing`, mas os campos
  dele continuam conferidos); nota sem processo confirmado dá `payment_process_missing` (era
  `due_date_missing`). A conferência (`erp_check`) devolve `awaiting_payment` quando só falta
  o match: a caixa Classificação mostra "Aguardando match", não pendência.
- `confirm_process` recusa incorporar boletos numa nota cuja despesa já foi
  (`invoice_already_sent`) e boleto lançado sozinho no fluxo antigo (`boleto_already_sent`).
- Exportação JSON do aprovado (`approved_export_enabled`) saiu do pedido de integração e
  roda na aprovação de todo documento (`export_approved_if_enabled`).
- Pagamentos: o card confirmado mostra "Superlógica: <estado>" (`erp_state` no serializer) e
  o aviso da confirmação diz se a despesa foi, espera aprovações ou tem pendências.

## Anexos

Contrato em `erp_export/payload.py` (documentação pública conferida em 2026-12-12):
`POST arquivos/` multipart com `ARQUIVO`, `FL_TIPO_ARQ=9` (Despesas anexo) e
`ID_RESPONSAVEL_ARQ` = id do fornecedor no ERP, devolve `id_arquivo_arq`; depois
`POST despesas/anexar?ID_DESPESA_DES=...&ARQUIVOS[n][ID_ARQUIVO_ARQ]=...`. Limite de 15 MB
por arquivo. Os anexos se somam: o conector grava `attachments` na tentativa assim que anexa
e não anexa de novo (inclusive na reconciliação de resposta perdida, que anexa uma vez).
Falha nos anexos **não** desfaz a despesa: ela fica enviada com `attachments.status`
`partial`/`failed` e o painel pede para anexar o que faltou direto no Superlógica.

## Pendente

- [ ] Verificar o caminho de anexo no conector contra o Superlógica de teste (só os
  endpoints foram testados por roteiro em 2026-12-03; `ID_RESPONSAVEL_ARQ` = fornecedor é
  escolha nossa, a documentação só diz "contato responsável").
- [ ] Reenviar anexos que falharam (hoje só aviso).
- [ ] Boleto sem nota e nota sem boleto (Pix).
- [ ] Documentos já aprovados antes desta mudança com tentativa `pending_confirmation` de
  boleto avulso continuam lá; o painel deles agora mostra "Aguardando match".

## Relations

- relates_to [[docuparser/decisions/escrita-no-superlogica-conector-com-travas]]
- relates_to [[docuparser/reference/superlogica-escrita-de-despesa-spike-pendente]]
- relates_to [[Caixa Match de pagamento na Visão Geral de Processos]]
