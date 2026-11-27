import { principalApi, type PrincipalParticipationMember, type PrincipalParticipationOption,
  type PrincipalParticipationStats, type PrincipalQuery, type PrincipalResult, type PrincipalRow } from "@/lib/api"
import { loadExcel } from "@/lib/excel"

export type PreviewPrincipalResult = PrincipalResult & { previewParticipationMembers?: PrincipalParticipationMember[] }

type Attendance = PrincipalParticipationMember["activities"][number] & {
  customerId: string
  customer: string
  kind: string
  courseKey: string
}

function attendanceFrom(row: PrincipalRow): Attendance {
  const type = String(row.type)
  const subtype = type === "沙龙活动" ? String(row.course_subtype || "").trim() || "未分类" : ""
  return {
    customerId: String(row.customer_id), customer: String(row.customer), kind: String(row.course_id).split(":")[0],
    date: String(row.date), name: String(row.name), type, subtype, teachers: String(row.teachers || ""),
    role: row.participant_role === "案主" ? "案主" : "参与者",
    courseKey: subtype ? `${subtype}｜${row.organization}` : "",
  }
}

function groupBy(rows: Attendance[], keyOf: (row: Attendance) => string) {
  const groups = new Map<string, Attendance[]>()
  for (const row of rows) {
    const key = keyOf(row)
    const group = groups.get(key)
    if (group) group.push(row)
    else groups.set(key, [row])
  }
  return groups
}

function totals(rows: Attendance[]): PrincipalParticipationStats {
  const owners = rows.filter(row => row.role === "案主")
  const participants = rows.filter(row => row.role === "参与者")
  const people = (list: Attendance[]) => new Set(list.map(row => row.customerId)).size
  return { count: rows.length, owner_count: owners.length, participant_count: participants.length,
    people: people(rows), owner_people: people(owners), participant_people: people(participants) }
}

const compareCounts = (a: PrincipalParticipationOption, b: PrincipalParticipationOption) =>
  b.count - a.count || a.label.localeCompare(b.label, "zh-CN") || a.key.localeCompare(b.key)

// 仅用于仍在运行旧后端的本地预览，取现有接口已经按组织和实际到场筛过的名单。
export async function withPreviewOrganizationParticipation(
  result: PrincipalResult, query: PrincipalQuery, invitedCustomerIds?: Set<string>,
): Promise<PreviewPrincipalResult> {
  const attendanceQuery: PrincipalQuery = {
    ...query, tab: "overview", course_view: "participant", participant_layout: "rows",
    participant_scope: "", course_deal: "", breakdown: [], detail_picks: [], sort_by: "",
    compact_overview: true, log_analysis: false,
  }
  const pageSize = 1000
  const rawRows: PrincipalRow[] = []
  if (invitedCustomerIds?.size !== 0) {
    const first = await principalApi.query(attendanceQuery, 1, pageSize)
    rawRows.push(...first.items)
    for (let page = 2; page <= first.total_pages; page++) {
      rawRows.push(...(await principalApi.query(attendanceQuery, page, pageSize)).items)
    }
  }
  const rows = rawRows.filter(row => !invitedCustomerIds || invitedCustomerIds.has(String(row.customer_id))).map(attendanceFrom)
  const picks = query.breakdown ?? []
  const values = (prefix: string) => new Set(picks.filter(pick => pick.startsWith(prefix)).map(pick => pick.slice(prefix.length)))
  const selectedKinds = values("participation_type:")
  const selectedCourses = values("participation_course:")
  const selectedPeople = values("participation_person:")
  const personMatches = (row: Attendance) => !selectedPeople.size || selectedPeople.has(row.customerId)
  const typeScope = rows.filter(personMatches)
  const memberScope = rows.filter(row => (!selectedKinds.size || selectedKinds.has(row.kind))
    && (!selectedCourses.size || selectedCourses.has(row.courseKey)))
  const filtered = memberScope.filter(personMatches)
  const peopleGroups = groupBy(memberScope, row => row.customerId)
  const byParticipant = [...peopleGroups].map(([key, items]) => ({ key, label: items[0].customer, ...totals(items) })).sort(compareCounts)
  const byType = [...groupBy(typeScope, row => row.kind)].map(([key, items]) => ({
    key, label: items[0].type, ...totals(items),
    ...(key === "class" ? { subtypes: [...groupBy(items, row => row.courseKey)]
      .map(([courseKey, records]) => ({ key: courseKey, label: courseKey.replace("｜", " · "), ...totals(records) }))
      .sort(compareCounts) } : {}),
  }))
  const members = [...groupBy(filtered, row => row.customerId)].map(([id, records]) => ({
    id, name: records[0].customer, count: records.length,
    owner_count: records.filter(row => row.role === "案主").length,
    participant_count: records.filter(row => row.role === "参与者").length,
    activities: records.map(({ date, name, type, subtype, teachers, role }) => ({ date, name, type, subtype, teachers, role })),
  })).sort((left, right) => right.count - left.count || left.name.localeCompare(right.name, "zh-CN") || left.id.localeCompare(right.id))
  const overall = totals(rows)
  return { ...result, previewParticipationMembers: members,
    summary: { ...result.summary, 活动参与次数: overall.count, 活动案主次数: overall.owner_count, 活动参与者次数: overall.participant_count },
    breakdown: { ...result.breakdown, participation: { overall, totals: totals(filtered), by_type: byType, by_participant: byParticipant } },
  }
}

export async function exportPreviewParticipation(members: PrincipalParticipationMember[], dateFrom?: string | null, dateTo?: string | null) {
  const Excel = await loadExcel()
  const workbook = new Excel.Workbook()
  const sheet = workbook.addWorksheet("活动参与")
  sheet.addRow(["客户", "活动日期", "活动", "活动类型", "沙龙类型", "身份", "老师"])
  for (const { name, activities } of members) {
    for (const row of activities) sheet.addRow([name, row.date, row.name, row.type, row.subtype, row.role, row.teachers])
  }
  sheet.getRow(1).font = { bold: true }
  const buffer = await workbook.xlsx.writeBuffer()
  return { blob: new Blob([buffer], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }),
    filename: `活动参与_${dateFrom || "起始"}_${dateTo || "截至当前"}.xlsx` }
}
