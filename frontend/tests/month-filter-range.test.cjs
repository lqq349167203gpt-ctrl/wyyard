const {test}=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs')
const path=require('node:path')
const vm=require('node:vm')
const ts=require('typescript')
const root=path.resolve(__dirname,'../..')
const read=file=>fs.readFileSync(path.join(root,file),'utf8')
function clock(year,month,day=15){return class extends Date { constructor(...args){super(...(args.length?args:[year,month-1,day,12]))} }}
function run(source,Date){const context={exports:{},Date};vm.runInNewContext(ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,context);return context}
function functions(file,start,end,extra,Date){const source=read(file);return run(source.slice(source.indexOf(start),source.indexOf(end))+extra,Date).exports}
function plain(value){return JSON.parse(JSON.stringify(value))}
for(const [year,month,last] of [[2026,11,30],[2026,10,31],[2026,2,28],[2024,2,29],[2026,12,31]]){
 test(`${year}-${month}：本月快捷、月份选择与管理小程序初始值均包含整月`,()=>{
  const Date=clock(year,month),key=`${year}-${String(month).padStart(2,'0')}`
  const expected={date_from:`${key}-01`,date_to:`${key}-${last}`}
  const pc=run(read('frontend/src/lib/date-ranges.ts'),Date).exports
  assert.deepEqual(plain(pc.monthRange()),expected)
  assert.deepEqual(plain(pc.selectedMonthRange(key)),expected)
  assert.equal(pc.datePresetOf(expected.date_from,expected.date_to),'month')
  // 月份、全年存在交叠时，保留已有年份优先的识别口径。
  if(month!==1)assert.equal(pc.selectedPeriodValue(expected.date_from,expected.date_to),`month-${key}`)
  for(const [file,start,end,helpers] of [
   ['miniprogram/pages/custom-analysis/index.js','function monthRange()', 'function selectedMonthRange','const pad=v=>String(v).padStart(2,"0");'],
   ['miniprogram/pages/principal/index.js','function monthRange()', 'function shanghaiDateTime',''],
   ['miniprogram/pages/audit-check/index.js','function pad(', 'function dateText',''],
  ]){
   const f=functions(file,start,end,helpers+'exports.range=monthRange;',Date)
   const range=f.range()
   assert.deepEqual(plain(range.date_from?range:{date_from:range.from,date_to:range.to}),expected)
  }
  for(const [file,start,end] of [
   ['frontend/src/pages/service-teachers/index.tsx','function formatDate(date:', 'function initialCourseRange'],
   ['miniprogram/utils/service-teacher-records.js','function pad(', 'function initialRange'],
  ]){
   const name=file.endsWith('tsx')?'coursePresetRange':'presetRange'
   const f=functions(file,start,end,`exports.range=${name};`,Date)
   assert.deepEqual(plain(f.range('month')),{from:expected.date_from,to:expected.date_to})
   assert.deepEqual(plain(f.range('today')),{from:`${key}-15`,to:`${key}-15`})
  }
 })
}
test('数据统计和核对页点击本月，处理器传出月末而非当天',()=>{
 const Date=clock(2026,11)
 for(const [file,start,end,method] of [
  ['miniprogram/pages/principal/index.js','  onRangePreset(e)', '  onTab(e)', 'onRangePreset'],
  ['miniprogram/pages/audit-check/index.js','  onTimePresetTap(event)', '  onDateFrom(event)', 'onTimePresetTap'],
 ]){
  const source=read(file);const f=run(`exports.page={${source.slice(source.indexOf(start),source.indexOf(end))}}`,Date).exports.page
  let filters
  f.data={rangePresets:[{key:'month'}]};f.setData=values=>Object.assign(f.data,values)
  f.applyFilters=value=>{filters=value};f.load=()=>{filters={date_from:f.data.dateFrom,date_to:f.data.dateTo}}
  f[method]({currentTarget:{dataset:{key:'month'}}})
  assert.deepEqual(plain(filters),{date_from:'2026-11-01',date_to:'2026-11-30'})
 }
})
