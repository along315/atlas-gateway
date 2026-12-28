import { useState, type CSSProperties, type FormEvent } from 'react'
import { Activity, ArrowRight, ChevronRight, CircleDollarSign, GitFork, Play, Server, ServerCog, SlidersHorizontal, Zap } from 'lucide-react'
import { api } from './api'
import { receive, StreamResult, type Delivery } from './Stream'
import { newId, stamp, type Actions } from './GatewayControls'

export const scopes = { shop: '店铺', model: '逻辑模型', key: '调用身份' }
export const modes = { offline: '离线模式', external: '外部模式', mixed: '混合模式' }
export const sources = { ...modes, cli: '本地 CLI', appkey: 'AppKey', upstream: '外部服务' }
type Source = keyof typeof sources
export const scenes: Record<string, string> = { general: '常规咨询', writing: '内容写作', complaint: '投诉安抚' }
export const models = ['atlas-auto', 'atlas-lite', 'atlas-pro']
export const providers: Record<string, string> = { primary: '主供应商', backup: '备用供应商', candidate: '评测候选' }
const states = { closed: '正常', open: '已熔断', half_open: '恢复探测' }
export type Quota = { scope: keyof typeof scopes, rpm: number, rpm_used: number, monthly: number, monthly_used: number }
export type Provider = {
  id: string, name: string, mode: 'offline' | 'external', secret_ref: string, state: keyof typeof states,
  failures: number, retry_at: string | null, enabled: boolean, remaining: number, gate_run?: string,
  source?: Source, eligible?: boolean, candidate_id?: string, gate_status?: string,
}
export type Call = {
  requested?: string, billing?: string, principal?: string,
  id: string, scene: string, model: string, provider: string, status: 'success' | 'failed' | 'pending', reason: string,
  cost_cents: number | null, tokens: number | null, fallback: boolean, created_at: string, version: number, price_version: string | null,
  source?: Source, attempts: { provider: string, mode: keyof typeof modes, source?: Source, latency_ms: number, tokens: number | null, cost_cents: number | null, reason: string, billing: string, upstream_model?: string, revision?: string, channel?: string }[],
}
export type Overview = {
  routes?: Record<string, string>,
  mode: keyof typeof modes, profile: 'demo' | 'production', ready: boolean, version: number, providers: Provider[], quotas: Quota[],
  keys: { id: string, name: string, model: string, active: boolean }[],
  source?: Source, shared?: { source?: Source, model?: string, error?: string },
  stats: { requests: number, success: number, cost_cents: number, external_cost_cents?: number, fallbacks: number, unpriced?: number }, calls: Call[],
  events: { id: string, kind: string, provider: string, detail: string, created_at: string, call_id?: string }[],
  tools: { name: string, risk: string }[],
}
export type ConsoleProps = { data: Overview, admin: boolean, actions: Actions }
type Completion = {
  id: string, model: string, choices: { message: { content: string } }[], usage?: { total_tokens?: number },
  gateway: { provider: string, scene: string, fallback: boolean, mode: keyof typeof modes, source?: Source, cost_cents: number | null, policy_version: number, billing: string, revision?: string, channel?: string },
}

/** 将 USD 整数分格式化为两位美元金额。@param cents 分值数字。@returns 美元字符串。@throws 无。 */
export function usd(cents: number | null) {
  if (cents == null || !Number.isFinite(cents)) return '费用待核对'
  return '$' + (cents / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

/** 对低于百分之一的用量保留有效提示。@param count 已用数字。@param limit 上限数字。@returns 百分比文本。@throws 无。 */
function ratio(count: number, limit: number) {
  const value = count / limit * 100
  return value > 0 && value < 0.1 ? '<0.1%' : Number(value.toFixed(1)) + '%'
}

/** 发布供应商设置，禁用和离线时不附凭据引用。@param props 操作控制器、供应商快照、数字版本与关闭函数。@returns 配置表单。@throws 无。 */
function ProviderSettings({ actions, provider, version, close, production, shared }: {
  actions: Actions, provider: Provider, version: number, close: () => void, production: boolean, shared: Overview['shared'],
}) {
  const [enabled, setEnabled] = useState(!production && provider.enabled)
  const [mode, setMode] = useState<string>(production ? 'external' : provider.mode)
  /** 仅接受已部署的别名。@param e 表单事件。@returns 无。@throws 无，更新失败由控制器显示。 */
  function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const secret_ref = String(new FormData(e.currentTarget).get('ref') ?? '').trim()
    void actions.run(
      /** 发布带版本校验的节点配置。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const result = await api<{ version: number }>('/api/gateway/providers/' + provider.id, {
          method: 'PUT', body: JSON.stringify({ version, enabled, mode, secret_ref }),
        })
        close()
        return '路由策略已发布 · v' + result.version
      })
  }
  return <form className="inset form-grid" onSubmit={save}>
    <div className="between full"><h3>配置{provider.name}</h3>{production ? <strong>停用节点</strong> : <label className="check">
      <input type="checkbox" disabled={actions.busy} checked={enabled} onChange={
        /** 更改节点启用状态。参数为值变更事件，无返回值，无异常。 */
        e => setEnabled(e.target.checked)} />启用节点</label>}</div>
    <label>运行模式<select disabled={production || actions.busy} value={mode} onChange={
      /** 切换节点接入模式。参数为值变更事件，无返回值，无异常。 */
      e => setMode(e.target.value)}>
      {!production && <option value="offline">离线模式</option>}<option value="external">外部模式</option></select></label>
    {enabled && mode === 'external' && <label>凭据引用<input name="ref" required pattern="[a-zA-Z0-9_.\-]+" maxLength={64}
      autoComplete="off" placeholder="部署别名" defaultValue={provider.secret_ref || (shared?.source ? 'shared' : '')} />
      <small>{shared?.source ? 'shared · ' + sources[shared.source] + ' · ' + shared.model : shared?.error} · 启用须通过 P03 门禁</small></label>}
    <div className="form-actions"><button type="button" disabled={actions.busy} onClick={close}>取消</button>
      <button type="submit" className={production ? 'danger' : 'primary'} disabled={actions.busy}>{production ? '确认停用' : '保存路由'}</button></div>
  </form>
}

/** 展示主备选择链、熔断状态及离线故障演练。@param props 总览、管理权限和操作控制器。@returns 路由卡片。@throws 无。 */
function Routes({ data, admin, actions, release }: ConsoleProps & { release: () => void }) {
  const [editing, setEditing] = useState('')
  const [source, setSource] = useState('')
  const [count, setCount] = useState(3)
  const offline = data.providers.filter(
    /** 选择已启用的离线节点。记录对象 item，返回匹配布尔值，无异常。 */
    item => item.mode === 'offline' && item.enabled && item.eligible !== false)
  const target = offline.find(
    /** 匹配演练目标。记录对象 item，返回匹配布尔值，无异常。 */
    item => item.id === source) ?? offline[0]
  const active = data.providers.find(
    /** 匹配正在编辑的供应商。记录对象 item，返回匹配布尔值，无异常。 */
    item => item.id === editing)
  /** 将演练次数提交至当前离线节点。@returns 无参数，无返回值。@throws 无。 */
  function fault() {
    void actions.run(
      /** 设置离线故障次数。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const result = await api<{ remaining: number }>('/api/gateway/providers/' + target.id + '/fault', {
          method: 'POST', body: JSON.stringify({ count }),
        })
        return target.name + (result.remaining ? '接下来将模拟 ' + result.remaining + ' 次失败' : '已清除待模拟故障')
      })
  }
  return <section className="panel stack">
    <div className="panel-head"><h2><GitFork />供应商路由</h2><span className="badge neutral">策略 v{data.version}</span></div>
    <div className="route-flow">{data.providers.map(
      /** 展示主备节点和健康状态。记录对象 node 和数字索引 i，返回界面节点，无异常。 */
      (node, i) => {
        const tone = !node.enabled ? 'neutral' : node.state === 'open' ? 'danger' : node.eligible === false ? 'neutral' : node.failures ? 'warning' : 'success'
        return <div key={node.id} className="gw-step">
          {i > 0 && <ChevronRight className="gw-arrow" size={20} />}
          <div className={'node ' + (active === node ? 'active' : tone)}>
            <div className="between wide"><strong><Server size={17} /> {node.name}</strong>
              <span className={'status ' + tone}>{node.enabled ? node.eligible === false && node.state === 'closed' ? '未就绪' : node.state === 'closed' && node.failures ? '异常' : states[node.state] : '停用'}</span></div>
            <small>{sources[node.source ?? node.mode]}{node.secret_ref && ' · ' + node.secret_ref}
              {node.enabled && node.state === 'closed' && node.eligible === false && (node.mode === 'offline' ? ' · 不参与路由' : ' · 待重新发布')}</small>
            <div className="between wide"><span>连续失败 <b>{node.failures}</b> 次</span>
              {admin && (data.profile === 'demo' || node.enabled) && <button className="link" disabled={actions.busy} aria-label={(data.profile === 'production' ? '停用' : '配置') + node.name}
                onClick={
                  /** 展开或收起节点设置。无参数，无返回值，无异常。 */
                  () => setEditing(active === node ? '' : node.id)}><ServerCog />{data.profile === 'production' ? '停用' : '配置'}</button>}</div>
            {node.gate_run && <small className="mono">评测 {node.gate_run}</small>}
            {data.profile === 'demo' && Boolean(node.remaining) && <span className="badge warning">剩余故障 {node.remaining} 次</span>}
            {node.retry_at && <small>探测时间 {stamp(node.retry_at)}</small>}
          </div>
        </div>
      })}</div>
    {active && <ProviderSettings key={active.id + data.version} provider={active} shared={data.shared} production={data.profile === 'production'} version={data.version} actions={actions} close={
      /** 关闭路由编辑区。无参数，无返回值，无异常。 */
      () => setEditing('')} />}
    {admin && data.profile === 'production' && <button disabled={actions.busy} onClick={release}>评测并发布节点<ArrowRight /></button>}
    {admin && data.profile === 'demo' && target && <div className="toolbar gw-drill">
      <span><Zap size={15} /> 离线演练</span>
      <select aria-label="故障节点" value={target.id} onChange={
        /** 切换演练目标。参数为值变更事件，无返回值，无异常。 */
        e => setSource(e.target.value)}>
        {offline.map(
          /** 生成可演练的节点选项。记录对象 p，返回界面节点，无异常。 */
          p => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
      <select aria-label="连续失败次数" value={count} onChange={
        /** 将故障次数转为数字。参数为值变更事件，无返回值，无异常。 */
        e => setCount(Number(e.target.value))}>
        {[3, 2, 1, 0].map(
          /** 生成注入次数选项。数字参数 n，返回界面节点，无异常。 */
          n => <option key={n} value={n}>{n ? '失败 ' + n + ' 次' : '清除故障'}</option>)}</select>
      <button disabled={actions.busy} onClick={fault}>{count ? '注入故障' : '清除故障'}</button>
    </div>}
  </section>
}

/** 以同一窗口对比三层用量，百分比和原始分母同时可见。@param props 当前配额数组。@returns 配额面板。@throws 无。 */
export function QuotaMeters({ quotas, caption = '按当前身份与 atlas-auto 统计' }: { quotas: Quota[], caption?: string }) {
  const [monthly, setMonthly] = useState(false)
  return <section className="panel stack">
    <div className="panel-head"><h2><SlidersHorizontal />三级配额</h2>
      <div className="segmented">{[false, true].map(
        /** 展示配额时间窗口。布尔参数 m 表示月度，返回界面节点，无异常。 */
        m => <button key={String(m)} aria-pressed={m === monthly}
          className={m === monthly ? 'active' : ''} onClick={
            /** 切换统计窗口。无参数，无返回值，无异常。 */
            () => setMonthly(m)}>{m ? '本月' : '每分钟'}</button>)}</div></div>
    {quotas.map(
      /** 绘制当前层级的用量环。记录对象 quota，返回界面节点，无异常。 */
      quota => {
        const limit = monthly ? quota.monthly : quota.rpm
        const used = monthly ? quota.monthly_used : quota.rpm_used
        return <div className="gw-meter" key={quota.scope}>
          <div className={'ring ' + (used >= limit ? 'danger' : used / limit >= 0.8 ? 'warning' : 'success')}
            style={{ '--value': used / limit * 100 } as CSSProperties}><strong>{ratio(used, limit)}</strong></div>
          <div><strong>{scopes[quota.scope]}</strong><p><b>{used.toLocaleString()}</b> / {limit.toLocaleString()} 次</p></div>
        </div>
      })}
    <small>{caption}</small>
  </section>
}

/** 提交受控测试请求，返回实际路由、响应及账单入口。@param props 操作控制器、当前模式和查看账单方法。@returns 调用表单与业务响应。@throws 无。 */
function Probe({ actions, mode, inspect }: { actions: Actions, mode: Overview['mode'], inspect: (id: string) => void }) {
  const [delivery, setDelivery] = useState<Delivery>()
  const [response, setResponse] = useState<Completion>()
  const [consent, setConsent] = useState(false)
  const [text, setText] = useState(mode === 'offline' ? '我想了解远行服务包，如何联系专属客服？' : '')
  /** 通过同源会话调用标准接口，不自动重放。@param e 表单事件。@returns 无。@throws 无，失败由控制器提示。 */
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = new FormData(e.currentTarget)
    const scene = String(form.get('scene') ?? '')
    const stream = form.has('stream')
    setResponse(undefined)
    setDelivery(undefined)
    setConsent(false)
    void actions.run(
      /** 提交试调并接收实际路由证据。无参数，异步无返回值，接口异常交由控制器处理。 */
      async () => {
        const headers = new Headers({ 'Idempotency-Key': newId() })
        if (scene) headers.set('X-Atlas-Scene', scene)
        const body = JSON.stringify({
          model: form.get('model'), messages: [{ role: 'user', content: text.trim() }], stream,
          ...(stream ? { stream_options: { include_usage: true } } : {}),
        })
        const init = { method: 'POST', headers, body }
        if (stream) await receive(init, setDelivery)
        else setResponse(await api<Completion>('/api/v1/chat/completions', init))
      })
  }
  return <section className="panel stack">
    <div className="panel-head"><h2><Play />模型试调</h2><small className="mono">POST /api/v1/chat/completions</small></div>
    <form className="stack" onSubmit={submit} onChange={
      /** 清除上一轮试调响应。参数为表单变更事件，无返回值，无异常。 */
      e => {
        setResponse(undefined)
        setDelivery(undefined)
        // 修改消息或调用选项后重新征得本次外部调用的费用确认。
        if (!(e.target instanceof HTMLInputElement && e.target.name === 'consent')) setConsent(false)
      }}>
      <div className="form-grid">
        <label>逻辑模型<select name="model" disabled={actions.busy}>{models.map(
          /** 列出逻辑模型。字符串参数 m，返回界面节点，无异常。 */
          m => <option key={m}>{m}</option>)}</select></label>
        <label>业务场景<select name="scene" disabled={actions.busy}><option value="">自动识别</option>
          {Object.entries(scenes).map(
            /** 列出场景建议。参数为字段元组 [key, label]，返回界面节点，无异常。 */
            ([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      </div>
      <label>用户消息<textarea required maxLength={16384} disabled={actions.busy} value={text} rows={2} onChange={
        /** 更新本次用户消息。参数为值变更事件，无返回值，无异常。 */
        e => setText(e.target.value)} /></label>
      <label className="check"><input name="stream" type="checkbox" disabled={actions.busy} />流式接收</label>
      <div className="between">{mode === 'offline' ? <small>使用离线适配器，计入配额和模拟费用</small> :
        <label className="check"><input type="checkbox" name="consent" disabled={actions.busy} required checked={consent} onChange={
          /** 仅对单次试调授权。参数为勾选事件，无返回值，无异常。 */
          e => setConsent(e.target.checked)} />确认调用可能计费的外部服务</label>}
        <button type="submit" className="primary" disabled={actions.busy || !text.trim() || (mode !== 'offline' && !consent)}>发起调用<ArrowRight /></button></div>
    </form>
    {delivery && <StreamResult delivery={delivery} busy={actions.busy} inspect={inspect} />}
    {response && <div className="inset stack" aria-live="polite">
      <div className="between"><h3>{providers[response.gateway.provider]} · {response.model}</h3>
        <span className={'badge ' + (response.gateway.fallback ? 'warning' : 'success')}>{response.gateway.fallback ? '备用路由' : '主路由'}</span></div>
      <p className="prose">{response.choices[0].message.content}</p>
      <div className="between"><small>{sources[response.gateway.source ?? response.gateway.mode]} · {scenes[response.gateway.scene]} · {response.usage?.total_tokens === undefined ? '用量待核对' : (response.gateway.mode === 'offline' ? '估算 ' : '') + response.usage.total_tokens + ' Token'} · {usd(response.gateway.cost_cents)}
        {response.gateway.revision && ' · ' + response.gateway.revision}{response.gateway.channel && ' · ' + response.gateway.channel}</small>
        <button className="link" onClick={
          /** 定位试调账单。无参数，无返回值，无异常。 */
          () => inspect(response.id)}>查看本次调用<ArrowRight /></button></div>
    </div>}
  </section>
}

/** 汇总路由、用量、试调与近期事件。@param props 总览数据、权限、控制器和定位函数。@returns 网关首页。@throws 无。 */
export function Routing(props: ConsoleProps & { inspect: (id: string) => void, release: () => void }) {
  const { data, actions, inspect } = props
  const { stats } = data
  return <>
    <div className="stats gw-stats">
      <div className="stat"><Activity /><span>累计请求</span><strong>{stats.requests.toLocaleString()}</strong></div>
      <div className="stat"><Server /><span>成功请求</span><strong>{stats.success.toLocaleString()}</strong></div>
      <div className="stat"><GitFork /><span>备用路由</span><strong>{stats.fallbacks.toLocaleString()}</strong></div>
      <div className="stat"><CircleDollarSign /><span>{data.profile === 'demo' && data.mode === 'offline' ? '离线估算' : '外部估算'} · USD</span>
        <strong>{data.profile === 'demo' && data.mode === 'offline' ? usd(stats.cost_cents) : usd(stats.external_cost_cents ?? null)}</strong></div>
    </div>
    {(Boolean(stats.unpriced) || data.mode !== 'offline' || Boolean(stats.external_cost_cents)) && <div className="notice info between">
      <span>外部估算 {usd(stats.external_cost_cents ?? null)} · 模拟费用 {usd(stats.cost_cents)}</span>
      <span>未定价或待核对 {stats.unpriced ?? '—'} 笔</span></div>}
    <div className="gateway-layout">
      <div className="stack"><Routes {...props} />
        {!data.ready || (data.profile === 'production' && data.mode !== 'external') ? <section className="panel stack">
          <h2>网关未就绪</h2><div className="notice warning">{props.admin ? '请在候选发布中完成评测并启用供应商。' : '尚无启用的供应商，请联系管理员。'}</div>
        </section> : <Probe key={data.version + data.mode} actions={actions} mode={data.mode} inspect={inspect} />}</div>
      <div className="stack"><QuotaMeters quotas={data.quotas} />
        <section className="panel"><div className="panel-head"><h2>路由动态</h2><button className="link" onClick={
          /** 打开全部调用记录。无参数，无返回值，无异常。 */
          () => inspect('')}>全部记录<ArrowRight /></button></div>
          {data.events.length ? <ol className="timeline">{data.events.slice(0, 4).map(
            /** 展示最近路由动态。记录对象 item，返回界面节点，无异常。 */
            item =>
              <li key={item.id} className={['failure', 'open', 'unavailable'].includes(item.kind) ? 'danger' : 'info'}>
                <strong>{providers[item.provider] ?? '网关'}</strong><time>{stamp(item.created_at)}</time><p>{item.detail}</p>
              </li>)}</ol> : <div className="empty">尚无路由变更或故障</div>}</section>
      </div>
    </div>
  </>
}
