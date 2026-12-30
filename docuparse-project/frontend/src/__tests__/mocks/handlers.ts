import { http, HttpResponse } from 'msw'

// Handlers MSW espelhando os endpoints existentes (ver
// docs/specs/008-frontend-ts-migration/contracts/frontend-types-and-test-surface.md).
// Estes são stubs iniciais (scaffolding). Cada teste pode sobrescrever um handler
// com server.use(...) para cenários específicos (ex.: 409 de conflito de versão).
//
// O frontend chama caminhos relativos (proxy do Vite): /api/ocr/*, /api/auth/*, /com/*.

const OCR = '/api/ocr'
const AUTH = '/api/auth'

interface DocLike {
    status?: string
    original_filename?: string
    document_type?: string
    channel?: string
    [key: string]: unknown
}

/**
 * Constrói o envelope paginado de `GET /documents` (feature 009) a partir de um
 * conjunto fixo, honrando `page`/`page_size`/`status` (CSV)/`search` da URL —
 * espelha o backend para os testes de paginação/busca server-side.
 */
export function paginatedDocuments(all: DocLike[], url: string) {
    const params = new URL(url).searchParams
    const page = Math.max(parseInt(params.get('page') ?? '1', 10) || 1, 1)
    const pageSize = Math.min(Math.max(parseInt(params.get('page_size') ?? '25', 10) || 25, 1), 25)
    const status = params.get('status')
    const search = (params.get('search') ?? '').trim().toLowerCase()

    let filtered = all
    if (status) {
        const statuses = status
            .split(',')
            .map((s) => s.trim())
            .filter(Boolean)
        filtered = filtered.filter((d) => statuses.includes(String(d.status)))
    }
    if (search) {
        filtered = filtered.filter((d) =>
            [d.original_filename, d.status, d.document_type, d.channel].some((v) =>
                String(v ?? '')
                    .toLowerCase()
                    .includes(search),
            ),
        )
    }
    const count = filtered.length
    const total_pages = count ? Math.ceil(count / pageSize) : 0
    const start = (page - 1) * pageSize
    return {
        results: filtered.slice(start, start + pageSize),
        count,
        page,
        page_size: pageSize,
        total_pages,
    }
}

export const handlers = [
    // --- Auth ---
    http.post(`${AUTH}/login`, async () => {
        return HttpResponse.json({
            access: 'test-access',
            refresh: 'test-refresh',
            user: {
                id: 'u1',
                name: 'Operador',
                email: 'op@docuparse.local',
                permissions: ['inbox.view', 'documents.validate'],
            },
        })
    }),
    http.get(`${AUTH}/me`, () => {
        return HttpResponse.json({
            id: 'u1',
            name: 'Operador',
            email: 'op@docuparse.local',
            permissions: ['inbox.view', 'documents.validate'],
        })
    }),
    http.post(`${AUTH}/logout`, () => new HttpResponse(null, { status: 204 })),

    // --- Documentos ---
    http.get(`${OCR}/documents`, ({ request }) => HttpResponse.json(paginatedDocuments([], request.url))),
    http.get(`${OCR}/schema-configs`, () => HttpResponse.json([])),
    http.get(`${OCR}/settings/approval`, () =>
        HttpResponse.json({ auto_approve_documents: false, auto_approve_payments: false, min_confidence: 0.9 }),
    ),
    http.get(`${OCR}/layout-configs`, () => HttpResponse.json([])),
    http.get(`${OCR}/documents/:id`, ({ params }) =>
        HttpResponse.json({
            id: params.id,
            status: 'EXTRACTION_COMPLETED',
            channel: 'manual',
            original_filename: 'doc.pdf',
            content_type: 'application/pdf',
            extraction_result: {
                schema_id: 's',
                schema_version: 'v1',
                fields: {},
                confidence: 0.9,
                requires_human_validation: true,
            },
            active_field_version_number: 1,
        }),
    ),

    // --- Campos / versões (feature 007) ---
    http.put(`${OCR}/documents/:id/fields`, () =>
        HttpResponse.json(
            {
                version_number: 2,
                source_type: 'MANUAL_EDIT',
                is_active: true,
                previous_version_number: 1,
                created_at: new Date().toISOString(),
                created_by: 'op@docuparse.local',
                fields: {},
            },
            { status: 201 },
        ),
    ),
    http.get(`${OCR}/documents/:id/field-versions`, () =>
        HttpResponse.json({ results: [], count: 0, active_version_number: 1 }),
    ),

    // --- Visão Geral de Processos ---
    http.get(`${OCR}/processes`, ({ request }) => {
        const params = new URL(request.url).searchParams
        const page = Math.max(parseInt(params.get('page') ?? '1', 10) || 1, 1)
        const pageSize = Math.min(Math.max(parseInt(params.get('page_size') ?? '25', 10) || 25, 1), 25)
        return HttpResponse.json({ results: [], count: 0, page, page_size: pageSize, total_pages: 0 })
    }),
    http.get(`${OCR}/processes/stats`, () =>
        HttpResponse.json({
            total: 0,
            by_status: { em_fila: 0, aguardando_validacao: 0, aguardando_classificacao: 0, erro: 0 },
            by_stage: {},
            errors: { documents_with_error: 0, by_step: {}, by_type: {} },
            validation: { approved: 0, rejected: 0 },
            volume: { last_24h: 0, last_7d: 0, last_30d: 0 },
            avg_duration_ms: {},
            manual_retries: 0,
        }),
    ),
    // Arquivo original (pré-visualização): um PDF mínimo, para as telas que o mostram.
    http.get(
        `${OCR}/documents/:id/file`,
        () =>
            new HttpResponse(new Uint8Array([0x25, 0x50, 0x44, 0x46]), {
                headers: { 'Content-Type': 'application/pdf' },
            }),
    ),
    http.get(`${OCR}/documents/:id/pipeline`, ({ params }) =>
        HttpResponse.json({
            document_id: params.id,
            original_filename: 'doc.pdf',
            steps: [
                { key: 'register', label: 'Registro', status: 'OK', retryable: false, executions: [] },
                { key: 'ocr', label: 'OCR', status: 'PENDING', retryable: true, executions: [] },
                { key: 'extraction', label: 'Extração', status: 'PENDING', retryable: true, executions: [] },
                {
                    key: 'validation_decision',
                    label: 'Validação',
                    status: 'PENDING',
                    retryable: false,
                    executions: [],
                },
                {
                    key: 'classification',
                    label: 'Classificação',
                    status: 'PENDING',
                    retryable: false,
                    executions: [],
                },
            ],
        }),
    ),

    // --- Plano de contas / condomínios: por padrão o tenant não cadastrou nenhum ---
    http.get(`${OCR}/condominiums`, () => HttpResponse.json([])),
    http.get(`${OCR}/condominiums/:id/ledger-accounts`, () => HttpResponse.json([])),

    http.get(`${OCR}/documents/:id/account-suggestions`, () => HttpResponse.json({ supplier_known: false, items: [] })),

    // --- Lançamento no ERP: por padrão o documento não tem nada a lançar ---
    http.get(`${OCR}/documents/:id/erp`, () =>
        HttpResponse.json({
            state: 'none',
            mode: 'disabled',
            dry_run: true,
            confirmation_required: false,
            summary: null,
            errors: [],
            reason: '',
            code: '',
            attempts: 0,
            max_attempts: 5,
            retryable: false,
            exhausted: false,
            can_retry: false,
            next_retry_at: null,
            external_id: '',
            can_confirm: false,
            can_send: false,
        }),
    ),

    // --- Conferência local contra o Superlógica: por padrão o documento não gera despesa ---
    http.get(`${OCR}/documents/:id/erp/check`, ({ params }) =>
        HttpResponse.json({
            document_id: String(params.id),
            kind: null,
            status: 'not_applicable',
            errors: [],
            summary: null,
            can_correct: true,
        }),
    ),

    // --- Importação do Superlógica: por padrão nada pendente ---
    http.get(`${OCR}/import/overview`, () =>
        HttpResponse.json({
            credentials_configured: false,
            latest_batch: null,
            pending_by_action: { new: 0, update: 0, deactivate: 0, conflict: 0 },
            pending_by_entity: { condominium: 0, chart: 0, account: 0 },
        }),
    ),

    // --- Pagamentos: por padrão nenhum agrupamento de nota e boletos ---
    http.get(`${OCR}/payment-processes`, () =>
        HttpResponse.json({ results: [], count: 0, page: 1, page_size: 10, total_pages: 0 }),
    ),

    http.get(`${OCR}/payment-candidates`, () =>
        HttpResponse.json({ results: [], count: 0, page: 1, page_size: 10, total_pages: 0 }),
    ),

    // --- Validação / classificação ---
    http.post(`${OCR}/classify-text`, () => HttpResponse.json({ schema_id: null })),
    http.post(`${OCR}/documents/:id/validate`, () =>
        HttpResponse.json({ id: 'v1', decision: 'approved' }, { status: 201 }),
    ),
]
