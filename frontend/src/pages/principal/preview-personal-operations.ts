import { principalApi, type PrincipalQuery, type PrincipalResult, type VisitRecord } from "@/lib/api"
import { loadExcel } from "@/lib/excel"
import { withPreviewOrganizationParticipation } from "./preview-organization-participation"

export function previewTeachingQuery(query: PrincipalQuery, teacher: string): PrincipalQuery {
  return { ...query, tab: "overview", scope_type: "organization", organization_id: "", referrer_id: "", log_analysis: false,
    breakdown: [...(query.breakdown ?? []).filter(pick => !pick.startsWith("teacher:")), `teacher:${teacher}`] }
}

export async function withPreviewPersonalOperations(result: PrincipalResult, query: PrincipalQuery, teacher: string,
  visits: VisitRecord[], showCourses: boolean, page: number, size: number) {
  const period = result.breakdown?.record_period
  const start = period?.from ?? query.date_from ?? ""
  const end = period?.to ?? query.date_to ?? new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(new Date())
  const invited = new Set(visits.filter(visit => visit.referrer_handler?.trim() === teacher && visit.arrived
    && !visit.cancelled && visit.visit_date >= start && visit.visit_date <= end).map(visit => visit.customer_id))
  const organizationQuery: PrincipalQuery = { ...query, scope_type: "organization", organization_id: "", referrer_id: "" }
  const teaching = previewTeachingQuery({ ...organizationQuery, course_view: "course", breakdown: [], course_deal: "" }, teacher)
  const needsDetail = showCourses && ((query.course_view || "course") !== "course" || !!query.breakdown?.length || !!query.course_deal)
  const [participation, baseCourses, detailCourses] = await Promise.all([
    withPreviewOrganizationParticipation(result, organizationQuery, invited),
    principalApi.query(teaching, showCourses && !needsDetail ? page : 1, showCourses && !needsDetail ? size : 1),
    needsDetail ? principalApi.query(previewTeachingQuery(query, teacher), page, size) : null,
  ])
  const courses = detailCourses ?? baseCourses
  return {
    ...participation,
    ...(showCourses ? { items: courses.items, columns: courses.columns, total: courses.total, page: courses.page,
      page_size: courses.page_size, total_pages: courses.total_pages, list_summary: courses.list_summary } : {}),
    summary: { ...participation.summary, 课程数: baseCourses.list_summary?.["课程数"] ?? baseCourses.total,
      课时数: baseCourses.list_summary?.["课时数"] ?? 0 },
    breakdown: { ...participation.breakdown, courses: courses.breakdown?.courses },
  }
}

export async function exportPreviewTeachingCourses(query: PrincipalQuery, teacher: string) {
  const teaching = previewTeachingQuery(query, teacher)
  const pageSize = 1000
  const first = await principalApi.query(teaching, 1, pageSize)
  const Excel = await loadExcel()
  const workbook = new Excel.Workbook()
  const summary = workbook.addWorksheet("统计汇总")
  summary.addRow(["课程老师", teacher])
  summary.addRow(["课程数", first.list_summary?.["课程数"] ?? 0])
  summary.addRow(["课时数", first.list_summary?.["课时数"] ?? 0])
  const sheet = workbook.addWorksheet("课程数据")
  sheet.addRow(first.columns.map(column => column.label)).font = { bold: true }
  const append = (result: PrincipalResult) => {
    for (const row of result.items) {
      sheet.addRow(first.columns.map(({ key }) => Array.isArray(row[key]) ? row[key].join("、") : row[key]))
    }
  }
  append(first)
  for (let page = 2; page <= first.total_pages; page++) append(await principalApi.query(teaching, page, pageSize))
  return { blob: new Blob([await workbook.xlsx.writeBuffer()], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }),
    filename: "个人授课记录.xlsx" }
}
