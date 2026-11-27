import type { PrincipalAgeSplit, PrincipalAgeTotals, PrincipalParticipationMember, VisitRecord } from "@/lib/api"

type AgeRecord = { customer_id: string; date?: string; status?: string }

export function legacyCustomerAge(
  visits: Pick<VisitRecord, "id" | "customer_id" | "visit_date" | "arrived" | "cancelled" | "created_at">[],
  start: string,
  canReadAllVisits: boolean,
) {
  const first = new Map<string, string>()
  const visiblePeople = new Set<string>()
  const creationDates = new Map<string, string>()
  const localDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" })
  for (const visit of visits) {
    visiblePeople.add(visit.customer_id)
    const timestamp = visit.created_at
    const local = timestamp && /(?:Z|[+-]\d{2}:?\d{2})$/.test(timestamp) ? new Date(timestamp) : null
    creationDates.set(visit.id, local && Number.isFinite(local.getTime())
      ? localDate.format(local) : timestamp?.slice(0, 10) ?? "")
    if (!visit.arrived || visit.cancelled || !visit.visit_date) continue
    const previous = first.get(visit.customer_id)
    if (!previous || visit.visit_date < previous) first.set(visit.customer_id, visit.visit_date)
  }
  const split = (): PrincipalAgeSplit => ({ new: 0, old: 0, unknown: 0 })
  const classify = (id: string, day?: string) => {
    if (!day || (!canReadAllVisits && !visiblePeople.has(id))) return "unknown"
    const firstArrival = first.get(id)
    return firstArrival && firstArrival < day ? "old" : "new"
  }
  const summarize = (records: AgeRecord[], includeCancelled: boolean): PrincipalAgeTotals => {
    const times = split()
    const people = split()
    const cancelTimes = split()
    const cancelPeople = split()
    const ids = new Set<string>()
    const cancelled = new Set<string>()
    for (const record of records) {
      const age = classify(record.customer_id, record.date)
      times[age]++
      ids.add(record.customer_id)
      if (record.status === "cancelled") {
        cancelTimes[age]++
        cancelled.add(record.customer_id)
      }
    }
    for (const id of ids) people[classify(id, start)]++
    for (const id of cancelled) cancelPeople[classify(id, start)]++
    return includeCancelled ? { times, people, cancel_times: cancelTimes, cancel_people: cancelPeople } : { times, people }
  }
  return {
    invites: (records: (AgeRecord & { id: string })[]) => summarize(
      records.map(row => ({ ...row, date: creationDates.get(row.id) || row.date })), true,
    ),
    participation: (members: PrincipalParticipationMember[]) => summarize(
      members.flatMap(member => member.activities.map(activity => ({ customer_id: member.id, date: activity.date }))), false,
    ),
  }
}

export function filterLegacyParticipation(members: PrincipalParticipationMember[], picks: string[]) {
  const selected = (prefix: string) => new Set(picks.filter(pick => pick.startsWith(prefix)).map(pick => pick.slice(prefix.length)))
  const people = selected("participation_person:")
  const courses = selected("participation_course:")
  const types = selected("participation_type:")
  return members.filter(member => !people.size || people.has(member.id)).map(member => ({
    ...member,
    activities: member.activities.filter(activity => (!types.size || types.has(activity.activity_type ?? ""))
      && (!courses.size || courses.has(activity.course_key ?? ""))),
  }))
}
