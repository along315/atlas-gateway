# HTTP 接口索引

以下列表从应用路由生成。参数、请求结构和响应类型请导入 [OpenAPI 文档](openapi.json)。接口按会话授权，未登录返回 401，无操作权限时返回 403。浏览器修改请求须来自允许的来源，凭据不要放入 URL。

| 方法 | 路径 | 处理说明 |
|---|---|---|
| GET | `/health` | 无参数，检查数据库连通性后返回状态字典，数据库异常使探针失败 |
| POST | `/api/auth/login` | 校验 Login、Request 来源和 Session，给 Response 设置 Cookie，返回身份字典，失败抛 401 或 429 |
| POST | `/api/auth/logout` | 从 Request 读取令牌，在 Session 和 Response 同时撤销，返回状态字典，数据库异常回滚 |
| GET | `/api/auth/me` | 返回 Actor 身份字典，身份缺失由依赖抛 401 |
| GET | `/api/audit` | 按 Actor 店铺从 Session 分页读取审计，整数 limit 和 offset 限制范围，可选追踪串筛选；返回字典，越权或参数无效抛 HTTPException |
| GET | `/ready` | 接收 Request，仅返回包含 ready 布尔值的 JSONResponse，未就绪为 503，无预期异常 |
| GET | `/api/admin/readiness` | 按 Request 与已认证管理员 me（Actor）实时核验本店，返回字典，未登录或越权由依赖抛 HTTPException |
| POST | `/api/v1/chat/completions` | 接收 request、body 和请求级 session，返回标准对话对象或 SSE，鉴权、配额、防护、不可用时抛 HTTPException |
| GET | `/api/gateway/candidates` | 由 me（Actor）和 session（Session）查本店最近百个候选，返回字典，数据库异常向上传递 |
| POST | `/api/gateway/candidates` | 以 body（CandidateCreate）为 me（Actor）在 session（Session）登记候选，返回字典，非法配置或版本抛 422/409 |
| DELETE | `/api/gateway/candidates/{identifier}` | 用 identifier（str）、me（Actor）和 session（Session）撤销新请求资格，返回字典，越店或已发布抛 404/409 |
| GET | `/api/gateway/handoffs` | 按 me 的权限从 session 返回最近百条移交列表，存储异常向上传递 |
| POST | `/api/gateway/handoffs` | 给 me 在 session 建立 body 所述任务，返回任务与表单字典，参数或幂等冲突抛 HTTPException |
| POST | `/api/gateway/handoffs/{task_id}/decision` | 按 me 对 task_id 的 body 执行审批，提交 session 返回任务表单，冲突或权限不足抛 HTTPException |
| GET | `/api/gateway/handoffs/{task_id}/events` | 按 task_id、after、me 从 session 返回事件字典，任务不可见抛 404 |
| GET | `/api/gateway/exchanges` | 从 session 读取 me 店铺最近百条脱敏协议交换字典，数据库异常向上传递 |
| POST | `/api/mcp` | 为 me 在 session 处理 MCP body，返回 JSON-RPC 对象或通知确认，越权在入口抛 403 |
| GET | `/api/.well-known/agent-card.json` | 从 request 的应用基址发布服务发现字典，无业务异常 |
| POST | `/api/a2a` | 按 me、session 处理 body 中的 A2A 发送或轮询，返回任务或 JSON-RPC 错误，权限拒绝抛 403 |
| POST | `/api/ag-ui` | 在 session 校验 me、body 和 request 续读游标，返回 AG-UI 事件流，非法历史或越权抛 HTTPException |
| GET | `/api/a2ui/{task_id}` | 为 me 在 session 加载 task_id 表单，返回 JSONL 消息，任务越店或已决抛 404/409 |
| POST | `/api/a2ui/{task_id}` | 按 me、session 校验 task_id 与 body 的动作并返回删除表面指令，伪造、过期或冲突抛 HTTPException |
| POST | `/api/a2ui/{task_id}/validate` | 在 session 校验 me 所见 task_id 的 body 表单，返回通过标记，非法组件、动作或绑定抛 422 |
| POST | `/api/gateway/products` | 用 session 为 me 登记 body 商品，返回公开编号，重复或材料不合规抛 409/422 |
| GET | `/api/gateway` | 按 me 店铺在 session 查询路由、累计账单和近期事件，返回控制台字典，数据库异常向上传递 |
| PUT | `/api/gateway/routes` | 按 body（RouteChange）发布 me（Actor）店铺的自动路由，使用 session（Session）返回版本字典，冲突抛 409 |
| GET | `/api/gateway/quotas` | 以 model（逻辑模型名）、key_id（可空密钥编号）、me（Actor）和 session（Session）查三级配额 |
| PUT | `/api/gateway/quotas` | 将 me 的配额变更 body 写入 session，返回新版本，过期修改抛 409 |
| GET | `/api/gateway/billing` | 以 limit（int）、before（可空时间戳 float）、before_id（可空编号 str）翻页 |
| PUT | `/api/gateway/providers/{provider}` | 在 session（Session）为 me（Actor）按 body（ProviderChange）配置 provider（主备标识） |
| GET | `/api/gateway/versions` | 从 session 返回 me 店铺最近百次策略快照字典，数据库异常向上传递 |
| POST | `/api/gateway/providers/{provider}/fault` | 为 me 的 provider 写入 body 指定的故障数，提交 session 返回剩余次数，外部模式抛 409 |
| POST | `/api/gateway/keys` | 为 me 的店铺创建 body 指定模型的令牌摘要，提交 session 返回一次性明文，危险标签抛 422 |
| DELETE | `/api/gateway/keys/{key_id}` | 在 session 撤销 me 店铺内的 key_id，返回撤销标记，越店或不存在抛 404 |
| GET | `/api/gateway/memory` | 按 me 授权从 session 读取 user_id 槽位及历史字典，越权或不存在抛 403/404 |
| PUT | `/api/gateway/memory` | 按 me 授权将 body 的有效槽位及历史压缩到 user_id，提交 session 返回最新字典，越权、风险或冲突抛 HTTPException |
| DELETE | `/api/gateway/memory` | 按 me 授权原子删除 user_id 记忆和缓存，提交 session 返回报告，越权或不存在抛 403/404 |
| GET | `/api/gateway/memory/search` | 在 session 的授权 user_id 检索缓存内匹配 q，按 me 权限返回列表，越权或风险抛 HTTPException |
| GET | `/api/gateway/erasures/{report_id}` | 在 session 按 report_id 返回 me 可见的本店报告字典，无报告或无权抛 404 |
| POST | `/api/gateway/benchmark` | 为 me（Actor）在 session（Session）运行 experiment（可空 Experiment）同集对照 |
| GET | `/api/gateway/benchmarks/{comparison_id}` | 从 session 读取 me 可见的 comparison_id 对照结果，返回字典，越店或不存在抛 404 |
| POST | `/api/gateway/versions/{target}/restore` | 为 me 在 session 把 target 快照按 body 当前版本重新发布，返回版本，冲突、无证据或越店抛 HTTPException |
