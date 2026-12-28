import { useRef, useState, type FormEvent } from 'react'
import { ArrowRight, Check, ListChecks, Search, X } from 'lucide-react'
import { api, type User } from './api'
import { newId, ReadState, roles, stamp, useRead, type Actions } from './GatewayControls'
import type { Overview } from './Routing'

const status = { pending: '待审批', approved: '已批准', rejected: '已拒绝' }
const eventLabels: Record<string, string> = {
  RUN_STARTED: '开始处理', TOOL_CALL_START: '请求审批', TOOL_CALL_ARGS: '绑定商品',
  TOOL_CALL_END: '等待审批', RUN_FINISHED: '本轮结束', TOOL_CALL_RESULT: '记录审批结果',
}
type Task = { id: string, product_id: string, status: keyof typeof status, created_at: string }
type Service = { title: string, service: string, product_id: string }
type Exchange = { id: string, role: string, protocol: string, created_at: string, request: object, result: object }
type ToolEvent = { seq: number, type: string, data: { content?: string, delta?: string, toolCallName?: string } }
type Action = 'accept' | 'deny'
type Surface = { title: string, accept: string, deny: string }
type Node = { id: string, component: { Text?: { text: { literalString: string } }, Button?: { child: string, action: { name: string } } } }

/** 校验协议层错误，即使 HTTP 成功也不能视为动作完成。@param path 本地协议路径。@param method 方法名字符串。@param params 业务参数对象。@returns 泛型异步结果。@throws 接口异常或协议错误。 */
async function rpc<T>(path: string, method: string, params: object) {
  const id = newId()
  const response = await api<{ id: string, result?: T, error?: { message: string } }>(path, {
    method: 'POST', body: JSON.stringify({ jsonrpc: '2.0', method, id, params }),
  })
  if (response.id !== id || !response.result) throw new Error(response.error?.message ?? '协议响应未匹配当前请求')
  return response.result
}

/** 校验 JSONL 表面后只读出两种已授权的操作和纯文本，不渲染任意服务端组件。
 * @param id 任务标识字符串。@returns 标题及两按钮文本的异步结果。@throws 网络、格式或绑定异常。
 */
async function surface(id: string): Promise<Surface> {
  // JSONL 由多份 JSON 组成，不能使用单个 JSON 文档的解析器。
  const path = '/api/a2ui/' + encodeURIComponent(id)
  const response = await fetch(path, { mode: 'same-origin', credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(15000) })
  if (!response.ok) throw new Error('审批表单不可用，请刷新任务状态。')
  const messages = (await response.text()).trim().split('\n').map(
    /** 解码一条表面消息。字符串参数 line，返回协议对象，格式错误抛出解析异常。 */
    line => JSON.parse(line))
  const check = await api<{ valid: boolean }>(path + '/validate', { method: 'POST', body: JSON.stringify({ messages }) })
  const update = messages[0]?.surfaceUpdate
  if (!check.valid || update?.surfaceId !== id || messages[1]?.beginRendering?.surfaceId !== id) throw new Error('表单未通过安全校验')
  const nodes = new Map<string, Node>()
  for (const node of update.components) nodes.set(node.id, node)
  /** 解析固定文本引用。@param key 组件编号字符串。@returns 文本字符串。@throws 非法绑定错误。 */
  function label(key: string) {
    const value = nodes.get(key)?.component.Text?.text.literalString
    if (!value) throw new Error('表单缺少对应文本')
    return value
  }
  /** 按白名单核验动作和子组件引用。@param name 允许的动作枚举。@returns 按钮文字。@throws 非法动作错误。 */
  function button(name: Action) {
    const node = nodes.get(name)?.component.Button
    if (node?.action.name !== name) throw new Error('表单动作不匹配')
    return label(node.child)
  }
  return { title: label('title'), accept: button('accept'), deny: button('deny') }
}

/** 验证有限的 AG-UI 事件序列并将决定作为审批工具结果提交。@param id 任务编号。@param approved 批准标志。@param eventId 幂等事件编号。@returns 异步空值。@throws 事件不完整或协议异常。 */
async function agentDecision(id: string, approved: boolean, eventId: string) {
  const body = { threadId: id, tools: [{ name: 'approve_handoff', description: '审批移交', parameters: { type: 'object' } }], context: [] }
  const frames = await api<string>('/api/ag-ui', { method: 'POST', body: JSON.stringify({ ...body, runId: newId(), messages: [] }) })
  const events = frames.split('\n').filter(
    /** 识别协议数据帧。字符串参数 line，返回匹配布尔值，无异常。 */
    line => line.startsWith('data:')).map(
      /** 解析事件正文。字符串参数 line，返回协议对象，格式错误抛出解析异常。 */
      line => JSON.parse(line.slice(5)))
  if (!events.some(
    /** 匹配当前任务的审批工具。记录对象 item，返回匹配布尔值，无异常。 */
    item => item.type === 'TOOL_CALL_START' && item.toolCallName === 'approve_handoff' && item.toolCallId === id) ||
    events.at(-1)?.type !== 'RUN_FINISHED') throw new Error('审批请求不完整，请重新读取')
  const message = { role: 'tool', toolCallId: id, id: eventId, content: JSON.stringify({ approved }) }
  const ack = await api<string>('/api/ag-ui', { method: 'POST', body: JSON.stringify({ ...body, runId: newId(), messages: [message] }) })
  if (!ack.includes('TOOL_CALL_RESULT')) throw new Error('未收到审批回执，请核对任务状态')
}

/** 对应选中任务展示三种审批通道与持久事件。@param props 任务、审核权限和操作控制器。@returns 任务详情。@throws 无。 */
function TaskView({ item, reviewer, actions }: { item: Task, reviewer: boolean, actions: Actions }) {
  const [channel, setChannel] = useState('console')
  const [form, setForm] = useState<Surface>()
  const [after, setAfter] = useState(0)
  const [queue, setQueue] = useState('')
  const key = useRef(newId())
  const path = '/api/gateway/handoffs/' + encodeURIComponent(item.id)
  const stream = useRead<{ items: ToolEvent[] }>(path + '/events?after=' + after, actions.revision)
  /** 处理确认或拒绝，同一任务重试复用事件号。@param name 批准或拒绝的操作枚举。@returns 无。@throws 无。 */
  function decide(name: Action) {
    void actions.run(
      /** 提交所选通道的审批决定。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const approved = name === 'accept'
        if (channel === 'form') {
          if (!form) throw new Error('请先加载审批表单')
          const userAction = { name, sourceComponentId: name, surfaceId: item.id, timestamp: new Date().toISOString(), context: {} }
          await api('/api/a2ui/' + encodeURIComponent(item.id), { method: 'POST', body: JSON.stringify({ userAction }) })
        } else if (channel === 'agent') {
          await agentDecision(item.id, approved, key.current)
        } else {
          await api(path + '/decision', { method: 'POST', body: JSON.stringify({ approved, event_id: key.current }) })
        }
        return approved ? '已批准服务移交' : '已拒绝服务移交'
      })
  }
  /** 从实际任务产物中取出最终队列。@returns 无参数，无返回值。@throws 无。 */
  function inspect() {
    void actions.run(
      /** 查询任务最终分派队列。无参数，异步无返回值，接口异常交由控制器处理。 */
      async () => {
        const result = await rpc<{ artifacts: { parts: { data: { queue: string } }[] }[] }>('/api/a2a', 'tasks/get', { id: item.id })
        setQueue(result.artifacts[0].parts[0].data.queue)
      })
  }
  return <section className="panel stack">
    <div className="panel-head"><h2><ListChecks />移交详情</h2><span className="badge info">{status[item.status]}</span></div>
    <p className="mono">{item.id}</p>
    {item.status === 'pending' && reviewer && <div className="inset stack">
      <label className="field">审批通道<select disabled={actions.busy} value={channel} onChange={
        /** 切换审批协议。参数为值变更事件，无返回值，无异常。 */
        e => setChannel(e.target.value)}>
        <option value="console">平台审批</option><option value="agent">AG-UI 工具回执</option><option value="form">A2UI 白名单表单</option></select></label>
      {channel === 'form' && !form ? <button disabled={actions.busy} onClick={
        /** 请求加载表单。无参数，无返回值，无异常。 */
        () => void actions.run(
          /** 校验并保存审批表面。无参数，异步无返回值，接口异常交由控制器处理。 */
          async () => { setForm(await surface(item.id)) })}>加载并校验表单</button> :
        <div className="between"><strong>{channel === 'form' ? form?.title : '移交 ' + item.product_id + ' 至专属服务'}</strong>
          <div className="actions"><button disabled={actions.busy} className="danger" onClick={
            /** 拒绝本次移交。无参数，无返回值，无异常。 */
            () => decide('deny')}><X />{channel === 'form' ? form?.deny : '拒绝'}</button>
            <button disabled={actions.busy} className="primary" onClick={
              /** 批准本次移交。无参数，无返回值，无异常。 */
              () => decide('accept')}><Check />{channel === 'form' ? form?.accept : '批准'}</button></div></div>}
    </div>}
    {item.status === 'approved' && <div className="between"><strong>{queue}</strong><button disabled={actions.busy} onClick={inspect}>查询 A2A 分派</button></div>}
    <div className="between"><h3>协议事件</h3><select aria-label="事件续读" value={after} onChange={
      /** 更新续读游标。参数为值变更事件，无返回值，无异常。 */
      e => setAfter(Number(e.target.value))}>
      <option value="0">完整事件</option><option value="3">从序号 3 后续读</option><option value="5">从序号 5 后续读</option></select></div>
    {!stream.data ? <ReadState {...stream} retry={actions.reload} /> : stream.data.items.length ? <ol className="timeline">
      {stream.data.items.map(
        /** 按序号展示协议事件。记录对象 event，返回界面节点，无异常。 */
        event => <li key={event.seq} className="info"><strong>{event.seq} · {eventLabels[event.type]}</strong>
          <p className="mono">{event.type} {event.data.toolCallName ?? event.data.delta ?? event.data.content}</p></li>)}
    </ol> : <div className="empty">当前游标之后没有事件</div>}
  </section>
}

/** 以本店商品提交可追溯的专属服务任务。@param props 当前身份、调用控制器与可选工具等级。@returns 移交工作区。@throws 无。 */
export function Handoffs({ user, actions, tools, demo }: { user: User, actions: Actions, tools?: Overview['tools'], demo: boolean }) {
  const list = useRead<{ items: Task[] }>('/api/gateway/handoffs', actions.revision)
  const [selected, setSelected] = useState('')
  const [code, setCode] = useState(demo ? 'TRAVEL-01' : '')
  const [channel, setChannel] = useState('a2a')
  const [product, setProduct] = useState<Service>()
  const [filter, setFilter] = useState('')
  const key = useRef(newId())
  const items = list.data?.items.filter(
    /** 匹配移交状态。记录对象 row，返回匹配布尔值，无异常。 */
    row => !filter || row.status === filter)
  const current = items?.find(
    /** 定位选中的任务。记录对象 row，返回匹配布尔值，无异常。 */
    row => row.id === selected) ?? items?.[0]
  const reviewer = ['admin', 'reviewer'].includes(user.role)
  /** 调用 MCP 工具并检查工具级失败。@returns 无参数，无返回值。@throws 无。 */
  function lookup() {
    setProduct(undefined)
    void actions.run(
      /** 读取当前商品的受权资料。无参数，异步无返回值，接口异常交由控制器处理。 */
      async () => {
        const result = await rpc<{ isError: boolean, content: { text: string }[], structuredContent: Service }>('/api/mcp', 'tools/call', {
          name: 'product_lookup', arguments: { product_id: code.trim() },
        })
        if (result.isError) throw new Error(result.content[0].text)
        setProduct(result.structuredContent)
      })
  }
  /** 管理员登记公开资料，再经本店 MCP 工具读取已保存的商品。@param e 表单提交事件。@returns 无。@throws 无。 */
  function register(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = e.currentTarget
    const data = Object.fromEntries(new FormData(form))
    setProduct(undefined)
    void actions.run(
      /** 先确认登记结果，再核对资料投影。无参数，异步返回提示文本，接口异常交由控制器处理。 */
      async () => {
        const saved = await api<{ product_id: string }>('/api/gateway/products', { method: 'POST', body: JSON.stringify(data) })
        setCode(saved.product_id)
        key.current = newId()
        form.reset()
        const read = await rpc<{ structuredContent?: Service }>('/api/mcp', 'tools/call', {
          name: 'product_lookup', arguments: { product_id: saved.product_id },
        })
        if (!read.structuredContent) throw new Error('商品已登记，请重新查询以确认公开资料。')
        setProduct(read.structuredContent)
        return '已登记商品 ' + saved.product_id
      })
  }
  /** 仅在得到成功响应后更换提交号，断网重试不会创建第二份任务。@returns 无参数，无返回值。@throws 无。 */
  function create() {
    void actions.run(
      /** 提交移交并定位持久任务。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const product_id = code.trim()
        const task = channel === 'a2a' ? await rpc<{ id: string }>('/api/a2a', 'message/send', {
          message: { role: 'user', kind: 'message', messageId: key.current, parts: [{ kind: 'data', data: { product_id } }] },
        }) : await api<Task>('/api/gateway/handoffs', { method: 'POST', body: JSON.stringify({ product_id, event_id: key.current }) })
        setSelected(task.id)
        setFilter('')
        key.current = newId()
        return '移交已提交，请核对审批状态。'
      })
  }
  return <>
    <section className="panel stack">
      <div className="toolbar">
        <label className="field">商品编码<input maxLength={64} disabled={actions.busy} value={code}
          onChange={
            /** 更换商品并重置提交标识。参数为值变更事件，无返回值，无异常。 */
            e => { setCode(e.target.value); setProduct(undefined); key.current = newId() }} /></label>
        <button disabled={actions.busy || !code.trim()} onClick={lookup}><Search />MCP 查商品</button>
        {user.role !== 'reviewer' && <><label className="field">发起通道<select disabled={actions.busy} value={channel} onChange={
          /** 选择任务通道。参数为值变更事件，无返回值，无异常。 */
          e => setChannel(e.target.value)}>
          <option value="a2a">A2A 任务</option><option value="console">平台移交</option></select></label>
          <button className="primary" disabled={actions.busy || !code.trim()} onClick={create}>发起移交<ArrowRight /></button></>}
      </div>
      {product && <p className="notice success">{product.product_id} · {product.title} · {product.service}</p>}
      {user.role === 'admin' && <details className="gw-register"><summary>登记本店商品</summary>
        <form className="toolbar" onSubmit={register}>
          <label className="field">新商品编码<input name="product_id" maxLength={64} pattern="[A-Z0-9_\-]+" required /></label>
          <label className="field">公开名称<input name="title" maxLength={96} required /></label>
          <label className="field">服务队列<input name="service" maxLength={96} required /></label>
          <button type="submit" disabled={actions.busy}>登记商品</button>
        </form>
      </details>}
      {tools && <div className="row">{tools.map(
        /** 显示工具风险等级。记录对象 tool，返回界面节点，无异常。 */
        tool => <span className="tag" key={tool.name}>{tool.risk} · {tool.name}</span>)}</div>}
    </section>
    <div className="split left-narrow">
      <section className="panel stack"><div className="panel-head"><h2>移交记录</h2>
        <select aria-label="移交状态" value={filter} onChange={
          /** 更新任务状态过滤器。参数为值变更事件，无返回值，无异常。 */
          e => setFilter(e.target.value)}><option value="">全部状态</option>
          {Object.entries(status).map(
            /** 生成任务状态选项。参数为字段元组 [key, label]，返回界面节点，无异常。 */
            ([key, label]) => <option key={key} value={key}>{label}</option>)}</select></div>
        {!items ? <ReadState {...list} retry={actions.reload} /> : !items.length ? <div className="empty">暂无符合条件的移交</div> :
          <div className="list gw-table">{items.map(
            /** 按任务展示移交摘要。记录对象 item，返回界面节点，无异常。 */
            item => <button key={item.id} className={'list-item' + (item === current ? ' active' : '')}
              disabled={actions.busy} aria-pressed={item === current} onClick={
                /** 选择任务。无参数，无返回值，无异常。 */
                () => setSelected(item.id)}>
              <strong>{item.product_id} · {status[item.status]}</strong><small>{stamp(item.created_at)} · {item.id.slice(0, 8)}</small></button>)}</div>}
      </section>
      {current ? <TaskView key={current.id} item={current} reviewer={reviewer} actions={actions} /> : <div className="panel empty">选择一笔移交查看审批和事件。</div>}
    </div>
    {reviewer && <Exchanges actions={actions} />}
  </>
}

/** 展示可审查的协议交换与角色依据。@param props 控制器对象。@returns 按需展开的交换记录。@throws 无。 */
function Exchanges({ actions }: { actions: Actions }) {
  const result = useRead<{ items: Exchange[] }>('/api/gateway/exchanges', actions.revision)
  return <section className="panel stack"><h2>协议交换凭证</h2>
    {!result.data ? <ReadState {...result} retry={actions.reload} /> : !result.data.items.length ? <div className="empty">暂无协议交换</div> :
      <div className="list gw-table">{result.data.items.map(
        /** 展示协议交互凭证。记录对象 row，返回界面节点，无异常。 */
        row => <details key={row.id} className="list-item">
          <summary>{row.protocol} · {roles[row.role]} · {stamp(row.created_at)}</summary>
          <pre>{JSON.stringify({ request: row.request, result: row.result }, null, 2)}</pre></details>)}</div>}
  </section>
}
