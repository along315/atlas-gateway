import { useState, type FormEvent } from 'react'
import { Check, Copy, History, KeyRound, Plus, ShieldOff } from 'lucide-react'
import { api } from './api'
import { ReadState, stamp, useRead, type Actions } from './GatewayControls'
import { SceneRoutes } from './Release'
import { modes, models, scenes, scopes, QuotaMeters, type ConsoleProps, type Provider, type Quota } from './Routing'

type Version = {
  version: number, reason: string, created_at: string,
  policy: { routes?: Record<string, string>, providers: Record<string, Provider>, quotas: Record<Quota['scope'], Quota> },
}

/** 编辑单一层级的两个配额。@param props 控制器、配额对象和数字版本。@returns 额度表单。@throws 无。 */
function ChangeQuota({ quota, version, actions }: { quota: Quota, version: number, actions: Actions }) {
  /** 以原版本应用限额，保留用量。@param e 表单提交事件。@returns 无。@throws 无，冲突显示在统一提示区。 */
  function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const data = new FormData(e.currentTarget)
    const payload = { version, scope: quota.scope, rpm: Number(data.get('rpm')), monthly: Number(data.get('monthly')) }
    void actions.run(
      /** 发布当前层级配额。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const response = await api<{ version: number }>('/api/gateway/quotas', { method: 'PUT', body: JSON.stringify(payload) })
        return scopes[quota.scope] + '配额已更新 · v' + response.version
      })
  }
  return <form className="form-grid" onSubmit={save}>
    <label>每分钟请求数<input type="number" name="rpm" required min={1} max={1000000} defaultValue={quota.rpm} /></label>
    <label>每月请求数<input type="number" name="monthly" required min={1} max={1000000000} defaultValue={quota.monthly} /></label>
    <div className="form-actions"><button type="reset" disabled={actions.busy}>还原</button>
      <button type="submit" className="primary" disabled={actions.busy}>保存配额</button></div>
  </form>
}

/** 只在当前组件内保留新密钥，收起后无恢复入口。@param props 新密钥字符串及销毁回调。@returns 一次性凭据区域。@throws 无。 */
function Issued({ value, dismiss }: { value: string, dismiss: () => void }) {
  const [hint, setHint] = useState('')
  /** 经用户手势复制，失败时提供手工选择。@returns 无参数，返回异步空值。@throws 无。 */
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setHint('已复制到剪贴板')
    } catch {
      setHint('浏览器未允许复制，请手动选择密钥。')
    }
  }
  return <div className="inset stack">
    <h3>新密钥仅显示一次</h3><input aria-label="新虚拟密钥" className="mono" readOnly value={value} onFocus={
      /** 选择新签发的凭据。参数为焦点事件，无返回值，无异常。 */
      e => e.target.select()} />
    <div className="between"><span role="status">{hint}</span><div className="actions">
      <button onClick={copy}><Copy />复制</button><button onClick={dismiss}><Check />已保存，关闭</button></div></div>
  </div>
}

/** 管理逻辑模型凭据与撤销确认。@param props 网关快照、管理员标志和操作控制器。@returns 虚拟密钥面板。@throws 无。 */
function Credentials({ data, admin, actions }: ConsoleProps) {
  const [issued, setIssued] = useState<{ key: string, id: string }>()
  const [confirm, setConfirm] = useState('')
  /** 为指定逻辑模型签发新凭据。@param e 表单提交事件。@returns 无。@throws 无。 */
  function issue(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const payload = Object.fromEntries(new FormData(e.currentTarget))
    void actions.run(
      /** 签发并暂存一次性凭据。无参数，异步无返回值，接口异常交由控制器处理。 */
      async () => {
        const created = await api<{ key: string, id: string }>('/api/gateway/keys', {
          method: 'POST', body: JSON.stringify(payload),
        })
        setIssued(created)
      })
  }
  /** 撤销选中的本店密钥并清除暂存值。@param id 密钥编号字符串。@returns 无。@throws 无。 */
  function revoke(id: string) {
    void actions.run(
      /** 撤销当前凭据并清理局部明文。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        await api('/api/gateway/keys/' + encodeURIComponent(id), { method: 'DELETE' })
        if (issued?.id === id) setIssued(undefined)
        setConfirm('')
        return '密钥已撤销'
      })
  }
  return <section className="panel stack">
    <div className="panel-head"><h2><KeyRound />虚拟密钥</h2><small>按逻辑模型授权</small></div>
    {admin && (issued ? <Issued value={issued.key} dismiss={
      /** 销毁暂存明文。无参数，无返回值，无异常。 */
      () => setIssued(undefined)} /> :
      <form className="toolbar" onSubmit={issue}>
        <label className="field">用途名称<input required name="name" placeholder="例如：咨询服务" maxLength={64} /></label>
        <label className="field">授权模型<select name="model">{models.map(
          /** 生成逻辑模型选项。字符串参数 model，返回界面节点，无异常。 */
          model => <option key={model}>{model}</option>)}</select></label>
        <button className="primary" disabled={actions.busy}><Plus />创建密钥</button>
      </form>)}
    {data.keys.length ? <div className="table-wrap"><table><thead><tr><th>用途名称</th><th>模型</th><th>状态</th><th>编号</th>{admin && <th>操作</th>}</tr></thead>
      <tbody>{data.keys.map(
        /** 展示密钥状态和撤销入口。记录对象 item，返回界面节点，无异常。 */
        item => <tr key={item.id}><td className="wrap">{item.name}</td><td>{item.model}</td>
          <td><span className={'status ' + (item.active ? 'success' : 'neutral')}>{item.active ? '有效' : '已撤销'}</span></td><td className="mono">{item.id}</td>
          {admin && <td>{item.active && (confirm === item.id ? <div className="row-actions">
            <button className="small danger" disabled={actions.busy} onClick={
              /** 执行已确认的撤销。无参数，无返回值，无异常。 */
              () => revoke(item.id)}>确认撤销</button>
            <button className="small" onClick={
              /** 放弃撤销。无参数，无返回值，无异常。 */
              () => setConfirm('')}>返回</button></div>
            : <button className="link danger" onClick={
              /** 请求撤销确认。无参数，无返回值，无异常。 */
              () => setConfirm(item.id)}><ShieldOff />撤销</button>)}</td>}
        </tr>)}</tbody></table></div> : <div className="empty">尚未签发虚拟密钥</div>}
  </section>
}

/** 从本店凭据或登录身份查询具体的三级用量。@param props 网关快照和操作控制器。@returns 查询选择器与配额统计。@throws 无。 */
function Usage({ data, actions }: ConsoleProps) {
  const [selected, setSelected] = useState('')
  const [model, setModel] = useState('atlas-auto')
  const credential = data.keys.find(
    /** 只接受本次回读仍可见的凭据。参数为凭据摘要对象，返回匹配布尔值，无异常。 */
    item => item.id === selected)
  const target = credential?.model ?? model
  const params = new URLSearchParams({ model: target })
  if (credential) params.set('key_id', credential.id)
  const query = useRead<{ items: Quota[] }>('/api/gateway/quotas?' + params, actions.revision)
  return <div className="stack">
    <div className="panel form-grid">
      <label>查询身份<select value={credential?.id ?? ''} onChange={
        /** 切换密钥并采用其授权模型。参数为选择变更事件，无返回值，无异常。 */
        e => setSelected(e.target.value)}><option value="">当前登录身份</option>
        {data.keys.map(
          /** 只显示用途和截短编号，不处理凭据值。参数为密钥摘要，返回选项，无异常。 */
          item => <option key={item.id} value={item.id}>{item.name} · {item.id.slice(-8)}{!item.active && ' · 已撤销'}</option>)}
      </select></label>
      <label>配额模型<select value={target} disabled={Boolean(credential)} onChange={
        /** 切换当前登录身份的查询模型。参数为选择变更事件，无返回值，无异常。 */
        e => setModel(e.target.value)}>{models.map(
          /** 生成可查询的档位。参数为逻辑模型名字符串，返回选项，无异常。 */
          name => <option key={name}>{name}</option>)}</select></label>
    </div>
    {query.data ? <QuotaMeters quotas={query.data.items} caption={(credential?.name ?? '当前登录身份') + ' · ' + target} /> :
      <ReadState {...query} retry={actions.reload} />}
  </div>
}

/** 组合当前用量、层级编辑和凭据生命周期。@param props 网关快照、管理员标志和控制器。@returns 配额管理页。@throws 无。 */
export function Limits(props: ConsoleProps) {
  const { data, admin, actions } = props
  const [scope, setScope] = useState('shop')
  const quota = data.quotas.find(
    /** 匹配所选额度层级。记录对象 q，返回匹配布尔值，无异常。 */
    q => q.scope === scope) ?? data.quotas[0]
  return <>
    <div className="gateway-layout"><section className="panel stack">
      <div className="panel-head"><h2>配额策略</h2><span className="badge info">v{data.version}</span></div>
      <div className="tabs">{data.quotas.map(
        /** 渲染额度层级页签。记录对象 row，返回界面节点，无异常。 */
        row => <button key={row.scope} className={row === quota ? 'active' : ''}
          aria-pressed={row === quota} onClick={
            /** 选择配额层级。无参数，无返回值，无异常。 */
            () => setScope(row.scope)}>{scopes[row.scope]}</button>)}</div>
      {admin ? <ChangeQuota key={scope + data.version} quota={quota} version={data.version} actions={actions} /> :
        <dl className="kv"><dt>每分钟请求数</dt><dd>{quota.rpm}</dd><dt>每月请求数</dt><dd>{quota.monthly}</dd></dl>}
      <small>每次请求同时检查三层上限，任一层超额即拒绝。修改额度不会清零已用次数。</small>
    </section><Usage {...props} /></div>
    <Credentials {...props} />
  </>
}

/** 展示历史配置并按当前版本重新发布。@param props 操作控制器、管理员标志及当前快照。@returns 版本索引与详情。@throws 无。 */
export function Versions({ actions, admin, data }: ConsoleProps) {
  const [confirm, setConfirm] = useState('')
  const history = useRead<{ items: Version[] }>('/api/gateway/versions', actions.revision)
  const [selected, setSelected] = useState(0)
  const snapshot = history.data?.items.find(
    /** 匹配所选策略版本。记录对象 row，返回匹配布尔值，无异常。 */
    row => row.version === selected) ?? history.data?.items[0]
  /** 让服务端重新验证门禁并生成新版本，不回滚历史用量。@param version 目标版本数字。@returns 无。@throws 无。 */
  function restore(version: number) {
    setConfirm('')
    void actions.run(
      /** 根据快照生成新策略版本。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const result = await api<{ version: number }>('/api/gateway/versions/' + version + '/restore', {
          method: 'POST', body: JSON.stringify({ version: data.version }),
        })
        setSelected(result.version)
        return '已按 v' + version + ' 的配置发布 v' + result.version
      })
  }
  return <div className="stack"><SceneRoutes {...{ actions, admin, data }} />
    {!history.data ? <ReadState {...history} retry={actions.reload} /> : !snapshot ? <div className="empty">没有已归档的版本</div> :
    <div className="split left-narrow">
    <section className="panel stack"><div className="panel-head"><h2><History />策略变更</h2><small>最近 100 条</small></div>
      <div className="list">{history.data.items.map(
        /** 展示历史版本索引。记录对象 item，返回界面节点，无异常。 */
        item => <button className={'list-item' + (snapshot === item ? ' active' : '')}
          key={item.version} aria-pressed={snapshot === item} onClick={
            /** 切换快照并取消上次确认。无参数，无返回值，无异常。 */
            () => { setSelected(item.version); setConfirm('') }}>
          <strong>v{item.version} · {item.reason}</strong><small>{stamp(item.created_at)}</small></button>)}</div>
    </section>
    <section className="panel stack"><h2>v{snapshot.version} 策略快照</h2>
      <div className="grid-2">{Object.entries(snapshot.policy.providers).map(
        /** 展示供应商存档。参数为字段元组 [key, node]，返回界面节点，无异常。 */
        ([key, node]) => <div className="inset" key={key}>
          <h3>{node.name}</h3><p>{modes[node.mode]} · {node.enabled ? '启用' : '停用'}</p>
          {node.secret_ref && <p>凭据引用 {node.secret_ref}</p>}{node.gate_run && <p>评测编号 {node.gate_run}</p>}</div>)}</div>
      {snapshot.policy.routes && <div className="row">{Object.entries(snapshot.policy.routes).map(
        /** 按归档快照展示历史路线。参数为场景名和模型名元组，返回标签，无异常。 */
        ([scene, model]) => <span className="tag" key={scene}>{scenes[scene] ?? scene} · {model}</span>)}</div>}
      <div className="table-wrap"><table><thead><tr><th>层级</th><th>每分钟</th><th>每月</th></tr></thead>
        <tbody>{Object.entries(snapshot.policy.quotas).map(
          /** 展示配额存档。参数为字段元组 [key, limits]，返回界面节点，无异常。 */
          ([key, limits]) => <tr key={key}><td>{scopes[key as Quota['scope']]}</td>
            <td>{limits.rpm.toLocaleString()}</td><td>{limits.monthly.toLocaleString()}</td></tr>)}</tbody>
      </table></div>
      {admin && snapshot.version < data.version && <div className="between">
        <small>重新发布会保留当前用量和账单，并复核外部供应商门禁。</small>
        {confirm === snapshot.version + ':' + data.version ? <div className="actions"><button onClick={
          /** 取消重新发布。无参数，无返回值，无异常。 */
           () => setConfirm('')}>取消</button>
          <button className="primary" disabled={actions.busy || history.loading} onClick={
            /** 应用选定快照。无参数，无返回值，无异常。 */
            () => restore(snapshot.version)}>确认发布</button></div> :
          <button disabled={actions.busy || history.loading} onClick={
            /** 发起重新发布确认。无参数，无返回值，无异常。 */
            () => setConfirm(snapshot.version + ':' + data.version)}>按此版本重新发布</button>}
      </div>}
    </section>
  </div>}
  </div>
}
