import { Fragment, useState } from 'react'
import { Activity, ArrowRightLeft, BarChart3, BookUser, ChevronRight, GitBranch, Layers3, LogOut, Menu, Network, ShieldCheck, RefreshCw, SlidersHorizontal, Store, X } from 'lucide-react'
import { logout, type User } from './api'
import { PRODUCT_ID, PRODUCT_TITLE } from './config'
import { Feedback, ReadState, roles, useActions, useMenu, useRead } from './GatewayControls'
import { sources, Routing, type Overview } from './Routing'
import { Benchmark, Calls } from './Evidence'
import { Limits, Versions } from './Controls'
import { Release } from './Release'
import { Memory } from './Memory'
import { Handoffs } from './Handoffs'
import './atlas.css'
import './product.css'

const entries = {
  home: ['路由总览', Network, '查看本店主备健康状态、调用成本与限额。'],
  release: ['候选发布', ShieldCheck, '评测独立候选，凭本店 P03 验收报告启用主备节点。'],
  calls: ['调用记录', Activity, '复核路由尝试、备用切换与每笔费用的计费版本。'],
  versions: ['策略版本', GitBranch, '追溯供应商与配额配置的发布历史。'],
  limits: ['配额与密钥', SlidersHorizontal, '管理三级请求限额与逻辑模型的访问凭据。'],
  memory: ['用户记忆', BookUser, '维护结构化偏好，核对历史压缩、检索与删除结果。'],
  handoff: ['服务移交', ArrowRightLeft, '查询商品、移交专属服务并核对审批事件。'],
  benchmark: ['场景对照', BarChart3, '按业务场景对照轻量、旗舰与自动路由的结果。'],
} as const
type Page = keyof typeof entries
const groups: [string, Page[]][] = [['网关治理', ['home', 'release', 'calls', 'limits', 'versions']], ['服务与质量', ['memory', 'handoff', 'benchmark']]]

/** 根据当前会话角色提供网关导航，非治理账号不请求管理快照。@param props 已认证的 User 对象。@returns 网关应用根节点。@throws 无。 */
export default function Product({ user }: { user: User }) {
  const staff = ['admin', 'reviewer', 'operator'].includes(user.role)
  const admin = user.role === 'admin'
  const [page, setPage] = useState<Page>(staff ? 'home' : user.role === 'visitor' ? 'memory' : 'handoff')
  const [initial, setInitial] = useState('')
  const menu = useMenu()
  const actions = useActions()
  const result = useRead<Overview>(staff ? '/api/gateway' : '', actions.revision)
  const { data } = result
  const [title, , caption] = entries[page]
  /** 切换到可访问的页面并收回侧栏。@param next 页面枚举。@param id 可选请求编号字符串。@returns 无。@throws 无。 */
  function navigate(next: Page, id = '') {
    setInitial(id)
    setPage(next)
    actions.clear()
    if (menu.open) menu.close()
    window.scrollTo(0, 0)
  }
  /** 按编号进入调用账单。@param id 请求编号字符串。@returns 无。@throws 无。 */
  function inspect(id: string) { navigate('calls', id) }
  /** 从空部署或已部署节点进入评测通道。无参数，无返回值，无异常。 */
  function release() { navigate('release') }
  return <div data-product={PRODUCT_ID} className={menu.open ? 'app nav-open' : 'app'}>
    <aside className="sidebar" id="nav" ref={menu.nav}>
      <div className="brand"><span className="brand-mark"><Layers3 /></span>Atlas
        {menu.open && <button className="icon-btn" aria-label="关闭菜单" onClick={menu.close}><X /></button>}</div>
      <div className="product"><Network /><strong>{PRODUCT_TITLE}</strong></div>
      <nav className="nav" aria-label="产品导航">{groups.map(
        /** 渲染授权导航组。参数为字段元组 [group, pages]，返回界面节点，无异常。 */
        ([group, pages]) => {
          const visible = pages.filter(
            /** 筛选本角色可用模块。字符串参数 key，返回匹配布尔值，无异常。 */
            key => (staff && (key !== 'benchmark' || data?.profile === 'demo')) || key === 'memory' || (key === 'handoff' && user.role !== 'visitor'))
          return visible.length ? <Fragment key={group}><div className="nav-label">{group}</div>
            {visible.map(
              /** 渲染当前模块导航项。字符串参数 key，返回界面节点，无异常。 */
              key => {
                const [label, Icon] = entries[key]
                return <button className="nav-item" disabled={actions.busy} key={key} aria-current={key === page ? 'page' : undefined}
                  onClick={
                    /** 切换工作区。无参数，无返回值，无异常。 */
                    () => navigate(key)}><Icon />{label}</button>
              })}
          </Fragment> : null
        })}</nav>
      <div className="sidebar-footer"><span className="avatar">{user.name.slice(0, 1)}</span><div>{user.name}<small>{roles[user.role] ?? user.role}</small></div>
        <button className="icon-btn" aria-label="退出登录" title="退出登录" onClick={logout}><LogOut /></button></div>
    </aside>
    {menu.open && <button className="backdrop" aria-label="收起导航" onClick={menu.close} />}
    <div className="workspace" inert={menu.open}>
      <header className="topbar">
        <button ref={menu.menu} className="icon-btn menu-toggle" aria-controls="nav" aria-expanded={menu.open} aria-label="菜单" onClick={
          /** 展开移动导航。无参数，无返回值，无异常。 */
          () => menu.setOpen(true)}><Menu /></button>
        <div className="breadcrumb"><span>{PRODUCT_TITLE}</span><ChevronRight /><strong>{title}</strong></div>
        <div className="top-actions">{data && <span className={'badge ' + (data.mode === 'offline' ? 'info' : 'warning')}>{data.ready === false ? '未就绪' : sources[data.source ?? data.mode]}</span>}
          <span className="gw-store"><Store size={16} /> {user.shop_id}</span></div>
      </header>
      <main className="content">
        <div className="page-head"><div><h1>{title}</h1><p>{caption}</p></div>
          <button disabled={actions.busy || result.loading} onClick={actions.reload}><RefreshCw />刷新</button></div>
        <Feedback actions={actions} />
        {staff && !data && <ReadState {...result} retry={actions.reload} />}
        {page === 'home' && data && <Routing {...{ data, actions, admin, inspect, release }} />}
        {page === 'release' && data && <Release {...{ data, actions, admin }} />}
        {page === 'calls' && data && <Calls actions={actions} key={initial} data={data} initial={initial} />}
        {page === 'limits' && data && <Limits {...{ data, actions, admin }} />}
        {page === 'versions' && data && <Versions {...{ data, actions, admin }} />}
        {page === 'memory' && <Memory user={user} actions={actions} />}
        {page === 'handoff' && <Handoffs demo={data?.profile === 'demo'} user={user} actions={actions} tools={data?.tools} />}
        {page === 'benchmark' && data?.profile === 'demo' && <Benchmark actions={actions} />}
      </main>
    </div>
  </div>
}
