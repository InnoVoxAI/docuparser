import { api } from '../../../shared/lib/http'
import { approvalSettingsSchema, type ApprovalSettings } from '../schemas/approvalSettingsSchema'

export async function fetchApprovalSettings(): Promise<ApprovalSettings> {
    const response = await api.get<unknown>('/settings/approval')
    return approvalSettingsSchema.parse(response.data)
}

export async function updateApprovalSettings(
    changes: Partial<Pick<ApprovalSettings, 'auto_approve_documents' | 'auto_approve_payments'>>,
): Promise<ApprovalSettings> {
    const response = await api.patch<unknown>('/settings/approval', changes)
    return approvalSettingsSchema.parse(response.data)
}
