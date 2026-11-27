const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')

function loadModule(filename) {
  const code = fs.readFileSync(path.join(__dirname, '../src/pages/principal', filename), 'utf8')
  const compiled = ts.transpileModule(code, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const exports = {}
  Function('exports', compiled)(exports)
  return exports
}
const { inviteRecordPage, legacyInviteQuery, legacyInviteRows } = loadModule('legacy-invite-records.ts')
const { legacyCustomerAge } = loadModule('customer-age.ts')

const visits = [
  { id: 'r1', arrive_date: '2026-11-02', arrive_inviter: '甲', status: 'arrived' },
  { id: 'r2', arrive_date: '2026-11-06', arrive_inviter: '乙', status: 'cancelled' },
]
const first = { id: 'p1', name: '同名', deals: 0, invite_visits: visits }
const second = { id: 'p2', name: '同名', deals: 0, invite_visits: [
  { id: 'r3', arrive_date: '2026-11-11', arrive_inviter: '甲', status: 'no_show' },
] }
const breakdown = {
  invite_traffic: [
    { key: '引流甲', label: '引流甲', customers: [first, second] },
    { key: '引流乙', label: '引流乙', customers: [first] },
  ],
  invite_inviters: [
    { key: '甲', label: '甲', records: [
      { id: 'r4', date: '2026-11-03', visit_date: '2026-12-03', customer_id: 'p1', name: '同名', status: 'no_show' },
    ] },
    { key: '乙', label: '乙', records: [
      { id: 'r2', date: '2026-11-01', visit_date: '2026-11-06', customer_id: 'p1', name: '同名', status: 'cancelled' },
    ] },
  ],
}

test('兼容旧后端的整批读取省略其不支持的字段并保留统计范围', () => {
  const query = legacyInviteQuery({ organization_id: 'tea', date_from: '2026-11-01', date_to: '2026-11-30',
    overview_detail: 'invite_records', invite_view: 'initiated', arrival_view: 'customer', detail_picks: ['inviter:甲'] })
  assert.equal(query.overview_detail, undefined)
  assert.equal(query.compact_overview, false)
  assert.equal(query.organization_id, 'tea')
  assert.equal(query.date_to, '2026-11-30')
})

test('本期预约按客户 ID 去重，按次数保留取消并支持逐笔筛选', () => {
  const recordQuery = { invite_view: 'arrive', arrival_view: 'date' }
  assert.deepEqual(legacyInviteRows(breakdown, recordQuery).map(row => row.id), ['r3', 'r2', 'r1'])
  const people = legacyInviteRows(breakdown, { ...recordQuery, arrival_view: 'customer',
    detail_sort_by: 'invite_count', detail_sort_order: 'desc' })
  assert.deepEqual(people.map(row => [row.id, row.invite_count, row.cancel_count]), [['p1', 2, 1], ['p2', 1, 0]])
  assert.equal(inviteRecordPage(people, 2, 1).items[0].id, 'p2')
  assert.deepEqual(legacyInviteRows(breakdown, { ...recordQuery, detail_picks: ['inviter:乙'] })
    .map(row => row.id), ['r2'])
})

test('发起邀约与本期预约分开取数据，保留跨月记录并合并同一客户', () => {
  const initiated = { invite_view: 'initiated', arrival_view: 'date' }
  const records = legacyInviteRows(breakdown, initiated, '2026-11-26')
  assert.deepEqual(records.map(row => [row.id, row.status_label]), [['r4', '待到店'], ['r2', '已取消']])
  const people = legacyInviteRows(breakdown, { ...initiated, arrival_view: 'customer' })
  assert.deepEqual(people.map(row => [row.id, row.invite_count]), [['p1', 2]])
})

test('旧接口按北京时间的邀约创建日拆次数，按期初拆去重人数', () => {
  const age = legacyCustomerAge([
    { id: 'r1', customer_id: 'p1', visit_date: '2026-11-04', arrived: true, created_at: '2026-11-03T17:00:00Z' },
    { id: 'r2', customer_id: 'p1', visit_date: '2026-11-06', cancelled: true, created_at: '2026-11-04T17:00:00Z' },
  ], '2026-11-01', true)
  assert.deepEqual(age.invites([
    { id: 'r1', customer_id: 'p1', date: '2026-11-03', status: 'arrived' },
    { id: 'r2', customer_id: 'p1', date: '2026-11-04', status: 'cancelled' },
  ]), {
    times: { new: 1, old: 1, unknown: 0 }, people: { new: 1, old: 0, unknown: 0 },
    cancel_times: { new: 0, old: 1, unknown: 0 }, cancel_people: { new: 1, old: 0, unknown: 0 },
  })
  assert.deepEqual(age.participation([{ id: 'p1', activities: [
    { date: '2026-11-04', role: '参与者' }, { date: '2026-11-06', role: '案主' },
  ] }]), {
    times: { new: 1, old: 1, unknown: 0 }, people: { new: 1, old: 0, unknown: 0 },
  })
})
