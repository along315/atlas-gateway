# 模型治理网关

给多个业务提供统一模型入口。维护虚拟密钥和路由版本，检查限额、熔断、回退及调用明细，区分真实用量、估算和待核对费用。

[查看实机操作视频 · 23.4 秒](docs/media/walkthrough.mp4)　[五轮复审与复验](docs/RELEASE.md)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![模型治理网关的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。公开仓库可以直接克隆。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-gateway.git
cd atlas-gateway
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8615/health
```

打开 [本机工作台](http://127.0.0.1:8615/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

## 在开放模型路由前完成一笔服务移交

1. 管理员打开「服务移交」→「登记本店商品」，新商品编码填 `GARDEN-PASS`，公开名称填“植物园通行证”，服务队列填“园区服务”。点击「登记商品」，在商品编码处填入同一编号，用「MCP 查商品」核对公开资料。
2. 发起通道选「平台移交」，点击「发起移交」并记下任务编号。同店审核员或管理员从「移交记录」打开该笔待审批任务，审批通道选「平台审批」，核对商品后点「批准」。
3. 在「移交详情」点击「查询 A2A 分派」，核对“园区服务”队列、批准状态和协议事件。若回执超时，先重新查这笔记录。这里确认了网关内的分派，外部工单是否送达还需对端回执。
4. 正式档位的新店默认关闭模型路由。要开放文字 CLI，先配置同店 P03 双向服务授权并在 `ATLAS_GATEWAY_CLIENTS_JSON` 为本店授予 `atlas-evals` 调用权。在「候选发布」用凭据引用 `shared` 创建候选，交给 P03 以「网关候选」运行含安全与业务用例的冻结套件。选离线断言或独立共享裁判，每条至少预留两次候选调用。取得双档实测及核心门禁均通过的同一份报告后，在「P03 发布验收」选目标节点、填评测编号并「核验并启用」。候选过期或策略变化需重新评测。

[网关启用](docs/GATEWAY_SETUP.md)

[独立工作树管理](docs/WORKTREES.md)

## 候选试调与版本签收

原有空店必须先有可用模型才可评测。现在候选仅向获授权的评测服务开放，按同店清单和调用记录校验实测证据，未签收前不能承接客户流量。

单机可做移交和审批。对外开放模型仍需 P03 绑定、真实提供方、独立凭据、限额和签收。

[业务复核](docs/BUSINESS_REVIEW.md) · [页面复核](docs/FRONTEND_REVIEW.md) · [部署与账号](docs/DEPLOYMENT_REVIEW.md) · [升级和回退](docs/UPGRADE.md) · [就绪检查](docs/READINESS.md)

下图来自本机 HTTPS 配置，使用独立空库创建管理员后登录。没有导入演练数据。部署时先用 `/health` 确认进程存活，再检查 `/ready` 和管理员接口 `/api/admin/readiness`。上游凭据及模型效果另行验收。

![模型治理网关首次登录](docs/media/production.png)

## 复现视频中的案例

在另一份全新克隆的仓库目录里运行下面的命令。若本机已运行当前项目，先停止前一实例或在首次启动时加上 `--port 新端口`。样本只写入全新的本机验收库，不能导入已经创建管理员的实例。

```bash
./scripts/atlas.sh up --offline
./scripts/atlas.sh seed --prompt
./scripts/atlas.sh status
```

用 `admin-a` 和刚设置的样本口令登录。B 店账号为 `admin-b`，两店数据彼此隔离。录制使用合成数据和显式离线的模型配置。录制使用独立离线档。在全新目录使用 `./scripts/atlas.sh up --offline` 才会建立该档位。

1. 在「路由总览」确认使用离线适配器，查看主备节点并切换到本月三级配额。
2. 保持逻辑模型为 `atlas-auto`、业务场景为自动识别，先提交常规咨询，再输入包含投诉意图的合成问题。
3. 对照两次实际响应。常规咨询选择 `atlas-lite`，投诉安抚选择 `atlas-pro`。点击「查看本次调用」核对请求标识、策略版本和用量，清空筛选后对照两条账单。

两次试调使用同一版本策略和离线适配器，仅记录本地配额与模拟费用，不修改供应商配置或密钥。

[打开或下载 MP4](docs/media/walkthrough.mp4) · [重跑浏览器场景](e2e/README.md)

![模型治理网关的案例结果](docs/media/result.png)

## 技术栈与调用链

| 层次 | 实现 |
|---|---|
| 浏览器 | React 19、TypeScript、Vite、Node.js 22 构建，依赖见 [package-lock.json](web/package-lock.json) |
| 应用 | Python 3.12、FastAPI、SQLAlchemy、psycopg、httpx、Argon2，会话与页面同源 |
| 数据 | PostgreSQL 17、pgvector，独立数据库与文件卷。SQLite 用于隔离回归 |
| 专项依赖 | AnyIO、Chat Completions、SSE、MCP、A2A、AG-UI、A2UI 子集 |
| 模型 | Ollama CLI 默认使用 `qwen2.5:3b`，也支持兼容 Chat Completions 的 AppKey |
| 发布 | Docker 多阶段构建、非 root 运行、Compose 健康检查、GitHub Actions |

```mermaid
flowchart LR
    A["身份、策略与三级配额"] --> B["场景路由、熔断与审查"] --> C["请求凭据、用量和账单"]
    B --> D["本店业务记录与审计"]
```

共享提供方引用为 shared，默认命令行为 Ollama。AppKey 只写入部署配置。独立商业供应商需要另外设置密钥引用。未取得可信费用时保留未知值。

模型参数存放在本机 `runtime.env`。使用 AppKey 时，先执行 `./scripts/atlas.sh init --mode appkey --model 模型名`，通过安全编辑器设置 `ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`，再执行 `./scripts/atlas.sh up`。已有实例直接编辑原配置。禁止提交密钥。详见[模型接入和失败语义](docs/MODELS.md)。

## 执行脚本

| 命令 | 作用 |
|---|---|
| `./scripts/verify-release.sh fresh` | 用正式配置从版本 SQL 建立独立空库，检查两店权限、会话与本仓业务 |
| `./scripts/verify-release.sh upgrade` | 通过 Git 历史恢复上版结构，带数据升级并执行相同检查 |
| `./scripts/atlas.sh account create editor shop-a operator 运营` | 交互创建独立岗位账号 |
| `./scripts/atlas.sh account revoke editor shop-a operator` | 撤销该账号已有会话 |
| `./scripts/atlas.sh config` | 校验配置，不输出完整密钥 |
| `./scripts/atlas.sh test` | 构建页面并在隔离容器中运行后端测试 |
| `./scripts/atlas.sh logs app` | 查看近期应用日志 |
| `./scripts/atlas.sh backup` | 短暂停止业务，备份数据库和文件卷 |
| `./scripts/atlas.sh restore 备份目录 restore-check` | 在新项目和空卷里恢复，不覆盖原实例 |
| `./scripts/atlas.sh down` | 停止本仓容器，保留数据卷 |

直接开发可先安装[系统依赖](docs/OPERATIONS.md)，再运行以下命令。前端构建结果由 FastAPI 托管。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
(cd web && npm ci && npm run build)
```

## 交付范围

协议支持范围以工程说明逐项列出的交互为准。真实供应商计费、跨区域容灾、运营审批和生产容量尚需在授权环境验收。

- [产品目标与权限](docs/PRODUCT.md) · [分项验收设计](docs/DELIVERY.md) · [前端版本说明](web/docs/features/README.md)
- [后端版本与建库](versions/f-261228-atlas-gateway/update.md) · [OpenAPI 文件](docs/openapi.json) · [运维手册](docs/OPERATIONS.md)
- 可选关联仓库　[智能体安全审计](https://github.com/along315/atlas-agentsafety) · [智能体评测](https://github.com/along315/atlas-evals) · [模型训练与对齐](https://github.com/along315/atlas-tuning)
- 实现参考　[litellm](https://github.com/BerriAI/litellm) · [A2UI](https://github.com/google/A2UI)。具体采用范围和取舍见[工程说明](docs/ENGINEERING.md)。
