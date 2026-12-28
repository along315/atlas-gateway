import { ArrowRight } from 'lucide-react'
import { api } from './api'

type Frame = {
  id: string, model: string, usage?: { total_tokens?: number },
  choices: { delta?: { content?: string }, finish_reason: string | null }[],
}
export type Delivery = { id: string, model: string, text: string, complete: boolean, tokens?: number }

/** 按完整 SSE 帧接收模型消息，连接中断时保留已收到的正文，不代替用户发起重试。
 * @param init 标准请求参数对象，包含同源请求体、场景和幂等请求头。
 * @param update 将每次增量快照交给界面的回调。
 * @returns 读取结束后的异步空值。@throws 网络、验权、缺帧、协议解析或流中断错误。
 */
export async function receive(init: RequestInit, update: (chunk: Delivery) => void) {
  const headers = new Headers(init.headers)
  headers.set('Content-Type', 'application/json')
  headers.set('Accept', 'text/event-stream')
  const response = await fetch('/api/v1/chat/completions', {
    ...init, headers, mode: 'same-origin', credentials: 'same-origin', signal: AbortSignal.timeout(90000),
  })
  if (!response.ok) {
    // 让公共会话层核验一次身份，不能重放可能已经计费的 POST。
    if (response.status === 401) await api('/api/gateway')
    const detail = response.headers.get('content-type')?.includes('application/json') ? (await response.json()).detail : null
    throw new Error(typeof detail === 'string' ? detail : '流式调用未完成，请核对调用记录。')
  }
  if (!response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) throw new Error('未收到事件流。')
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let rest = ''
  let message: Delivery | undefined
  let final = false
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      // 网络块与事件边界没有对应关系，留到下次读取后再处理不完整的最后一帧。
      const blocks = (rest + value).replaceAll('\r\n', '\n').split('\n\n')
      rest = blocks.pop() ?? ''
      for (const block of blocks) {
        if (!block.startsWith('data:')) continue
        const body = block.slice(5).trim()
        if (body === '[DONE]') {
          if (!message || !final) throw new Error('未收到完整的结束原因。')
          update({ ...message, complete: true })
          return
        }
        const event: Frame = JSON.parse(body)
        if (!event.id || !event.model || (message && (message.id !== event.id || message.model !== event.model))) throw new Error('流式请求号不一致。')
        if (!message) message = { id: event.id, model: event.model, text: '', complete: false }
        const choice = event.choices[0]
        // 结束原因之后仅允许单独的用量帧，后续正文或重复结束帧都不计作完整交付。
        if (final && choice) throw new Error('结束帧后出现额外内容。')
        message.text += choice?.delta?.content ?? ''
        if (choice?.finish_reason) final = true
        if (event.usage?.total_tokens !== undefined) message.tokens = event.usage.total_tokens
        update({ ...message })
      }
    }
  } catch {
    throw new Error('流式交付中断，请先核对账单。系统未重新发起调用。')
  } finally {
    // 流格式异常时主动断开底层读取，避免后台继续消费已放弃的响应。
    try { await reader.cancel() } catch { /* 连接已中断时保留前面的业务错误。 */ }
    reader.releaseLock()
  }
  throw new Error('未收到结束帧，请核对调用记录。')
}

/** 展示已交付文本及请求跟踪入口。@param props 流式交付快照、忙碌标记与查看账单回调。@returns 交付状态面板。@throws 无。 */
export function StreamResult({ delivery, busy, inspect }: { delivery: Delivery, busy: boolean, inspect: (id: string) => void }) {
  /** 按当前流标识确认最终供应商和计费。@returns 无参数，无返回值。@throws 无。 */
  function details() { inspect(delivery.id) }
  return <div className="inset stack" aria-live="polite">
    <div className="between"><h3>{delivery.model}</h3><span className={'badge ' + (delivery.complete ? 'success' : 'warning')}>
      {delivery.complete ? '流式交付完成' : busy ? '接收中' : '交付中断'}</span></div>
    <p className="prose">{delivery.text}</p>
    <div className="between"><small>{delivery.tokens !== undefined ? delivery.tokens + ' Token' : '用量待核对'}</small>
      <button disabled={busy} className="link" onClick={details}>查看本次调用<ArrowRight /></button></div>
  </div>
}
