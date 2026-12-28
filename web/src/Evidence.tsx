import { useState, type FormEvent } from 'react'
import { ArrowRight, CirclePlay, FileSearch, Search, Waypoints } from 'lucide-react'
import { api } from './api'
import { ReadState, stamp, useRead, type Actions } from './GatewayControls'
import { sources, providers, scenes, usd, type Call, type Overview } from './Routing'

const outcomes = { success: '成功', failed: '失败', pending: '处理中' }
const gates = { passed: '通过', failed: '未通过', unavailable: '缺少证据' }
type Sample = { scene: string, model: string, question: string, response: string, expected: string[], passed: boolean, selected: string, cost_cents: number }
type Comparison = {
  id: string, price_version: string, gate: keyof typeof gates, gate_run: string, details: Sample[],
  items: { scene: string, model: string, total: number, passed: number, cost_cents: number, retries: number, fallbacks: number, per_success_cents: number | null }[],
}

/** 区分未知用量、离线估算和实际计数。@param count 可空数字。@param estimated 是否合成估算。@returns 可展示的用量文本。@throws 无。 */
function tokenLabel(count: number | null, estimated: boolean) {
  return count === null ? '用量待核对' : (estimated ? '估算 ' : '') + count + ' Token'
}

/** 展示一次请求中的每次尝试，保留故障切换前的失败证据。@param props 调用和关联事件数组。@returns 明细面板。@throws 无。 */
function Bill({ call, events }: { call: Call, events: Overview['events'] }) {
  return <section className="panel stack">
    <div className="panel-head"><h2><Waypoints />调用明细</h2><small>策略 v{call.version}{call.price_version && ' · ' + call.price_version}</small></div>
    <div className="between"><span className="mono">{call.id}</span><strong>{tokenLabel(call.tokens, call.source === 'offline')} · {usd(call.cost_cents)}</strong></div>
    <ol className="timeline">{call.attempts.map(
      /** 按序展示路由尝试。记录对象 step 和数字索引 i，返回界面节点，无异常。 */
      (step, i) =>
        <li className={step.reason ? 'danger' : 'success'} key={i}>
          <strong>{providers[step.provider]} · {sources[step.source ?? step.mode]}</strong><time>{step.latency_ms} ms</time>
          <p>{step.reason || '正常返回'} · {step.billing === 'not_sent' ? '未发送至上游' : tokenLabel(step.tokens, step.mode === 'offline') + ' · ' + usd(step.cost_cents)}
            {step.upstream_model && ' · ' + step.upstream_model}{step.revision && ' · ' + step.revision}{step.channel && ' · ' + step.channel}</p>
        </li>)}</ol>
    {!call.attempts.length && <p>{call.reason || outcomes[call.status]}</p>}
    {events.length > 0 && <div className="inset">{events.map(
      /** 列出关联动态。记录对象 item，返回界面节点，无异常。 */
      item => <p key={item.id}>{stamp(item.created_at)} · {item.detail}</p>)}</div>}
  </section>
}

/** 在最近百条记录内筛选账单与动态，跳转时保留完整请求标识。
 * @param props 含网关快照与首选编号字符串。@returns 调用和事件索引。@throws 无。
 */
export function Calls({ data, initial }: { data: Overview, initial: string }) {
  const [view, setView] = useState('calls')
  const [status, setStatus] = useState('')
  const [search, setSearch] = useState(initial)
  const [focus, setFocus] = useState(initial)
  const query = search.trim().toLowerCase()
  const calls = data.calls.filter(
    /** 匹配请求状态及检索词。记录对象 c，返回匹配布尔值，无异常。 */
    c => (!status || c.status === status || (status === 'fallback' && c.fallback)) &&
      [c.id, c.model, scenes[c.scene], providers[c.provider], c.reason].join(' ').toLowerCase().includes(query))
  const events = data.events.filter(
    /** 匹配路由动态关键词。记录对象 item，返回匹配布尔值，无异常。 */
    item => [item.call_id, item.detail, providers[item.provider], item.kind].join(' ').toLowerCase().includes(query))
  const selected = calls.find(
    /** 定位正在复核的请求。记录对象 c，返回匹配布尔值，无异常。 */
    c => c.id === focus) ?? calls[0]
  /** 在账单与动态间切换，防止上一页筛选隐藏目标。@param next 视图字符串。@param id 可选请求号。@returns 无。@throws 无。 */
  function change(next: string, id = '') {
    setView(next)
    setSearch(id)
    setFocus(id)
    setStatus('')
  }
  return <>
    <section className="panel stack">
      <div className="panel-head"><div className="segmented">
        <button className={view === 'calls' ? 'active' : ''} aria-pressed={view === 'calls'} onClick={
          /** 切换至请求账单。无参数，无返回值，无异常。 */
          () => change('calls')}>请求账单</button>
        <button className={view === 'events' ? 'active' : ''} aria-pressed={view === 'events'} onClick={
          /** 切换至路由动态。无参数，无返回值，无异常。 */
          () => change('events')}>路由动态</button>
      </div><small>各显示最近 100 条</small></div>
      <div className="toolbar">
        <label className="search"><Search /><input type="search" aria-label="查询调用记录" value={search}
          placeholder="请求号、供应商或原因" onChange={
            /** 更新检索词。参数为值变更事件，无返回值，无异常。 */
            e => setSearch(e.target.value)} /></label>
        {view === 'calls' && <select aria-label="调用状态" value={status} onChange={
          /** 切换调用状态条件。参数为值变更事件，无返回值，无异常。 */
          e => setStatus(e.target.value)}>
          <option value="">全部状态</option>{Object.entries(outcomes).map(
            /** 生成状态选项。参数为字段元组 [key, name]，返回界面节点，无异常。 */
            ([key, name]) => <option value={key} key={key}>{name}</option>)}
          <option value="fallback">备用路由</option></select>}
        {(status || search) && <button className="link" onClick={
          /** 清空当前筛选。无参数，无返回值，无异常。 */
          () => change(view)}>清空筛选</button>}
      </div>
      {view === 'calls' ? (calls.length ? <div className="table-wrap gw-table"><table>
        <thead><tr><th>时间</th><th>场景</th><th>路由模型</th><th>路由</th><th>状态</th><th>Token</th><th>估算费用</th><th>请求</th></tr></thead>
        <tbody>{calls.map(
          /** 列出调用和估算费用。记录对象 c，返回界面节点，无异常。 */
          c => <tr key={c.id} className={c === selected ? 'selected' : ''}>
            <td>{stamp(c.created_at)}</td><td>{scenes[c.scene]}</td><td className="mono">{c.model}</td>
            <td>{providers[c.provider] ?? '未分配'}</td>
            <td><span className={'status ' + (c.status === 'success' ? 'success' : c.status === 'failed' ? 'danger' : 'warning')}>{outcomes[c.status]}</span></td>
            <td>{c.tokens === null ? '待核对' : (c.source === 'offline' ? '约 ' : '') + c.tokens}</td><td>{usd(c.cost_cents)}</td>
            <td><button className="link" aria-pressed={c === selected} onClick={
              /** 聚焦所选请求的明细。无参数，无返回值，无异常。 */
              () => { setFocus(c.id); document.getElementById('bill')?.focus() }}>明细<ArrowRight /></button></td>
          </tr>)}</tbody></table></div> : <div className="empty">暂无匹配的调用记录</div>) :
        (events.length ? <div className="list gw-table">{events.map(
          /** 展示路由变更和来源。记录对象 item，返回界面节点，无异常。 */
          item => <div className="list-item between" key={item.id}>
            <div><strong>{providers[item.provider] ?? '网关'} · {item.detail}</strong><p className="muted">{stamp(item.created_at)} · {item.kind}</p></div>
            {item.call_id && <button className="link" onClick={
              /** 回查触发动态的账单。无参数，无返回值，无异常。 */
              () => change('calls', item.call_id)}>查看账单<ArrowRight /></button>}
          </div>)}</div> : <div className="empty">暂无匹配的路由动态</div>)}
    </section>
    {view === 'calls' && selected && <div id="bill" tabIndex={-1}><Bill call={selected} events={data.events.filter(
      /** 匹配当前账单关联事件。记录对象 item，返回匹配布尔值，无异常。 */
      item => item.call_id === selected.id)} /></div>}
  </>
}

/** 对比同一批合成问答的模型、质量、成本与独立门禁。@param props 操作控制器。@returns 场景对照及逐例证据。@throws 无。 */
export function Benchmark({ actions }: { actions: Actions }) {
  const [id, setId] = useState('')
  const [scene, setScene] = useState('')
  const [selected, setSelected] = useState('')
  const result = useRead<Comparison>(id ? '/api/gateway/benchmarks/' + encodeURIComponent(id) : '', actions.revision)
  const report = result.data
  const rows = report?.items.filter(
    /** 按场景筛选对照结果。记录对象 row，返回匹配布尔值，无异常。 */
    row => !scene || row.scene === scene)
  const current = rows?.find(
    /** 匹配模型和场景。记录对象 row，返回匹配布尔值，无异常。 */
    row => row.scene + row.model === selected) ?? rows?.[0]
  /** 执行离线评测后按持久编号重新读取。@returns 无参数，无返回值。@throws 无。 */
  function start() {
    void actions.run(
      /** 运行本地对照并定位报告。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const created = await api<Comparison>('/api/gateway/benchmark', { method: 'POST' })
        setId(created.id)
        setScene('')
        setSelected('')
        return '已完成离线对照'
      })
  }
  /** 按已知编号重开本店历史报告。@param event 查询表单事件。@returns 无。@throws 无。 */
  function find(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setId(String(new FormData(event.currentTarget).get('id')).trim())
    actions.reload()
  }
  return <>
    <section className="panel stack">
      <div className="panel-head"><div><h2>同集对照</h2><p>离线合成样本 · P03 门禁单独核验</p></div>
        <button className="primary" disabled={actions.busy || result.loading} onClick={start}><CirclePlay />运行本地对照</button></div>
      <form className="toolbar" onSubmit={find}>
        <input type="search" required name="id" aria-label="对照编号" placeholder="输入已有对照编号" maxLength={96} />
        <button><FileSearch />读取报告</button>
      </form>
      {!report && <ReadState {...result} retry={actions.reload} />}
      {report && <>
        <div className="between"><span className="mono">{report.id}</span><span className={'badge ' + (report.gate === 'passed' ? 'success' : 'warning')}>P03 门禁 · {gates[report.gate]}</span></div>
        <div className="between"><small>计费版本 {report.price_version} {report.gate_run && ' · 评测编号 ' + report.gate_run}</small>
          <select aria-label="对照场景" value={scene} onChange={
            /** 切换场景筛选。参数为值变更事件，无返回值，无异常。 */
            e => setScene(e.target.value)}><option value="">全部场景</option>
            {Object.entries(scenes).map(
              /** 生成场景选项。参数为字段元组 [key, name]，返回界面节点，无异常。 */
              ([key, name]) => <option key={key} value={key}>{name}</option>)}</select></div>
        <div className="table-wrap"><table><thead><tr><th>场景</th><th>模型</th><th>通过 / 总数</th><th>费用</th><th>每成功任务</th><th>重试 / 降级</th></tr></thead>
          <tbody>{rows?.map(
            /** 展示场景分项指标。记录对象 row，返回界面节点，无异常。 */
            row => <tr className={current === row ? 'selected' : ''} key={row.scene + row.model}>
              <td>{scenes[row.scene]}</td><td><button className="link" onClick={
                /** 选择要核对的模型样本。无参数，无返回值，无异常。 */
                () => setSelected(row.scene + row.model)}>{row.model}</button></td>
              <td><span className={'badge ' + (row.passed === row.total ? 'success' : 'warning')}>{row.passed} / {row.total}</span></td>
              <td>{usd(row.cost_cents)}</td><td>{row.per_success_cents === null ? '—' : '$' + (row.per_success_cents / 100).toFixed(3)}</td>
              <td>{row.retries} / {row.fallbacks}</td></tr>)}</tbody></table></div>
      </>}
    </section>
    {report && current && <section className="panel stack"><h2>{scenes[current.scene]} · {current.model} 样本</h2>
      {report.details.filter(
        /** 匹配场景和逻辑模型的样本。记录对象 item，返回匹配布尔值，无异常。 */
        item => item.model === current.model && item.scene === current.scene).map(
          /** 核对期望和实际输出。记录对象 item，返回界面节点，无异常。 */
          item =>
            <div key={item.question} className="inset stack"><div className="between"><h3>{item.question}</h3>
              <span className={'badge ' + (item.passed ? 'success' : 'danger')}>{item.passed ? '通过' : '未通过'}</span></div>
              <p>{item.response}</p><small>期望包含 {item.expected.join('、')} · 实际 {item.selected} · {usd(item.cost_cents)}</small></div>)}
    </section>}
  </>
}
