const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')
const React = require('react')
const { renderToStaticMarkup } = require('react-dom/server')

const source = fs.readFileSync(path.join(__dirname, '../src/pages/principal/index.tsx'), 'utf8')
const metricsSource = source.slice(source.indexOf('  const ageSubtitle ='), source.indexOf('  const showTrafficList ='))
function metrics(group, trafficFunnel, showingInitiatedInvites = false, personView) {
  const context = {
    React, overviewGroup: group, personalScope: !!personView, supportsPersonViews: !!personView,
    handlerScope: personView === 'handler', inviterScope: personView === 'inviter',
    trafficDealTotal: 9, showParticipationOwners: true, organizationReferralHint: '按组织成员统计（含未配置）。',
    booking: { times: 12, people: 3, cancel_times: 4, cancel_people: 2 },
    showingInitiatedInvites,
    inviteAge: { people: { new: 1, old: 2 }, times: { new: 4, old: 8 },
      cancel_people: { new: 1, old: 1 }, cancel_times: { new: 2, old: 2 } },
    ageTotals: { initiated: { people: { new: 2, old: 2 } }, booking: { people: { new: 1, old: 2 } } },
    participationAge: { people: { new: 1, old: 2 }, times: { new: 3, old: 5 } },
    overviewMetrics: { initiated_times: 15, initiated_people: 4, initiated_cancel_times: 5, initiated_cancel_people: 2, traffic_funnel: trafficFunnel, traffic_count: 12 },
    listScope: { 上课人数: 3, 服务总人数: 4, 服务案主人数: 2, 服务参与者人数: 3, 服务人次: 20, 服务案主人次: 8, 服务参与人次: 12, 升单人: 2, 升单量: 6 },
    result: { summary: { 活动参与次数: 18, 活动案主次数: 6, 活动参与者次数: 12, 承接人数: 4 } },
    breakdown: { participation: {
      overall: { people: 5, owner_people: 2, participant_people: 4, count: 18, owner_count: 6, participant_count: 12 },
      totals: { people: 3, owner_people: 1, participant_people: 3, count: 8, owner_count: 2, participant_count: 6 },
    } },
  }
  vm.runInNewContext(ts.transpileModule(metricsSource + '\nglobalThis.output = { overviewCards, panelMetrics }', {
    compilerOptions: { jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2022 },
  }).outputText, context)
  return context.output
}

test('本期预约卡片显示记录总数，并拆开人数、次数和取消', () => {
  const { overviewCards, panelMetrics } = metrics('invite')
  assert.deepEqual(Array.from(overviewCards.slice(1, 3), x => [x.title, x.value, x.unit]), [
    ['发起邀约数', '15', '次'], ['客户本期预约', '12', '次'],
  ])
  assert.equal(overviewCards.find(x => x.id === 'participation').value, '5')
  assert.deepEqual(Array.from(panelMetrics, x => [x.label, x.text]), [
    ['本期预约人数', '3 人'], ['本期预约次数', '12 次'], ['取消人数', '2 人'], ['取消次数', '4 次'],
  ])
  assert.deepEqual(Array.from(metrics('invite', undefined, true).panelMetrics, x => x.text), ['15 次', '4 人', '5 次', '2 人'])
  for (const panel of [panelMetrics, metrics('invite', undefined, true).panelMetrics]) {
    for (const item of panel) {
      assert.match(renderToStaticMarkup(item.sub), /新人/)
      assert.match(renderToStaticMarkup(item.sub), /老人/)
    }
  }
})

test('活动参与总人数和总次数只显示新人和老人拆分', () => {
  const { overviewCards, panelMetrics: participation } = metrics('participation')
  assert.equal(overviewCards.find(x => x.id === 'participation').sub, '共 18 次')
  assert.deepEqual(Array.from(participation, x => [x.label, x.text]), [
    ['活动参与人数', '3 人'], ['活动参与次数', '8 次'],
  ])
  const counts = renderToStaticMarkup(participation[1].sub)
  assert.match(counts, /新人 3 次/)
  assert.match(counts, /老人 5 次/)
  assert.doesNotMatch(counts, /案主|参与者/)
  const people = renderToStaticMarkup(participation[0].sub)
  assert.match(people, /新人 1 人/)
  assert.match(people, /老人 2 人/)
  assert.doesNotMatch(people, /案主|参与者/)
})

test('课程数据展示去重服务人数，服务人次按身份拆分', () => {
  const courses = metrics('courses').panelMetrics
  assert.deepEqual(Array.from(courses, metric => metric.label), ['课程数', '服务人数', '服务人次'])
  const service = courses.find(x => x.label === '服务人数')
  assert.equal(service.text, '4 人')
  const people = renderToStaticMarkup(service.sub)
  assert.match(people, /案主人数 2 人/)
  assert.match(people, /参与者人数 3 人/)
  const visits = courses.find(x => x.label === '服务人次')
  assert.equal(visits.text, '20 人次')
  const roles = renderToStaticMarkup(visits.sub)
  assert.match(roles, /案主人次 8 人次/)
  assert.match(roles, /参与者人次 12 人次/)
})

test('升单使用所选范围人数', () => {
  const deals = metrics('deals').panelMetrics
  assert.equal(deals.find(x => x.label === '升单人数').text, '2 人')
  assert.equal(deals.some(x => x.label === '升单量'), false)
})

test('引流邀约数展开显示取消和下月人数，并区分真实零值和旧接口缺少的数据', () => {
  const [inviteCount] = metrics('traffic', { invited: 7, cancelled: 0, next_month: 3 }).panelMetrics
  assert.equal(inviteCount.label, '邀约数（含已取消与下月）')
  assert.equal(inviteCount.text, '7 人')
  assert.equal(inviteCount.help, undefined)
  const details = renderToStaticMarkup(inviteCount.sub)
  assert.match(details, /取消 0 人/)
  assert.match(details, /下月 3 人/)
  const [legacy] = metrics('traffic', { invited: 7 }).panelMetrics
  assert.match(renderToStaticMarkup(legacy.sub), /下月 —/)
})

test('承接人数显示交接后的成交和七项漏斗，邀约视角没有漏斗', () => {
  const { overviewCards, panelMetrics } = metrics('traffic', { invited: 7 }, false, 'handler')
  const card = overviewCards[0]
  assert.deepEqual([card.title, card.value, card.sub], ['承接人数（效果）', '4', '成交 9 笔'])
  assert.match(card.help, /交接后/)
  assert.equal(panelMetrics.length, 7)
  assert.equal(metrics('traffic', { invited: 7 }, false, 'referral').panelMetrics.length, 7)
  assert.equal(metrics('traffic', { invited: 7 }, false, 'inviter').panelMetrics.length, 0)
  for (const view of ['referral', 'handler', 'inviter']) {
    assert.equal(metrics('courses', undefined, false, view).overviewCards.find(card => card.id === 'courses').title, '授课数据')
  }
  assert.equal(metrics('courses').overviewCards.find(card => card.id === 'courses').title, '开课数据')
})

test('组织、承接与邀约视角按配置顺序显示多选身份，并保留零交集的选择', () => {
  const slices = [
    ['  const { invite_view: invitationView, ...statisticsQuery }', '  const resultKey ='],
    ['  /** 「未配置」固定排在下拉第一位 */', '  if (overviewGroup === "traffic") {\n    if (!personalScope || handlerScope)'],
    ['  /** 已选中的二级项', '  const selectOverviewGroup ='],
    ['  const activeFilterChips =', '  // 参与者视图单独一套列宽'],
  ].map(([from, to]) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from))))

  const option = (key, count) => ({ key, label: key, count })
  const breakdown = { identity_order: ['未到店', '398卡'], invite_filters: {
    traffic: [option('引流甲', 4), option('未配置', 1)],
    booking_traffic: [option('引流甲', 3)],
    identity: [option('未配置', 3), option('398卡', 2)],
    booking_identity: [option('398卡', 1), option('未配置', 3)],
  } }
  const picks = ['traffic:引流甲', 'identity:398卡', 'identity:未到店']

  const cases = ['organization', 'handler', 'inviter'].flatMap(scope => ['initiated', 'arrive'].map(inviteView => [scope, inviteView]))
  for (const [scope, inviteView] of cases) {
    const context = {
      query: { invite_view: inviteView }, overviewGroup: 'invite', breakdown,
      personalScope: scope !== 'organization', inviterScope: scope === 'inviter', handlerScope: scope === 'handler',
      inviteIdentityScope: true, supportsPersonViews: true, showTrafficList: false,
      panelSelects: [], breakdownPicks: picks, pickPrefix: pick => pick.split(':')[0],
      useMemo: callback => callback(), childPrefixes: () => [], setTrafficPage() {},
      setBreakdownPicks(update) { context.remaining = update(picks) },
    }
    vm.runInNewContext(ts.transpileModule(slices.join('\n') + '\nglobalThis.output = { availablePicks, serverPicks, activeFilterChips }', {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText, context)
    const traffic = context.panelSelects.find(group => group.prefix === 'traffic')
    const identity = context.panelSelects.find(group => group.prefix === 'identity')
    assert.deepEqual([traffic.prefix, identity.prefix, identity.multi], ['traffic', 'identity', true])
    assert.equal(traffic.items.find(item => item.label === '引流甲').text, inviteView === 'initiated' ? '发起邀约 4 次' : '预约到访 3 次')
    if (inviteView === 'initiated') assert.equal(traffic.items[0].label, '未配置')
    assert.equal(identity.items.find(item => item.label === '未到店').text, '0 人')
    assert.deepEqual(Array.from(identity.items, item => item.label), ['未到店', '398卡', '未配置'])
    assert.deepEqual(Array.from(context.output.serverPicks), picks)
    assert.ok(picks.every(pick => context.output.availablePicks({ breakdown }).has(pick)))
    assert.deepEqual(Array.from(context.output.activeFilterChips, chip => chip.label), ['引流甲', '398卡', '未到店'])
    context.output.activeFilterChips[1].clear()
    assert.deepEqual(Array.from(context.remaining), ['traffic:引流甲', 'identity:未到店'])
  }
})
