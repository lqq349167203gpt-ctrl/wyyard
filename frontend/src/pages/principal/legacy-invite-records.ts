import type { PaginatedResponse, PrincipalBreakdown, PrincipalBreakdownCustomer, PrincipalQuery, PrincipalResult, VisitRecord } from "@/lib/api"

export type InviteRecordRow = PrincipalBreakdownCustomer & {
  id: string
  customer_id: string
  referrer: string
  date?: string
  status?: string
  status_label?: string
}

const STATUSES = {
  cancelled: "已取消",
  arrived: "已到店",
  no_show: "未到店",
  scheduled: "待到店",
}
const COUNT_FIELDS = ["invite_count", "cancel_count", "no_show_count", "arrive_count"] as const
const NUMERIC_FIELDS = new Set(["deals", ...COUNT_FIELDS, "activity_count", "same_day_deals", "visit_interval"])
const collator = new Intl.Collator("zh-CN")

/** 本地旧后端仍按引流归属返回发起邀约，用账号可见的原始邀约恢复个人口径。 */
export function withLegacyPersonalInitiation(result: PrincipalResult, query: PrincipalQuery, name: string, visits: VisitRecord[]): PrincipalResult {
  const period = result.breakdown?.record_period
  const start = period?.from ?? query.date_from ?? ""
  const end = period?.to ?? query.date_to ?? new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(new Date())
  const records: NonNullable<NonNullable<PrincipalBreakdown["invite_inviters"]>[number]["records"]> = []
  for (const visit of visits) {
    const date = visit.created_at?.slice(0, 10)
    if (!date || date < start || date > end || visit.referrer_handler?.trim() !== name) continue
    const status = visit.cancelled ? "cancelled" : visit.arrived ? "arrived" : "no_show"
    const customer = visit.nickname || "未命名客户"
    records.push({ id: visit.id, date, visit_date: visit.visit_date, arrive_time: visit.visit_time,
      customer_id: visit.customer_id, name: customer, customer, identity: visit.member_type || "未配置",
      card_status: visit.card_status, card_status_tone: visit.card_status_tone, referrer: visit.referrer,
      arrive_inviter: name, status, status_label: STATUSES[status] })
  }
  const cancelled = records.filter(record => record.status === "cancelled")
  const people = new Set(records.map(record => record.customer_id)).size
  return {
    ...result,
    breakdown: { ...result.breakdown, invite_inviters: records.length
      ? [{ key: name, label: name, count: people, initiated_count: records.length, invite_count: records.length, records }]
      : [] },
    overview_metrics: result.overview_metrics && { ...result.overview_metrics, initiated_times: records.length,
      initiated_people: people, initiated_cancel_times: cancelled.length,
      initiated_cancel_people: new Set(cancelled.map(record => record.customer_id)).size },
  }
}

export function legacyInviteQuery(query: PrincipalQuery): PrincipalQuery {
  return {
    ...query,
    compact_overview: false,
    overview_detail: undefined,
    invite_view: undefined,
    arrival_view: undefined,
    detail_picks: undefined,
    detail_sort_by: undefined,
    detail_sort_order: undefined,
  }
}

/** 旧后端已授权并按日期返回两种记录。这里复用这些记录来做与新版一致的筛选及分页。 */
export function legacyInviteRows(
  breakdown: PrincipalBreakdown,
  query: PrincipalQuery,
  today = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(new Date()),
): InviteRecordRow[] {
  const picks = query.detail_picks ?? query.breakdown ?? []
  const selected = (prefix: string) => new Set(picks.filter(value => value.startsWith(prefix)).map(value => value.slice(prefix.length)))
  const inviters = selected("inviter:")
  const referrers = selected("traffic:")
  const customers = new Map<string, PrincipalBreakdownCustomer & { referrers: Set<string> }>()
  for (const group of breakdown.invite_traffic ?? breakdown.traffic ?? []) {
    if (referrers.size && !referrers.has(group.label)) continue
    for (const customer of group.customers ?? []) {
      if (!customer.id) continue
      const existing = customers.get(customer.id)
      if (existing) existing.referrers.add(group.label)
      else customers.set(customer.id, { ...customer, referrers: new Set([group.label]) })
    }
  }
  const initiated = query.invite_view === "initiated"
  const bookingRows = () => [...customers].flatMap(([id, { invite_visits, arrival_records, referrers: names, ...customer }]) =>
    (invite_visits ?? arrival_records ?? [])
      .filter(record => !inviters.size || inviters.has(record.arrive_inviter || "未配置"))
      .map(record => ({ ...customer, ...record, customer_id: id, referrer: [...names].join("、") })),
  )
  const initiatedRows = () => (breakdown.invite_inviters ?? [])
    .filter(group => !inviters.size || inviters.has(group.key))
    .flatMap(group => (group.records ?? [])
      .filter(record => !!record.customer_id && (!referrers.size || customers.has(record.customer_id)))
      .map(record => ({
        ...record,
        arrive_date: record.visit_date,
        arrive_inviter: record.arrive_inviter || group.label,
        referrer: referrers.size ? [...(customers.get(record.customer_id)?.referrers ?? [])].join("、") : record.referrer ?? "",
        deals: record.deals ?? 0,
      })),
    )
  const records: InviteRecordRow[] = (initiated ? initiatedRows() : bookingRows()).map(record => {
    let status = record.status ?? "arrived"
    if (status === "no_show" && record.arrive_date > today) status = "scheduled"
    return {
      ...record, status, status_label: STATUSES[status], invite_count: 1,
      cancel_count: Number(status === "cancelled"), arrive_count: Number(status === "arrived"),
      no_show_count: Number(status === "no_show"),
    }
  })
  const dateKey = initiated ? "date" : "arrive_date"
  records.sort((a, b) => (b[dateKey] ?? "").localeCompare(a[dateKey] ?? "")
    || (b.arrive_time ?? "").localeCompare(a.arrive_time ?? "") || b.id.localeCompare(a.id))

  let rows = records
  if (query.arrival_view === "customer") {
    const grouped = new Map<string, InviteRecordRow>()
    for (const record of records) {
      const row = grouped.get(record.customer_id)
      if (row) {
        for (const field of COUNT_FIELDS) row[field] = (row[field] ?? 0) + (record[field] ?? 0)
      } else grouped.set(record.customer_id, { ...record, id: record.customer_id })
    }
    rows = [...grouped.values()]
  }
  const field = query.detail_sort_by as keyof InviteRecordRow | undefined
  if (!field) return rows
  const direction = query.detail_sort_order === "desc" ? -1 : 1
  const numericValue = (row: InviteRecordRow) => Number.parseFloat(String(row[field] ?? "")) || 0
  return rows.sort((a, b) => direction * (NUMERIC_FIELDS.has(field)
    ? numericValue(a) - numericValue(b)
    : collator.compare(String(a[field] ?? ""), String(b[field] ?? ""))))
}

export function inviteRecordPage(rows: InviteRecordRow[], page: number, size: number): PaginatedResponse<InviteRecordRow> {
  const totalPages = Math.max(1, Math.ceil(rows.length / size))
  const actualPage = Math.min(page, totalPages)
  return {
    items: rows.slice((actualPage - 1) * size, actualPage * size),
    total: rows.length, total_pages: totalPages, page: actualPage, page_size: size,
  }
}

export async function exportLegacyInviteRows(rows: InviteRecordRow[], columns: { key: string; label: string }[], title: string) {
  const { loadExcel } = await import("@/lib/excel")
  const Excel = await loadExcel()
  const workbook = new Excel.Workbook()
  const sheet = workbook.addWorksheet(title)
  sheet.addRow(columns.map(column => column.label)).font = { bold: true }
  for (const row of rows) {
    sheet.addRow(columns.map(column => {
      const value = row[column.key as keyof InviteRecordRow]
      return Array.isArray(value) ? value.join("、") : typeof value === "number" ? value : String(value ?? "")
    }))
  }
  return { blob: new Blob([await workbook.xlsx.writeBuffer()], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }),
    filename: `${title}.xlsx` }
}
