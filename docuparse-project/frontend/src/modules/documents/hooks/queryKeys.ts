import type { DocumentListParams } from '../types'

export const documentKeys = {
    all: ['documents'] as const,
    list: (params: DocumentListParams) => [...documentKeys.all, 'list', params] as const,
    count: (statusCsv?: string) => [...documentKeys.all, 'count', statusCsv] as const,
    detail: (id: string) => [...documentKeys.all, 'detail', id] as const,
    fieldVersions: (id: string) => [...documentKeys.detail(id), 'field-versions'] as const,
}

export const classificationKeys = {
    all: ['classification'] as const,
    condominiums: () => [...classificationKeys.all, 'condominiums'] as const,
    suggestions: (documentId: string) => [...classificationKeys.all, 'suggestions', documentId] as const,
    accounts: (condominiumId: string) => [...classificationKeys.all, 'accounts', condominiumId] as const,
}

export const erpKeys = {
    all: ['erp'] as const,
    detail: (documentId: string) => [...erpKeys.all, 'detail', documentId] as const,
    check: (documentId: string) => [...erpKeys.all, 'check', documentId] as const,
}
