import { useState, type FormEvent } from 'react'
import { Archive, Search, Trash2, UserRound } from 'lucide-react'
import { api, type User } from './api'
import { ReadState, stamp, useRead, type Actions } from './GatewayControls'

type Snapshot = { revision: number, slots: Record<string, string>, history: string[] }
type Deletion = { report_id: string, deleted: number, cached: number, retained: string[], created_at: string }
const slots = { language: '常用语言', preference: '服务偏好', product: '关注商品' }

/** 管理单一账号的结构化记忆、历史与缓存。@param props 当前目标编号字符串及操作控制器。@returns 编辑器和检索验证面板。@throws 无。 */
function Editor({ target, actions }: { target: string, actions: Actions }) {
  const [confirm, setConfirm] = useState<number>()
  const [query, setQuery] = useState('')
  const [report, setReport] = useState('')
  const suffix = target ? '?user_id=' + encodeURIComponent(target) : ''
  const path = '/api/gateway/memory' + suffix
  const memory = useRead<Snapshot>(path, actions.revision)
  const deletion = useRead<Deletion>(report ? '/api/gateway/erasures/' + encodeURIComponent(report) : '', actions.revision)
  const matches = useRead<{ items: string[] }>(query ? '/api/gateway/memory/search?' + new URLSearchParams({
    q: query, ...(target ? { user_id: target } : {}),
  }) : '', actions.revision)
  const snapshot = memory.data
  const receipt = deletion.data
  const locked = actions.busy || memory.loading

  /** 省略空槽位以维持服务端的增量合并语义。@param e 表单事件。@returns 无。@throws 无。 */
  function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!snapshot) return
    const fields = new FormData(e.currentTarget)
    const changes: Record<string, string> = {}
    for (const key of Object.keys(slots)) {
      const value = String(fields.get(key) ?? '').trim()
      if (value) changes[key] = value
    }
    const history = String(fields.get('history')).split('\n').map(
      /** 去掉每条历史首尾空白。字符串参数 line，返回字符串，无异常。 */
      line => line.trim()).filter(Boolean)
    void actions.run(
      /** 按修订号保存用户记忆。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const result = await api<Snapshot>(path, { method: 'PUT', body: JSON.stringify({ slots: changes, history, revision: snapshot.revision }) })
        setConfirm(undefined)
        return '记忆已保存 · 保留 ' + result.history.length + ' 条历史'
      })
  }

  /** 删除后清空旧检索词，回读记忆和凭证。@returns 无参数，无返回值。@throws 无。 */
  function erase() {
    void actions.run(
      /** 删除记忆并索引凭证。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        // 删除接口不接受修订条件，提交前先复查，防止页面停留期间覆盖其他会话的修改。
        const latest = await api<Snapshot>(path)
        if (confirm !== latest.revision) {
          setConfirm(undefined)
          throw new Error('记忆已发生变化，请复核最新内容后再删除。')
        }
        const result = await api<Deletion>(path, { method: 'DELETE' })
        setQuery('')
        setConfirm(undefined)
        setReport(result.report_id)
        return '删除已提交，详见删除凭证'
      })
  }

  /** 查询权限范围内的检索缓存。@param e 搜索表单事件。@returns 无。@throws 无。 */
  function search(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setQuery(String(new FormData(e.currentTarget).get('q')).trim())
    actions.reload()
  }

  if (!snapshot) return <ReadState {...memory} retry={actions.reload} />
  return <div className="gateway-layout">
    <section className="panel stack">
      <div className="panel-head"><h2><Archive />记忆槽位</h2><span className="badge neutral">修订 {snapshot.revision}</span></div>
      <form key={snapshot.revision} className="stack" onSubmit={save}>
        {Object.entries(slots).map(
          /** 映射结构化记忆字段。参数为字段元组 [key, label]，返回界面节点，无异常。 */
          ([key, label]) => <label key={key}>{label}<input name={key} defaultValue={snapshot.slots[key] ?? ''}
            maxLength={512} disabled={locked} placeholder="留空保留原值" /></label>)}
        <label>对话历史<textarea name="history" rows={5} disabled={locked} defaultValue={snapshot.history.join('\n')}
          placeholder="每行一条" /><small>每行最多 512 个字符，最多提交 64 条，压缩后保留最近 4 条。</small></label>
        <div className="between">
          {(snapshot.history.length > 0 || Object.keys(snapshot.slots).length > 0) && <button className="danger" type="button" disabled={locked} onClick={
            /** 切换删除确认区。无参数，无返回值，无异常。 */
            () => setConfirm(confirm === snapshot.revision ? undefined : snapshot.revision)}><Trash2 />删除记忆</button>}
          <button className="primary" type="submit" disabled={locked || confirm === snapshot.revision}>保存记忆</button>
        </div>
      </form>
      {confirm === snapshot.revision && <div className="notice danger between"><span>将清除该用户的槽位、历史和检索缓存。</span>
        <div className="actions"><button onClick={
          /** 撤销删除意图。无参数，无返回值，无异常。 */
          () => setConfirm(undefined)}>取消</button><button disabled={locked} className="danger" onClick={erase}>确认删除</button></div></div>}
    </section>
    <div className="stack">
      <section className="panel stack">
        <h2>检索缓存</h2><form className="toolbar" key={report} onSubmit={search}>
          <input name="q" required maxLength={128} type="search" aria-label="检索关键词" placeholder="输入关键词" />
          <button disabled={locked}><Search />检索</button>
        </form>
        {query && (matches.loading || !matches.data ? <ReadState {...matches} retry={actions.reload} /> :
          <div className="list"><small>「{query}」匹配 {matches.data.items.length} 条</small>
            {matches.data.items.map(
              /** 列出缓存命中值。字符串参数 text 和数字索引 i，返回界面节点，无异常。 */
              (text, i) => <p className="list-item" key={i}>{text}</p>)}</div>)}
      </section>
      <section className="panel stack">
        <h2>删除凭证</h2><form className="toolbar" onSubmit={
          /** 按凭证号查询删除结果。参数为表单提交事件，无返回值，无异常。 */
          e => { e.preventDefault(); setReport(String(new FormData(e.currentTarget).get('report')).trim()); actions.reload() }}>
          <input name="report" required maxLength={96} aria-label="删除凭证编号" placeholder="输入凭证编号" /><button>查询</button>
        </form>
        {report && (receipt ? <><p className="mono">{receipt.report_id}</p>
          <small>{stamp(receipt.created_at)}</small><p>已删除 {receipt.deleted} 条记忆记录及 {receipt.cached} 份缓存</p>
          <h3>保留项</h3>{receipt.retained.map(
            /** 列出审计保留项。字符串参数 item，返回界面节点，无异常。 */
            item => <p key={item}>{item}</p>)}</> : <ReadState {...deletion} retry={actions.reload} />)}
      </section>
    </div>
  </div>
}

/** 按角色区分本人和指定用户，切换时销毁上一份草稿。@param props 当前 User 和控制器。@returns 记忆管理工作区。@throws 无。 */
export function Memory({ user, actions }: { user: User, actions: Actions }) {
  const [target, setTarget] = useState('')
  return <>
    <div className="panel between"><div><strong><UserRound size={16} /> {target ? '本店用户' : user.name}</strong>
      <p className="mono">{target || user.user_id}</p></div>
      {user.role === 'admin' && <form className="toolbar" onSubmit={
        /** 切换本店目标用户。参数为表单提交事件，无返回值，无异常。 */
        e => { e.preventDefault(); actions.clear(); setTarget(String(new FormData(e.currentTarget).get('user')).trim()) }}>
        <input aria-label="本店用户编号" name="user" maxLength={128} placeholder="留空返回本人" />
        <button disabled={actions.busy}>切换用户</button>
      </form>}
    </div>
    <Editor key={target} target={target} actions={actions} />
  </>
}
