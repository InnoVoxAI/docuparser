import { X } from 'lucide-react'
import { humanizeFieldName } from '../utils'
import type { FieldRow } from '../types'

/** Campos curtos (datas, códigos, números de documento) ocupam 1 das 3
 * colunas em telas largas — vários cabem lado a lado. Campos médios (nomes,
 * e-mails) ocupam 2. Valores longos (endereços, chaves de acesso) tomam a
 * linha inteira. */
function spanClassFor(value: string): string {
    const length = value.trim().length
    if (length > 40) return 'col-span-full'
    if (length > 14) return 'lg:col-span-2'
    return ''
}

/** Um campo extraído na grade da tela de Validação: rótulo legível (não a
 * chave técnica) acima de um valor editável, com um "x" pra remover o campo.
 * `error` destaca o campo que a conferência do Superlógica apontou. */
export function ExtractedFieldCell({
    row,
    onChangeValue,
    onRemove,
    error = '',
}: {
    row: FieldRow
    onChangeValue: (value: string) => void
    onRemove: () => void
    error?: string
}) {
    const label = humanizeFieldName(row.name)
    const errorId = `field-error-${row.name}`
    return (
        <div className={spanClassFor(row.value)}>
            {/* min-h reserva espaço pra 2 linhas — sem isso, um rótulo longo numa
            célula da mesma linha empurra só o próprio input pra baixo,
            desalinhando com os campos vizinhos de rótulo curto. items-end
            cola o texto no input em vez de deixar o vão sobrar entre eles. */}
            <div className="mb-1 flex min-h-8 items-end">
                <span
                    className={`text-xs font-semibold uppercase tracking-wide ${error ? 'text-red-700' : 'text-zinc-500'}`}
                >
                    {label}
                </span>
            </div>
            <div className="relative">
                <input
                    value={row.value}
                    onChange={(event) => onChangeValue(event.target.value)}
                    className={`input pr-8 ${error ? 'border-red-400 bg-red-50' : ''}`}
                    aria-label={label}
                    aria-invalid={error ? true : undefined}
                    aria-describedby={error ? errorId : undefined}
                />
                <button
                    type="button"
                    onClick={onRemove}
                    aria-label={`Remover campo ${label}`}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-700"
                >
                    <X size={14} aria-hidden="true" />
                </button>
            </div>
            {error ? (
                <p id={errorId} className="mt-1 text-xs text-red-700">
                    {error}
                </p>
            ) : null}
        </div>
    )
}
