import { useState, type FormEvent } from 'react'
import { ArrowRight, CirclePlay, FileSearch, Search, Waypoints } from 'lucide-react'
import { api } from './api'
import { ReadState, stamp, useRead, type Actions } from './GatewayControls'
import { sources, providers, scenes, usd, type Call, type Overview } from './Routing'

const bills: Record<string, string> = { unconfirmed: '待核对', estimated: '估算', not_sent: '未发往上游' }
type Ledger = { items: Call[], next_before: number | null, next_before_id: string | null }
const outcomes = { success: '成功', failed: '失败', pending: '处理中' }
const gates = { passed: '通过', failed: '未通过', unavailable: '缺少证据' }
type Sample = { scene: string, model: string, question: string, response: string, expected: string[], passed: boolean, selected: string, cost_cents: number }
type Trial = { scene: string, question: string, required: string[] }
type Comparison = {
  policy_version?: number, dataset?: 'custom' | 'builtin', dataset_digest?: string, routes?: Record<string, string>,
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
    <div className="row">
      {call.requested && <span className="tag">请求 {call.requested}</span>}
      {call.billing && <span className="tag">计费 · {bills[call.billing] ?? call.billing}</span>}
      {call.principal && <span className="tag">{call.principal.startsWith('key:') ? '虚拟密钥 · ' + call.principal.slice(-8) :
        call.provider === 'candidate' ? '评测候选' : '登录或服务身份'}</span>}
    </div>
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

/** 按服务端稳定游标分页，页内筛选账单与动态，跳转时保留完整请求标识。
 * @param props 含网关快照与首选编号字符串。@returns 调用和事件索引。@throws 无。
 */
export function Calls({ data, initial, actions }: { data: Overview, initial: string, actions: Actions }) {
  const [pages, setPages] = useState<string[]>([''])
  const path = '/api/gateway/billing?limit=50' + pages[pages.length - 1]
  const ledger = useRead<Ledger>(path, actions.revision)
  const page = ledger.data
  /** 使用服务端给出的双字段边界，避免同一时刻的账单漏项。@param next 是否查看更早一页的布尔值。@returns 无。@throws 无。 */
  function turn(next: boolean) {
    if (next && page?.next_before && page.next_before_id) {
      setPages([...pages, '&' + new URLSearchParams({ before: String(page.next_before), before_id: page.next_before_id })])
    } else if (!next && pages.length > 1) {
      setPages(pages.slice(0, -1))
    }
  }
  const [view, setView] = useState('calls')
  const [status, setStatus] = useState('')
  const [search, setSearch] = useState(initial)
  const [focus, setFocus] = useState(initial)
  const query = search.trim().toLowerCase()
  const calls = (page?.items ?? []).filter(
    /** 匹配请求状态及检索词。记录对象 c，返回匹配布尔值，无异常。 */
    c => (!status || c.status === status || (status === 'fallback' && c.fallback)) &&
      [c.id, c.model, c.requested, scenes[c.scene], providers[c.provider], c.reason].join(' ').toLowerCase().includes(query))
  const events = data.events.filter(
    /** 匹配路由动态关键词。记录对象 item，返回匹配布尔值，无异常。 */
    item => [item.call_id, item.detail, providers[item.provider], item.kind].join(' ').toLowerCase().includes(query))
  const selected = calls.find(
    /** 定位正在复核的请求。记录对象 c，返回匹配布尔值，无异常。 */
    c => c.id === focus) ?? calls[0]
  /** 在账单与动态间切换，防止上一页筛选隐藏目标。@param next 视图字符串。@param id 可选请求号。@returns 无。@throws 无。 */
  function change(next: string, id = '') {
    if (id || next !== view) setPages([''])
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
      </div><small>{view === 'calls' ? '当前页筛选 · 每页最多 50 笔' : '最近 100 条动态'}</small></div>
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
      {view === 'calls' ? (!page ? <ReadState {...ledger} retry={actions.reload} /> : calls.length ? <div className="table-wrap gw-table"><table>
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
      {view === 'calls' && page && <div className="between"><small>第 {pages.length} 页 · 匹配 {calls.length} 笔</small>
        <div className="actions"><button disabled={pages.length === 1 || ledger.loading} onClick={
          /** 回到更新的账单页。无参数，无返回值，无异常。 */
          () => turn(false)}>上一页</button>
          <button disabled={!page.next_before || !page.next_before_id || ledger.loading} onClick={
            /** 查看更早的账单页。无参数，无返回值，无异常。 */
            () => turn(true)}>下一页</button></div></div>}
    </section>
    {view === 'calls' && selected && <div id="bill" tabIndex={-1}><Bill call={selected} events={data.events.filter(
      /** 匹配当前账单关联事件。记录对象 item，返回匹配布尔值，无异常。 */
      item => item.call_id === selected.id)} /></div>}
  </>
}

/** 编排不超过一百条本地合成用例。@param props 提交函数与布尔锁。@returns 场景样本录入区。@throws 无。 */
function TrialEditor({ launch, busy }: { launch: (samples: Trial[]) => void, busy: boolean }) {
  const [rows, setRows] = useState([1])
  const [error, setError] = useState('')
  /** 分行提取断言词，保留每题所属场景。@param event 表单提交事件。@returns 无。@throws 无，错误就地展示。 */
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    const samples: Trial[] = []
    for (const id of rows) {
      const question = String(fields.get('q' + id)).trim()
      const required = String(fields.get('terms' + id)).split('\n').map(
        /** 去除每条断言两端空白。参数为单行文本字符串，返回整理后的字符串，无异常。 */
        word => word.trim()).filter(Boolean)
      if (!question || !required.length || required.length > 8 || required.some(
        /** 保持与服务端每条断言的长度一致。参数为断言字符串，返回是否超限，无异常。 */
        word => word.length > 512)) {
        setError('每题需包含问题和 1 至 8 条断言词，单条最多 512 字。')
        return
      }
      samples.push({ scene: String(fields.get('scene' + id)), question, required })
    }
    setError('')
    launch(samples)
  }
  return <details className="inset"><summary>自定义合成样本</summary>
    <form className="stack" onSubmit={submit}>
      {rows.map(
        /** 用稳定编号保留未删除行的输入。参数为行编号与索引数字，返回编辑行，无异常。 */
        (id, index) => <div className="toolbar" key={id}>
          <label className="field">第 {index + 1} 题场景<select name={'scene' + id} disabled={busy}>
            {Object.entries(scenes).map(
              /** 提供题目场景选项。参数为场景和名称元组，返回选项，无异常。 */
              ([scene, name]) => <option key={scene} value={scene}>{name}</option>)}</select></label>
          <label className="field">问题<textarea name={'q' + id} required disabled={busy} maxLength={512} rows={2} /></label>
          <label className="field">必要断言词（每行一个）<textarea name={'terms' + id} required disabled={busy} rows={2} /></label>
          {rows.length > 1 && <button disabled={busy} type="button" aria-label={'移除第 ' + (index + 1) + ' 题'} onClick={
            /** 移除指定样本。无参数，无返回值，无异常。 */
            () => setRows(rows.filter(
              /** 保留其他行。参数为行编号数字，返回是否保留，无异常。 */
              key => key !== id))}>移除</button>}
        </div>)}
      {error && <p role="alert" className="notice danger">{error}</p>}
      <div className="actions"><button type="button" disabled={busy || rows.length >= 100} onClick={
        /** 添加一题并分配独立编号。无参数，无返回值，无异常。 */
        () => setRows([...rows, Math.max(...rows) + 1])}>添加问题</button>
        <button disabled={busy} type="submit">运行自定义对照</button></div>
    </form>
  </details>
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
  /** 执行离线评测后按持久编号重新读取。@param samples 可选的合成样本数组。@returns 无返回值。@throws 无。 */
  function start(samples?: Trial[]) {
    void actions.run(
      /** 运行本地对照并定位报告。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const created = await api<Comparison>('/api/gateway/benchmark', { method: 'POST', body: samples ? JSON.stringify({ samples }) : undefined })
        setId(created.id)
        setScene('')
        setSelected('')
        return '已完成离线对照'
      })
  }
  /** 按已知编号重开本店历史报告。@param event 查询表单事件。@returns 无。@throws 无。 */
  function find(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setScene('')
    setSelected('')
    setId(String(new FormData(event.currentTarget).get('id')).trim())
    actions.reload()
  }
  return <>
    <section className="panel stack">
      <div className="panel-head"><div><h2>同集对照</h2><p>离线合成样本 · P03 门禁单独核验</p></div>
        <button className="primary" disabled={actions.busy || result.loading} onClick={
          /** 运行内置合成样本。无参数，无返回值，无异常。 */
          () => start()}><CirclePlay />运行本地对照</button></div>
      <TrialEditor launch={start} busy={actions.busy || result.loading} />
      <form className="toolbar" onSubmit={find}>
        <input type="search" required name="id" aria-label="对照编号" placeholder="输入已有对照编号" maxLength={96} />
        <button><FileSearch />读取报告</button>
      </form>
      {!report && <ReadState {...result} retry={actions.reload} />}
      {report && <>
        <div className="between"><span className="mono">{report.id}</span><span className={'badge ' + (report.gate === 'passed' ? 'success' : 'warning')}>P03 门禁 · {gates[report.gate]}</span></div>
        {report.dataset && <div className="inset stack">
          <strong>{report.dataset === 'custom' ? '自定义合成样本' : '内置合成样本'} · 策略 v{report.policy_version}</strong>
          <small className="mono">样本摘要 {report.dataset_digest}</small>
          {report.routes && <div className="row">{Object.entries(report.routes).map(
            /** 展示评测冻结的场景路由。参数为场景和模型字符串元组，返回标签，无异常。 */
            ([key, value]) => <span className="tag" key={key}>{scenes[key] ?? key} · {value}</span>)}</div>}
        </div>}
        <div className="between"><small>计费版本 {report.price_version} {report.gate_run && ' · 评测编号 ' + report.gate_run}</small>
          <select aria-label="对照场景" value={scene} onChange={
            /** 切换场景筛选。参数为值变更事件，无返回值，无异常。 */
            e => setScene(e.target.value)}><option value="">全部场景</option>
            {Object.entries(scenes).filter(
              /** 只列报告中真实存在的场景。参数为场景键值元组，返回是否可选，无异常。 */
              ([key]) => report.items.some(
                /** 比较样本场景。参数为结果行，返回是否匹配，无异常。 */
                row => row.scene === key)).map(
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
