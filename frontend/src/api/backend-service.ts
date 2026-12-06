import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ========== 持久卷切换流程 ==========

export type CutoverReceipt = {
  receipt_id: string
  quarter: string
  source_path: string
  target_path: string
  source_sha256: string
  target_sha256: string
  row_counts: Record<string, number>
  status: string
  failure_reason: string
  previous_receipt_id: string
  issued_at: string
  confirmed_at: string
}

export async function listReceipts(quarter?: string): Promise<{ items: CutoverReceipt[] }> {
  const query = new URLSearchParams()
  if (quarter) query.set('quarter', quarter)
  const response = await request(`/api/cutover/receipts?${query.toString()}`)
  if (!response.ok) throw new Error('切换回执读取失败')
  return await response.json()
}

export async function getReceipt(receiptId: string): Promise<CutoverReceipt> {
  const response = await request(`/api/cutover/receipts/${encodeURIComponent(receiptId)}`)
  if (!response.ok) throw new Error('切换回执不存在')
  return await response.json()
}

export async function publishDisclosure(
  values: Record<string, string>,
  idempotencyKey: string,
): Promise<ActionResult & { created: boolean }> {
  const response = await request('/api/cutover/publish', {
    method: 'POST',
    body: JSON.stringify({ values, idempotency_key: idempotencyKey }),
  })
  return await response.json()
}

export async function addDisclosureFeedback(
  discloseId: number,
  content: string,
  idempotencyKey: string,
): Promise<{ ok: boolean; message: string; feedback: Record<string, unknown> }> {
  const response = await request(
    `/api/cutover/public-disclose/${discloseId}/feedback`,
    {
      method: 'POST',
      body: JSON.stringify({ content, idempotency_key: idempotencyKey }),
    },
  )
  return await response.json()
}

export async function requestArchive(
  summaryId: number,
  idempotencyKey: string,
): Promise<{ ok: boolean; message: string; request: Record<string, unknown> }> {
  const response = await request(`/api/cutover/data-summary/${summaryId}/archive`, {
    method: 'POST',
    body: JSON.stringify({ idempotency_key: idempotencyKey }),
  })
  return await response.json()
}

export async function confirmArchive(
  requestId: string,
): Promise<{ ok: boolean; message: string; request: Record<string, unknown> }> {
  const response = await request(
    `/api/cutover/archive-requests/${encodeURIComponent(requestId)}/confirm`,
    { method: 'POST', body: JSON.stringify({}) },
  )
  return await response.json()
}

export async function loadPairing(): Promise<{ items: Record<string, unknown>[] }> {
  const response = await request('/api/cutover/pairing')
  if (!response.ok) throw new Error('配对核查读取失败')
  return await response.json()
}

export async function loadSummaryPage(): Promise<{ items: Record<string, unknown>[] }> {
  const response = await request('/api/cutover/summary-page')
  if (!response.ok) throw new Error('数据汇总页读取失败')
  return await response.json()
}
