import { useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { Alert } from '../../../shared/components'
import { validationDrawerPath } from '../../../shared/utils'
import { DocumentCompareDialog, PAYMENTS_PATH, useDocumentPaymentMatch, type PaymentProcess } from '../../payments'
import { useProcessPipelineQuery } from '../hooks/useProcessPipelineQuery'
import { processKeys } from '../hooks/queryKeys'
import { ProcessBreakdown } from './ProcessBreakdown'
import { IngestionLogsModal } from './IngestionLogsModal'
import { ValidationDrawer } from './ValidationDrawer'

/** A nota e os boletos do match lado a lado, como em Pagamentos. */
function PaymentMatchDialog({
    documentId,
    match,
    onClose,
}: {
    documentId: string
    match: PaymentProcess
    onClose: () => void
}) {
    const navigate = useNavigate()
    return (
        <DocumentCompareDialog
            invoice={match.invoice}
            boletos={match.boletos}
            initialBoletoId={match.boletos.some((b) => b.id === documentId) ? documentId : undefined}
            // Corrigir a nota ou o boleto do par abre o drawer desta mesma tela.
            onOpenValidation={(id) => navigate(validationDrawerPath(id))}
            onClose={onClose}
            footer={
                <Link
                    to={PAYMENTS_PATH}
                    className="rounded-md border border-zinc-300 px-3 py-1.5 text-sm font-medium text-zinc-700 hover:bg-zinc-100"
                >
                    {match.status === 'PENDING' ? 'Confirmar em Pagamentos' : 'Abrir em Pagamentos'}
                </Link>
            }
        />
    )
}

type OpenPanel = 'logs' | 'validation' | 'match' | null

/** Conteúdo expandido de uma linha da tabela: busca o pipeline do processo e o match
 * de pagamento e mostra as 5 caixas (Em fila → Ingestão → Validação → Classificação →
 * Match de pagamento). */
export function ProcessRowDetail({ documentId }: { documentId: string }) {
    const queryClient = useQueryClient()
    const { data, loading, error } = useProcessPipelineQuery(documentId)
    const match = useDocumentPaymentMatch(documentId)
    const [open, setOpen] = useState<OpenPanel>(null)

    const refreshProcesses = () => queryClient.invalidateQueries({ queryKey: processKeys.all })
    const handleValidated = async () => {
        setOpen(null)
        await refreshProcesses()
    }

    return (
        <div className="space-y-3 bg-zinc-50 px-4 py-4">
            {error ? <Alert tone="error">{error}</Alert> : null}
            {loading && !data ? <Alert>Carregando etapas do processo...</Alert> : null}
            {data ? (
                <ProcessBreakdown
                    pipeline={data}
                    match={match}
                    onOpenLogs={() => setOpen('logs')}
                    onOpenValidation={() => setOpen('validation')}
                    onOpenMatch={() => setOpen('match')}
                />
            ) : null}

            {open === 'logs' && data ? <IngestionLogsModal pipeline={data} onClose={() => setOpen(null)} /> : null}
            {open === 'match' && match ? (
                <PaymentMatchDialog documentId={documentId} match={match} onClose={() => setOpen(null)} />
            ) : null}
            {open === 'validation' ? (
                <ValidationDrawer
                    documentId={documentId}
                    onClose={() => setOpen(null)}
                    onValidated={handleValidated}
                    onCorrected={refreshProcesses}
                />
            ) : null}
        </div>
    )
}
