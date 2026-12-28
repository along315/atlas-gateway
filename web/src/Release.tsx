import { useState, type FormEvent } from 'react'
import { GitPullRequest, Route, ShieldCheck } from 'lucide-react'
import { api } from './api'
import { ReadState, stamp, useRead } from './GatewayControls'
import { providers, scenes, sources, type ConsoleProps, type Overview } from './Routing'

const phases = { active: '可评测', exhausted: '次数耗尽', expired: '已过期', revoked: '已撤销', released: '已发布' }
type Candidate = {
  id: string, status: keyof typeof phases, version: number, secret_ref: string, remaining: number,
  source: keyof typeof sources, model_version: string, gate_run?: string, expires_at: string, models: Record<'atlas-lite' | 'atlas-pro', string>,
}

/** 修改本店自动路由，仅保存显式选择的逻辑档位。@param props 版本化概览、权限与控制器。@returns 场景策略表单。@throws 无。 */
export function SceneRoutes({ data, admin, actions }: ConsoleProps) {
  /** 使用快照版本提交，拒绝在冲突后重放。@param event 表单提交事件。@returns 无。@throws 无，错误由统一控制器显示。 */
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const payload = { ...Object.fromEntries(new FormData(event.currentTarget)), version: data.version }
    void actions.run(
      /** 更新自动分流策略。无参数，异步返回版本文本，接口失败抛出请求异常。 */
      async () => {
        const result = await api<{ version: number }>('/api/gateway/routes', { method: 'PUT', body: JSON.stringify(payload) })
        return '场景路由已发布 · v' + result.version
      })
  }
  return <section className="panel stack">
    <div className="panel-head"><h2><Route />场景路由</h2><span className="badge neutral">atlas-auto · v{data.version}</span></div>
    {data.routes ? <form key={data.version} className="toolbar" onSubmit={save}>
      {Object.entries(data.routes).map(
        /** 展示服务端实际路由。参数为场景和档位字符串元组，返回选择器，无异常。 */
        ([scene, model]) => <label key={scene} className="field">{scenes[scene] ?? scene}
          <select name={scene} defaultValue={model} disabled={!admin || actions.busy}>
            <option>atlas-lite</option><option>atlas-pro</option>
          </select></label>)}
      {admin && <button className="primary" disabled={actions.busy}>发布场景路由</button>}
    </form> : <p className="notice warning">当前服务未返回场景策略，请刷新后核对版本。</p>}
  </section>
}

/** 展示签收前经服务端冻结的档位、版本及预算。@param props 候选对象和当前概览。@returns 候选摘要。@throws 无。 */
function Details({ item, data }: { item: Candidate, data: Overview }) {
  return <div className="stack">
    <div className="between"><h3>{item.secret_ref} · {sources[item.source] ?? item.source}</h3>
      <span className="badge neutral">{phases[item.status]} · v{item.version}</span></div>
    <label>候选编号<input className="mono" value={item.id} readOnly onFocus={
      /** 便于复制候选编号给评测套件。参数为输入框焦点事件，无返回值，无异常。 */
      e => e.target.select()} /></label>
    <dl className="kv"><dt>atlas-lite</dt><dd className="mono">{item.models['atlas-lite']}</dd>
      <dt>atlas-pro</dt><dd className="mono">{item.models['atlas-pro']}</dd>
      <dt>部署指纹</dt><dd className="mono">{item.model_version}</dd>
      {item.gate_run && <><dt>签收报告</dt><dd className="mono">{item.gate_run}</dd></>}
      <dt>剩余调用</dt><dd>{item.remaining} 次</dd>
      <dt>到期时间</dt><dd>{stamp(item.expires_at)}</dd></dl>
    {item.version !== data.version && !['released', 'revoked', 'expired'].includes(item.status) &&
      <div className="notice warning">当前策略已变为 v{data.version}，请基于新版本重新创建候选。</div>}
  </div>
}

/** 管理未接业务流量的评测通道，凭证只交由网关签收。@param props 网关概览、权限与操作控制器。@returns 候选管理工作区。@throws 无。 */
export function Release({ data, admin, actions }: ConsoleProps) {
  const [selected, select] = useState('')
  const [confirm, setConfirm] = useState('')
  const query = useRead<{ items: Candidate[] }>('/api/gateway/candidates', actions.revision)
  const current = query.data?.items.find(
    /** 只在服务端最新候选集合内定位。参数为候选对象，返回是否选中，无异常。 */
    item => item.id === selected) ?? (selected ? undefined : query.data?.items[0])
  const locked = actions.busy || query.loading
  // 次数耗尽后仍可在有效期内签收，最终过期时间和报告有效性由网关统一复核。
  const enabled = current && ['active', 'exhausted'].includes(current.status)
  /** 创建带限额的新候选。@param event 表单提交事件。@returns 无。@throws 无，错误由控制器呈现。 */
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const payload = {
      version: data.version, secret_ref: String(form.get('secret_ref')).trim(),
      ttl_minutes: Number(form.get('ttl_minutes')), max_calls: Number(form.get('max_calls')),
    }
    void actions.run(
      /** 创建只供评测的凭据引用。无参数，异步返回提示，接口异常交给控制器。 */
      async () => {
        const result = await api<Candidate>('/api/gateway/candidates', { method: 'POST', body: JSON.stringify(payload) })
        setConfirm('')
        select(result.id)
        return '候选已创建 · 可在 P03 中按编号评测'
      })
  }
  /** 撤销当前确认的候选。@param id 候选标识字符串。@returns 无。@throws 无，错误由控制器呈现。 */
  function revoke(id: string) {
    void actions.run(
      /** 停止候选评测，不操作正式节点。无参数，异步返回提示，接口失败抛出错误。 */
      async () => {
        await api('/api/gateway/candidates/' + encodeURIComponent(id), { method: 'DELETE' })
        setConfirm('')
        return '候选已撤销'
      })
  }
  /** 以所选版本、候选和真实评测编号请求启用。@param event 表单提交事件。@returns 无。@throws 无，失败留在当前候选。 */
  function release(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!current || current.version !== data.version || !enabled || locked) return
    const fields = new FormData(event.currentTarget)
    const node = String(fields.get('provider'))
    const payload = {
      enabled: true, mode: 'external', version: current.version, secret_ref: current.secret_ref,
      candidate_id: current.id, gate_run: String(fields.get('gate_run')).trim(),
    }
    void actions.run(
      /** 只以网关复核结果确认发布。无参数，异步返回结果文本，接口异常交给控制器。 */
      async () => {
        const result = await api<{ version: number }>('/api/gateway/providers/' + node, { method: 'PUT', body: JSON.stringify(payload) })
        // 旧证据可能被服务接受为待签收提案。只有回读到同一候选和报告的可路由节点才显示启用。
        const snapshot = await api<Overview>('/api/gateway')
        const active = snapshot.providers.find(
          /** 以候选、报告和节点三者定位发布目标。参数为节点对象，返回是否命中，无异常。 */
          item => item.id === node && item.candidate_id === current.id && item.gate_run === payload.gate_run)
        if (!snapshot.ready || !active?.enabled || !active.eligible || active.gate_status !== 'released') {
          throw new Error('已提交签收，请核对目标节点状态，暂未确认可用。')
        }
        setConfirm('')
        return providers[node] + '已通过门禁并发布 · v' + result.version
      })
  }
  return <div className="stack">
    {admin && <section className="panel stack">
      <div className="panel-head"><h2><GitPullRequest />创建评测候选</h2><span className="badge info">策略 v{data.version}</span></div>
      <form className="toolbar" onSubmit={create} autoComplete="off">
        <label className="field">凭据引用<input required name="secret_ref" pattern="[a-zA-Z0-9_.\-]+" maxLength={64} placeholder="部署端配置的别名" /></label>
        <label className="field">有效期（分钟）<input type="number" name="ttl_minutes" required min={1} max={120} defaultValue={30} /></label>
        <label className="field">调用上限<input type="number" name="max_calls" min={1} max={500} required defaultValue={100} /></label>
        <button className="primary" disabled={locked || !query.data}>创建候选</button>
      </form>
      <small>只填部署别名。候选仅供 P03 评测，创建后不会接收业务流量。{data.shared?.source && '当前共享适配器 · shared · ' + sources[data.shared.source]}</small>
    </section>}
    <div className="split left-narrow">
      <section className="panel stack"><h2>候选记录</h2>
        {!query.data ? <ReadState {...query} retry={actions.reload} /> : !query.data.items.length ? <div className="empty">本店暂无评测候选</div> :
          <div className="list">{query.data.items.map(
            /** 列出本店评测候选。参数为候选对象，返回可选记录，无异常。 */
            item => <button key={item.id} className={'list-item' + (item === current ? ' active' : '')} disabled={locked}
              aria-pressed={item === current} onClick={
                /** 切换候选并取消旧确认。无参数，无返回值，无异常。 */
                () => { select(item.id); setConfirm('') }}>
              <strong>{item.secret_ref} · {phases[item.status]}</strong>
              <small className="mono">{item.id}</small><small>v{item.version} · 剩余 {item.remaining} 次</small>
            </button>)}</div>}
      </section>
      <section className="panel stack"><h2><ShieldCheck />P03 发布验收</h2>
        <p>在 P03 自建套件中选择网关目标，填写候选编号，使用离线断言或独立共享裁判。两档模型都通过后，在这里提交同一份评测编号。</p>
        {current && <Details item={current} data={data} />}
        {admin && enabled && current && <>
          {current.version === data.version && <form className="inset form-grid" key={current.id} onSubmit={release}>
            <label>目标节点<select name="provider" required disabled={locked}>
              {data.providers.map(
                /** 列出可发布节点。参数为节点对象，返回选项，无异常。 */
                node => <option key={node.id} value={node.id}>{node.name}{node.enabled ? ' · 替换现配置' : ''}</option>)}</select></label>
            <label>P03 评测编号<input name="gate_run" autoComplete="off" required maxLength={96} pattern="[a-zA-Z0-9_\-]+" disabled={locked} /></label>
            <div className="form-actions"><button className="primary" disabled={locked || Boolean(confirm)}>核验并启用</button></div>
          </form>}
          <div className="actions">{confirm === current.id ? <>
            <button disabled={locked} onClick={
              /** 取消候选撤销操作。无参数，无返回值，无异常。 */
              () => setConfirm('')}>取消</button>
            <button className="danger" disabled={locked} onClick={
              /** 确认撤销选中候选。无参数，无返回值，无异常。 */
              () => revoke(current.id)}>确认撤销候选</button>
          </> : <button disabled={locked} onClick={
            /** 启动行内撤销确认。无参数，无返回值，无异常。 */
            () => setConfirm(current.id)}>撤销候选</button>}</div>
        </>}
      </section>
    </div>
  </div>
}
