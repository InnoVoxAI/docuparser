import { Alert } from '../../../shared/components'
import { describeErpCheckIssue } from '../../../shared/utils'
import {
    awaitsPaymentProcess,
    documentIssues,
    fieldsOnScreen,
    isOnOtherDocument,
    showsBackendDetail,
} from '../erpCheck'
import type { ErpCheck, ErpIssue } from '../schemas/erp'
import { humanizeFieldName } from '../utils'

function IssueItem({ issue, documentId, fieldNames }: { issue: ErpIssue; documentId: string; fieldNames: string[] }) {
    const elsewhere = isOnOtherDocument(issue, documentId)
    const missingOnScreen =
        issue.fix === 'fields' &&
        !elsewhere &&
        issue.fields.length > 0 &&
        fieldsOnScreen(issue, fieldNames).length === 0
    return (
        <li>
            {describeErpCheckIssue(issue)}
            {elsewhere ? ' O problema está no boleto ligado a esta nota: abra o boleto e corrija-o.' : null}
            {missingOnScreen ? (
                <span> Adicione o campo {issue.fields.map(humanizeFieldName).join(' ou ')}.</span>
            ) : null}
            {showsBackendDetail(issue, documentId) ? (
                <span className="block text-xs opacity-80">{issue.message}</span>
            ) : null}
        </li>
    )
}

/**
 * Resultado da conferência local contra o Superlógica na tela de Validação. Antes da
 * aprovação é um aviso; depois, é o que a caixa "Classificação" aponta. Passar aqui
 * não garante que o ERP aceite: fornecedor e duplicidade só ele confere.
 */
export function ErpCheckNotice({
    check,
    documentId,
    fieldNames,
    error,
}: {
    check: ErpCheck | null
    documentId: string
    fieldNames: string[]
    error: string
}) {
    if (error) return <Alert tone="warning">{error}</Alert>
    if (!check || check.status === 'not_applicable') return null
    const awaitingMatch = (
        <p className="mt-2 text-xs">
            A despesa vai ao Superlógica pelo processo de pagamento, com a nota e os boletos anexados, quando o match
            for confirmado em Pagamentos e todos os documentos estiverem aprovados.
        </p>
    )
    if (check.status === 'awaiting_payment') {
        return (
            <Alert tone="success" className="mb-0">
                Conferência local: os dados que o Superlógica exige estão preenchidos.
                {awaitingMatch}
            </Alert>
        )
    }
    if (check.status === 'compliant') {
        return (
            <Alert tone="success" className="mb-0">
                Conferência local: os dados que o Superlógica exige estão preenchidos. O fornecedor e a duplicidade só
                são conferidos no envio.
            </Alert>
        )
    }
    return (
        <section aria-label="Pendências para o Superlógica">
            <Alert tone="error" className="mb-0">
                <strong>Pendências para enviar ao Superlógica:</strong>
                <ul className="mt-1 list-disc space-y-1 pl-5">
                    {documentIssues(check).map((issue) => (
                        <IssueItem
                            key={`${issue.code}-${issue.document_id}-${issue.fields.join()}`}
                            issue={issue}
                            documentId={documentId}
                            fieldNames={fieldNames}
                        />
                    ))}
                </ul>
                {awaitsPaymentProcess(check) ? awaitingMatch : null}
                {check.can_correct ? null : (
                    <p className="mt-2 text-xs">
                        O documento já foi rejeitado ou enviado ao ERP e não aceita mais correções aqui.
                    </p>
                )}
            </Alert>
        </section>
    )
}
