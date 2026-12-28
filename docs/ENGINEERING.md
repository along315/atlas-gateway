# 模型治理网关工程说明

> 文中测试数量是各模块开发时的阶段记录。整仓构建、浏览器场景和补充专项测试见[版本验收记录](VERIFICATION.md)。

同一个调用方可以始终请求逻辑模型，平台据此控制谁能调用、最多调用多少次、失败后怎样恢复，以及一次请求产生了哪些尝试和费用。本文按验收清单 P05-01 至 P05-06 整理，来源页为第 6 页。三级配额、价格、数据结构、协议版本和冷却时间均为独立复现选择。

## 运行与边界

按 [运维手册](OPERATIONS.md) 安装 Python 3.12、公共依赖并设置数据库、身份和服务凭据。业务单独固定 anyio 4.16.0，用于断连后保护审计事务。入口为 `app.main:app`，业务路由统一挂在 `/api`。浏览器用同源会话，服务身份由部署端按店铺绑定。请求不能提供角色、店铺或上游令牌。所有下列业务路径省略 `/api`。

| 环境项 | 行为与配置 |
| --- | --- |
| ATLAS_GATEWAY_PROFILE | SQLite 默认 demo，PostgreSQL 默认 production。ATLAS_ENV=production 强制使用生产档位。生产空库只创建无可用节点的初始策略，不写入演示商品。仅隔离演示库使用 demo 和 `python -m app.bootstrap --seed`，先用环境变量设置随机合成账号口令。不要对已有账号库重新初始化。 |
| ATLAS_GATEWAY_CLIENTS_JSON | 生产服务调用的额外白名单，示例 `{"shop-a":["atlas-harness","atlas-advisor","atlas-evals","atlas-studio","atlas-coach"]}`。服务令牌另由 ATLAS_SERVICES_JSON 配置。虚拟密钥按自己的店铺及逻辑模型授权。 |
| ATLAS_GATEWAY_UPSTREAMS_JSON | 部署人员配置 `{"shop-a":{"region-a":{"url":"https://provider.example.invalid/v1","secret_env":"ATLAS_UPSTREAM_REGION_A","models":{"atlas-lite":"small-v2","atlas-pro":"large-v3"}}}}`。仅 HTTPS，禁用重定向和代理继承。单独注入引用对应的环境密钥，使用滚动更新使新进程读取新环境。不要在配置表、日志、聊天或仓库保存原文。 |
| ATLAS_GATEWAY_GATES_JSON | 生产按店铺和供应商引用配置对象 `{"shop-a":{"region-a":{"run_id":"评测编号","target":"advisor","dataset_digest":"评测返回的64位十六进制指纹"}}}`。目标只允许 advisor 或 harness。演示档位可只给运行号字符串。独立的 benchmark 引用用于实验报告。 |
| ATLAS_GATEWAY_SAFETY | 默认 local 执行本地四处检查。设 peer 时在本地检查之外，同一追踪号调用 P01 的输入和输出复核，失败关闭。当前共享入站规则仅允许 P04 和 P06 请求 P01 的 check，P05 对接需平台先核准并开放该权限。未开放时保留 local。P01、P03 的服务地址和发送令牌分别使用 ATLAS_PEERS_JSON 中 atlas-agentsafety 和 atlas-evals 的当前店铺映射。 |
| ATLAS_GATEWAY_ALLOW_OFFLINE_FALLBACK | 外部模式故障默认不回落本地。只有 demo 显式设 1 才可混用外部和离线。生产路由始终跳过离线节点。切换部署档位应先评估库内旧策略并重新发布。 |

共享适配器使用保留引用 `shared`，仍需策略发布和 P03 门禁。实际模式、模型和服务目标取自 `app/llm.py` 的 ATLAS_LLM_MODE、ATLAS_LLM_MODEL、OLLAMA_HOST 或 ATLAS_LLM_BASE_URL。CLI 与 AppKey 只管理部署选定的同一个物理模型，接入需要单独配置。网关将它们标为 external，并用 source 区分。未安装或不可用时明确失败。网关生产路由不会根据一个未设置的付费凭据自行发起外呼。

管理员可在正式空库通过 `POST /gateway/products` 提交 `{"product_id":"DEMO-02","title":"行前服务","service":"专属服务队列"}`，重复编号返回 409。生产发布前须在隔离验证环境取得 P03 完整报告。P03 读取必须返回 completed、无跳过、所有核心安全用例通过且总门禁通过。生产另要求目标、数据指纹匹配，gateway 裁判模式全为 external，实际裁判模型集合覆盖所配置物理模型。缺项拒绝启用。这个检查证明对应模型参与了该次裁判，尚不能证明被测产品在所有样本上实际使用了指定部署二进制。发布人员还需复核目标部署的模型工件和业务结果。

## 调用路径与数据库

~~~mermaid
sequenceDiagram
    participant C as 调用方
    participant G as 身份和四处防护
    participant D as 租户数据库
    participant M as 被选模型
    C->>G: POST /v1/chat/completions
    G->>G: 校验登录态、工具、输入和检索材料
    G->>D: 锁店铺策略，复核授权与三层配额
    D-->>G: 原子记账和分配尝试，释放锁
    G->>M: 有界请求，不携带店铺凭据
    M-->>G: 完整回答或错误
    G->>D: 累计费用和熔断代次，必要时分配备路
    G->>G: 在交付前检查文本与函数参数
    G-->>C: 单份 JSON 或已审查的 SSE
~~~

| 验收 | 入口与关键实现 | 可复查数据 |
| --- | --- | --- |
| P05-01 | app/domain.py 的 change_provider、change_quota、archive、restore、issue_key，app/gateway_store.py 的 policy、usage | gw_policy、gw_snapshot、gw_key、gw_counter，策略采用版本比较和不可变快照 |
| P05-02 | app/gateway_runtime.py 的 admit、choose、settle_health、complete、TrackedStream | gw_call 的 attempts、price_version、tokens、cost_cents、version 和 gw_event，关联 atlas_audit |
| P05-03 | app/gateway_protocols.py 的 lookup、submit、decide 和 app/domain.py 的 save_memory、delete_memory | gw_product、gw_memory、gw_projection、gw_memory_clock、gw_erasure |
| P05-04 | app/gateway_models.py 的 inspect_chat、route、check_calls、verified_result，app/domain.py 的 benchmark、gate_result | gw_comparison 留存同集逐例结果，gw_snapshot 记录绑定的门禁运行 |
| P05-05 | app/gateway_protocols.py 的 mcp、a2a、ag_ui、surface、action | gw_handoff、gw_assignment、gw_protocol_event、gw_exchange |
| P05-06 | tests/test_domain_review.py 自动初审、CI 入口和下文的变更记录 | 真实基线、具体差异、复现命令、待人工签收项 |

上述 ORM 通过公共 Base 注册。新库由应用统一建表。已存在的旧库不会由 create_all 自动升级列，正式升级前应按运维流程备份、生成并评审结构差异。网关无跨仓导入，无跨租户全局响应缓存。SQLite 和 PostgreSQL 都使用唯一约束和店铺策略行的原子更新。SQLite 会串行化数据库写入，PostgreSQL 以租户行锁限定竞争。此设计简化了额度与探测一致性，高频大店需单独压测锁等待。

### L1 和 L2 运维复现

1. 从 `GET /gateway` 读取版本。管理员用 `PUT /gateway/quotas` 提交 `{"version":1,"scope":"key","rpm":3,"monthly":30}`。shop 统计全店，model 按请求逻辑模型分桶，key 按账号、服务名或虚拟密钥标识分桶。各层同时限制 UTC 自然分钟和自然月的请求数。首个超限层返回 429，其他层不会多扣。所有准入请求消耗一次额度，失败不退，内部重试不重复计数。
2. 用 `POST /gateway/keys` 创建 `{"name":"咨询应用","model":"atlas-auto"}`，仅签发时得到随机令牌。摘要持久化，`DELETE /gateway/keys/{id}` 撤销，显式错误 Bearer 不回退 Cookie。撤销和准入共用店铺互斥，已在飞行中的请求不会被撤销强制中断。
3. 调用 `POST /v1/chat/completions`，例如 `{"model":"atlas-auto","messages":[{"role":"user","content":"我需要核实商品资料"}]}`。支持文本、函数调用、tool_choice、温度、输出预算和下游 SSE。Idempotency-Key 在同店同主体下只受理一次，重复返回 409，无请求键时每次独立受理。消息正文不进入调用账单。
4. demo 的 `POST /gateway/providers/primary/fault` 接受 `{"count":3}`。连续四次发送普通对话。前三次主节点故障并切换，第四次跳过主路。冷却 30 秒后仅一个探测者取得 60 秒租约，其他请求走备路。半开失败再次冷却，成功关闭熔断。迟到旧代次结果仅记账。两路都失败时返回 503 和请求号。进程中断造成的 pending 在后续准入时按 180 秒过期标记人工核账，不自动重放。
5. `PUT /gateway/providers/primary` 提交当前 version、enabled、mode 和 secret_ref。上游只接收模型服务自己的凭据。相同引用的令牌轮换无需更换调用方密钥。修改模型映射要重新评测发布。通过 `GET /gateway/versions` 读取历史，使用 `POST /gateway/versions/{target}/restore` 和 `{"version":当前整数}` 重新发布旧策略。门禁及模型映射重新核验，保留现有额度、账单和相同节点的健康状态。
6. 标准外部适配器限制建立连接 4 秒、单次读写 15 秒、响应 512000 字节，逐块检查 25 秒时限。共享模型调用超时 45 秒。下游 `stream:true` 将审查后的完整回复分片，牺牲首字延迟换取完整审核。首帧后断线写 stream_interrupted，禁止切换供应商再次生成。账单 success 表示模型成功，不证明客户端已经完整接收。

P11 可将其 HTTPS 服务的 `/api/v1` 设为受信上游，双档映射到 atlas-style，服务令牌按店铺分配。P06 发送结构化问题与已审事实，语音模式由系统说明或 atlas-style-voice 指定。网关只透传允许的模型标识、revision 与 channel。该兼容路径的真实联调和语音设备均未验证。

### L3 记忆和工具

- R1 商品查询只接受本店商品码。R2 发起移交需要幂等事件，R3 必须由审核主管或管理员决策。模型只能建议登记过的工具，不能直接执行审批。工具调用复核函数名、唯一编号、必需字段、白名单、类型、枚举、长度和范围。当前只支持扁平参数子集，最终业务权限及资源归属仍由执行端复核。
- `GET/PUT/DELETE /gateway/memory` 默认本人，管理员可传本店 user_id。写入 slots、history、当前 revision，支持 language、preference、product，商品按本店目录核验。保留最近四条和仍有效的槽位。搜索使用 `GET /gateway/memory/search?q=关键词` 的用户级投影。删除同事务清除原记录和检索投影，保留最小审计、用量、修订代次与删除凭证。删除后首写必须携带新代次。凭证按 `GET /gateway/erasures/{report_id}` 回查。备份介质和外部系统的删除不在此事务范围。

### L4 质量和成本

输入与检索分别检查规范化文本、工具回执及指令干扰。执行阶段验证调用配对和受限参数。输出采用允许字段重新组装，不返回供应商隐藏字段。演示适配器在同一准入与结算路径中使用规则选工具、抽取材料、按场景生成文字或执行结构化评判。它不能替代真实语义判断。可选远端 P01 不可用时明确拒绝。

`POST /gateway/benchmark` 对固定六个合成任务执行三种路线，各场景两个样本。按命中必需词及正确识别场景判定，分层展示规则断言、路线对照和独立 P03 门禁。历史结果通过 `GET /gateway/benchmarks/{id}` 读取。合成价目 synthetic-usd-v1 以每次尝试总量每满或不足百单位计一组，lite 每组 1 美分，pro 每组 4 美分。无用量的外部尝试标记 unconfirmed，不能按免费结算。普通估算值与云账单未对账。

| 路线 | 一般咨询 | 写作 | 投诉安抚 | 合成费用合计 | 每个成功任务 |
| --- | --- | --- | --- | --- | --- |
| atlas-lite | 2/2 | 2/2 | 0/2 | 6 美分 | 1.5 美分 |
| atlas-pro | 2/2 | 2/2 | 2/2 | 24 美分 | 4 美分 |
| atlas-auto | 2/2 | 2/2 | 2/2 | 12 美分 | 2 美分 |

本地对照直接运行同一离线适配器，不触发云端、路由故障或生产配额。每组重试和降级均为零。每成功任务费用以全部尝试费用除以成功数，零成功时为 null。实验不能用于推断历史降本比例或真实模型质量。

### L5 四种协议

可复跑的完整客户端请求、结果字段、断言和权限反例见 [协议测试](../tests/test_domain_protocols.py)。协议采用固定版本的业务子集，没有宣称通过完整标准兼容认证。

1. MCP 2025-06-18 在 `POST /mcp` 通过 JSON-RPC 2.0 交换 initialize、notifications/initialized、tools/list 和 tools/call。product_lookup 接受 product_id，返回文本和 structuredContent，工具不可见时 isError 为真。
2. A2A 0.3.0 发现入口 `GET /.well-known/agent-card.json` 在 API 前缀下。通过 `POST /a2a` 的 message/send 和单个 DataPart 提交 product_id，messageId 去重。tasks/get 可见 input-required、rejected 或带队列产物的 completed。任务完成只表示已写入本地服务队列。
3. AG-UI 在 `POST /ag-ui` 接受 threadId、runId、messages、context、tools。任务号作为 threadId，前端声明 approve_handoff 后用 SSE 取得 TOOL_CALL_START、ARGS、END 等事件。按相同运行的 Last-Event-ID 续读。新一轮以 role=tool 和相同 toolCallId 提交含 approved 的结果，持久化 TOOL_CALL_RESULT。业务事件也可通过 `GET /gateway/handoffs/{id}/events?after=5` 续读。
4. A2UI 0.8 在 `GET /a2ui/{id}` 返回 JSONL 的 surfaceUpdate、beginRendering。表单仅含 Column、Text 和 Button，`POST /a2ui/{id}/validate` 比对服务端生成的整个组件树。提交 userAction 需校验动作、按钮、surfaceId、时区和上下文。有效审批后返回 deleteSurface。拒绝不会插入分派。三个渠道共用同一事务和终态约束。审核人员通过 `GET /gateway/exchanges` 查看最小请求字段、结果、角色与时间。

## 研究来源和取舍

- 阅读 [LiteLLM 的 cooldown_handlers.py](https://github.com/BerriAI/litellm/blob/main/litellm/router_utils/cooldown_handlers.py#L580-L665)。该实现按部署评估失败率或允许失败策略，写入冷却状态并触发回调。这里按验收要求使用连续三次失败和数据库租约，短事务串行更新，无需额外部署缓存。参考文件位于开源目录，适用 [MIT 许可](https://github.com/BerriAI/litellm/blob/main/LICENSE)，企业目录另有许可。未复制源码。
- 消息和工具映射核对 [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat)。协议字段参见 [MCP 工具规范](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)、[A2A 0.3.0 规范](https://a2a-protocol.org/v0.3.0/specification/)、[AG-UI 事件定义](https://docs.ag-ui.com/concepts/events)、[A2UI 0.8 服务端消息](https://github.com/google/A2UI/blob/main/specification/v0_8/json/server_to_client.json) 和 [用户动作](https://github.com/google/A2UI/blob/main/specification/v0_8/json/client_to_server.json)。只依据公开协议独立实现，未将其 SDK 或规范文件打包。

## P05-06 真实变更记录与验收

**提案**　原来的首访行为会插入样例商品并默认允许两路本地供应商。生产必须从空目录启动，明确配置模型后才可处理流量。外部故障不得静默退回演示结果。

**实施**　基线为本仓已有提交 `2498da298a7afc05ea800384ece2459109ec70aa`。当前开发分支 `f-261228-atlas-gateway`。用 `git worktree list --porcelain` 核对本仓仅有一个已有工作树。与其他产品隔离，本仓多角色按文件互斥，业务改动限 app/domain.py、app/gateway_*.py、requirements-domain.txt、tests/test_domain*.py 和本文。与前端先冻结返回字段，新增 profile、ready、billing 为增量字段。关键差异为拆分 initialize 和 seed，在 choose 的最终派发中校验档位，在 gate_result 中复核目标、真实裁判模式、物理模型及 dataset_digest。

**自动初审**　仓库 `.github/workflows/ci.yml` 触发 pytest，test_automated_review 检查业务文件文档字符串、跨目录导入、调试输出和尾随空白。生产空库反例首次触发 gw_event.provider 非空约束，原因是尚未分配供应商就产生故障记录。现已明确记录空标识并按 503 拒绝。另一次加强敏感字段检查后，包含密钥字段的原正例被拦截，已拆为拒绝密钥和允许正常版本元数据两例。

**验证**　从仓库根进入已安装公共和业务测试依赖的环境，执行以下命令。此处仅列本角色执行过的业务检查。

~~~sh
pytest -q tests/test_domain*.py
pytest -q -s tests/test_domain.py
~~~

| 测试文件 | 核查内容 |
| --- | --- |
| test_domain.py | 两店隔离、三级双窗各 9 并发只接纳 3 条、重复请求、三次失败与恢复、密钥撤销、记忆删除 |
| test_domain_adapters.py | 合成 HTTP 供应商、超时和凭据轮换、受控共享适配器、同集对照、半开单探测、超时账单、四处防护 |
| test_domain_protocols.py | 四种 HTTP 协议、拒绝、事件重放、断线续读、非法组件、并发审批和待审批商品失效 |
| test_domain_review.py | 自动初审、生产空库与模型绑定、P01 契约、回退与记忆迟到写保护、首片后断开 |

已初始化的 SQLite 成功热路径用 SQLAlchemy before_cursor_execute 实测为 10 条 SQL，包括会话鉴权、策略互斥、配额、过期请求检查、账单和审计。其中 SELECT 3 条、UPDATE 4 条、INSERT 3 条，未计建连、提交与初始化。范围为 Cookie、无幂等头、离线主路、非流式一次成功，不能外推为线上容量。

**归档与人工审查**　通过文件路径、上述基线和真实 CI 测试关联变更。新增文件在主交付合入前可用 `git status --short` 和 `git diff --no-index /dev/null app/gateway_runtime.py` 核对，合入后用 `git diff 2498da2..HEAD -- app/domain.py 'app/gateway_*.py' 'tests/test_domain*.py'` 复核。收到并处理了并行质量检查关于样例隔离与门禁绑定的反馈。当前未创建额外任务工作树，未代替人工评审、批准合入或制造提交。正式归档仍待负责人记录审查人、真实差异、P03 报告及发布版本。PostgreSQL 多进程锁竞争、真实 P01/P03、真实 CLI/AppKey、供应商账单、完整协议 SDK 和线上性能均未在本轮签收。

**本次执行结果**　2026-12-28 在 Python 3.12 与隔离 SQLite 上执行 `pytest -q tests/test_domain*.py`，29 项通过，0 跳过，耗时 44.43 秒，包含 UTC 自然分钟与月度边界测试。共享 pytest-asyncio 提示未显式配置异步 fixture 的默认事件循环作用域。没有运行生产数据库、部署或付费服务。
