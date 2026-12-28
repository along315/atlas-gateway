import { useEffect, useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, RefreshCw, X } from 'lucide-react'
import { api } from './api'

export const roles: Record<string, string> = {
  admin: '管理员', operator: '运营人员', reviewer: '审核员', visitor: '访客', agent: '坐席', service: '服务账号',
}

/** 将接口时间转为浏览器当地时间。@param iso ISO 时间字符串。@returns 月日和时分秒文本。@throws 无，非法日期显示原值。 */
export function stamp(iso: string) {
  const time = new Date(iso)
  return isNaN(time.valueOf()) ? iso : time.toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  })
}

/** 生成合成操作的幂等编号。@returns 无参数，返回十六进制字符串。@throws 无。 */
export function newId() {
  let id = ''
  for (const n of crypto.getRandomValues(new Uint8Array(16))) id += n.toString(16).padStart(2, '0')
  return id
}

/** 提取已处理的接口错误。@param error 未知异常对象。@returns 公开提示字符串。@throws 无。 */
function message(error: unknown) {
  if (error instanceof DOMException && error.name === 'TimeoutError') return '请求超时，请先刷新核对服务端记录。'
  return error instanceof Error ? error.message : '操作失败，请稍后重试。'
}

type Snapshot<T> = { path: string, data?: T, error?: string, revision: number }

/** 订阅当前页面数据，避免上一组筛选的响应污染当前结果。
 * @param path 完整接口路径字符串，空字符串暂停查询。@param revision 数字刷新序号。
 * @returns 数据、错误和加载状态。@throws 无，网络失败转换为界面状态。
 */
export function useRead<T>(path: string, revision: number) {
  const [snapshot, save] = useState<Snapshot<T>>()
  useEffect(
    /** 订阅最新的请求快照。无参数，返回可选清理函数，无异常。 */
    () => {
      if (!path) return
      const controller = new AbortController()
      /** 只接收仍在查看的数据。@returns 无参数，返回异步空值。@throws 无，取消时静默丢弃。 */
      async function fetchSnapshot() {
        try {
          // 切换页面时静默取消，网络一直未响应则显示可恢复的读取失败。
          const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)])
          const data = await api<T>(path, { signal })
          if (!controller.signal.aborted) save({ path, data, revision })
        } catch (error) {
          if (!controller.signal.aborted) save({ path, error: message(error), revision })
        }
      }
      void fetchSnapshot()
      return /** 取消上一组接口读取。无参数，无返回值，无异常。 */ () => controller.abort()
    }, [path, revision])
  const current = snapshot?.path === path ? snapshot : undefined
  return {
    data: current?.data, error: current?.error,
    loading: Boolean(path) && current?.revision !== revision,
  }
}

export type Actions = ReturnType<typeof useActions>

/** 让写操作串行，统一成功、失败与回读行为。@returns 无参数，返回执行方法及反馈状态。@throws 无。 */
export function useActions() {
  const mutex = useRef(false)
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const [notice, setNotice] = useState<{ ok: boolean, text: string }>()

  /** 刷新所有已挂载查询。@returns 无参数，无返回值。@throws 无。 */
  function reload() {
    setRevision(
      /** 推进数据刷新序号。数字参数 value，返回新序号，无异常。 */
      value => value + 1)
  }

  /** 收起上次操作提示。@returns 无参数，无返回值。@throws 无。 */
  function clear() { setNotice(undefined) }

  /** 提交并重新读取当前资源。@param task 异步业务函数，返回可选提示文本。@returns 异步空值。@throws 无，失败原因交给提示区显示。 */
  async function run(task: () => Promise<string | void>) {
    if (mutex.current) return
    mutex.current = true
    setBusy(true)
    clear()
    try {
      const text = await task()
      if (text) setNotice({ ok: true, text })
    } catch (error) {
      setNotice({ ok: false, text: message(error) })
    } finally {
      // 服务端可能已经写入冲突状态，失败也要读回，且不得自动重放写请求。
      reload()
      mutex.current = false
      setBusy(false)
    }
  }
  return { busy, revision, reload, notice, run, clear }
}

/** 显示读请求失败和首次加载。@param props 含可选错误字符串、加载标记和重试回调。@returns 提示节点或空值。@throws 无。 */
export function ReadState({ error, loading, retry }: { error?: string, loading: boolean, retry: () => void }) {
  if (error) return <div className="notice danger between" role="alert"><span>{error}</span>
    <button className="small" disabled={loading} onClick={retry}><RefreshCw />重试读取</button></div>
  return loading ? <span role="status" className="loading">正在读取…</span> : null
}

/** 呈现最近一次业务操作结果。@param props 操作控制器对象。@returns 反馈区或空值。@throws 无。 */
export function Feedback({ actions }: { actions: Actions }) {
  const { busy, notice, clear } = actions
  if (busy) return <div className="notice info" role="status">正在提交，请稍候…</div>
  if (!notice) return null
  return <div role={notice.ok ? 'status' : 'alert'} className={'notice between ' + (notice.ok ? 'success' : 'danger')}>
    <span>{notice.ok ? <CheckCircle2 size={17} /> : <AlertCircle size={17} />} {notice.text}</span>
    <button className="icon-btn" aria-label="关闭提示" onClick={clear}><X /></button>
  </div>
}

/** 管理窄屏侧栏的键盘操作。@returns 无参数，返回开关状态、元素引用和关闭函数。@throws 无。 */
export function useMenu() {
  const [open, setOpen] = useState(false)
  const menu = useRef<HTMLButtonElement>(null)
  const nav = useRef<HTMLElement>(null)
  /** 关闭侧栏，待工作区解除禁用后归还焦点。@returns 无参数，无返回值。@throws 无。 */
  function close() {
    setOpen(false)
    requestAnimationFrame(
      /** 归还菜单按钮焦点。无参数，无返回值，无异常。 */
      () => menu.current?.focus())
  }
  useEffect(
    /** 绑定窄屏退出事件。无参数，返回可选清理函数，无异常。 */
    () => {
      if (!open) return
      nav.current?.querySelector<HTMLButtonElement>('[aria-current]')?.focus()
      const desktop = matchMedia('(min-width: 901px)')
      /** 处理退出键。@param event 键盘事件对象。@returns 无。@throws 无。 */
      function escape(event: KeyboardEvent) { if (event.key === 'Escape') close() }
      document.addEventListener('keydown', escape)
      desktop.addEventListener('change', close)
      return /** 解绑窄屏退出事件。无参数，无返回值，无异常。 */ () => {
        document.removeEventListener('keydown', escape)
        desktop.removeEventListener('change', close)
      }
    }, [open])
  return { open, setOpen, menu, nav, close }
}
