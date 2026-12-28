# 独立启动网关和发布第一条 CLI 路由

网关有两层开关。部署选择共享适配器使用哪种模型，店铺管理员决定是否向该适配器放行请求。新部署的共享适配器默认使用 Ollama CLI 和 `qwen2.5:3b`。PostgreSQL 正式档位的主备节点初始均停用。只设置模型变量不会自动开放店铺流量。

## 只运行本仓的离线验收

在全新工作目录按[快速开始](QUICKSTART.md)准备 Docker Compose，运行以下命令。无需配置 P03 或模型密钥。

```bash
bash scripts/atlas.sh up --offline
bash scripts/atlas.sh seed --prompt
bash scripts/atlas.sh status
```

默认入口为 `http://127.0.0.1:8615`，改过端口时以启动日志为准。用 `admin-a` 和刚设置的演示口令登录。「路由总览」应显示「离线模式」。在「模型试调」分别输入常规咨询和投诉，保持逻辑模型 `atlas-auto`、场景自动识别。两次应分别路由到 `atlas-lite` 和 `atlas-pro`，点击「查看本次调用」可以核对配额、估算用量和合成费用。此演练不访问真实模型。结束后运行 `bash scripts/atlas.sh down`，保留数据卷。

## 连接真实模型

真实模型的发布依赖 P03 的同店评测报告。网关可以独立部署，无法访问报告时会明确拒绝发布。以下步骤使用另一份全新工作目录和独立卷。两套环境同时运行时为新环境追加 `--port 18615`，避免占用演示端口。

### 1. 准备本地模型和店铺

在仓库根目录使用 [运维手册](OPERATIONS.md) 中的 Docker Compose 环境。以下为独立验收库首次初始化示例，实际商户请使用下文正式档位。

```bash
bash scripts/atlas.sh init --mode cli --model qwen2.5:3b
```

使用受限编辑器检查 `runtime.env`。已有文件不会被初始化命令覆盖。CLI 初始化默认写入 `ATLAS_GATEWAY_PROFILE=production`。**只在隔离验收库**将该行改为 `demo`，并确保 `ATLAS_ENV=development`。本仓托管的 Ollama 应有以下配置。

```dotenv
ATLAS_LLM_MODE=cli
ATLAS_LLM_MODEL=qwen2.5:3b
OLLAMA_HOST=http://ollama:11434
ATLAS_GATEWAY_PROFILE=demo
```

```bash
bash scripts/atlas.sh config
bash scripts/atlas.sh up
bash scripts/atlas.sh admin owner-a shop-a 管理员
```

首次启动会在对应卷内准备模型，需要可用的拉取网络和磁盘空间。管理员口令由命令交互读取。若已有账号，省略创建管理员的命令。进入控制台时仅创建缺失的策略，不自动生成商品。离线演练可在另一套独立空库执行 `bash scripts/atlas.sh seed`，这会创建测试账号和商品。该命令要求未配置服务互联，使用前先核对 [初始化条件](OPERATIONS.md)。

### 2. 连接 P03 评测服务

为每个店铺生成仅用于网关读取 P03 的独立随机令牌，例如由密码管理器生成 32 字节随机数并转成十六进制。分别合并到 P03 和 P05 的 `.env`，保留已有条目。示意地址及占位文本必须替换成实际值。使用从 P05 容器可达的 HTTPS 地址，地址末尾不加 `/api`。令牌只存于受限文件或密钥系统，避免出现在命令行、日志和截图中。

P03 接收入站请求。

```dotenv
ATLAS_SERVICES_JSON='[{"name":"atlas-gateway","shop_id":"shop-a","token":"<两端一致的随机服务令牌>"}]'
```

P05 指定出站目标。

```dotenv
ATLAS_PEERS_JSON='{"atlas-evals":{"shop-a":{"url":"https://evals.example.invalid","token":"<两端一致的随机服务令牌>"}}}'
```

在 P03 仓库运行 `bash scripts/atlas.sh up` 使服务凭据生效。使用同店评测账号在 P03 执行一次完整评测。若在空库验收，可先由管理员调用 `POST /api/catalog/sync` 登记合成用例，再调用 `POST /api/runs`，请求体为 `{"target":"fixed","judge":"offline","threshold":0.95}`。从 `GET /api/runs/{id}` 复核运行已完成、没有跳过用例、安全用例全部通过并且 `gate=true`。此报告只能用于演示档位的接入测试，无法证明真实模型质量。

把本店通过的报告编号替换到 P05 的 `runtime.env`，随后在 P05 仓库运行 `bash scripts/atlas.sh config` 和 `bash scripts/atlas.sh up`。

```dotenv
ATLAS_GATEWAY_GATES_JSON='{"shop-a":{"shared":"<本店通过的评测编号>"}}'
```

### 3. 发布并核对一次调用

1. 以本店管理员身份登录，在「供应商路由」打开主供应商配置。启用节点，选择「外部模式」，凭据引用填 `shared`，保存路由。对应接口为 `PUT /api/gateway/providers/primary`。先从 `GET /api/gateway` 获取当前版本，把下例中的 `1` 替换为该版本。
2. 确认顶部显示「本地 CLI」。在「模型试调」选择 `atlas-auto`，核对通道后勾选外部调用确认项，发送短问题。查看本次调用，核对来源 CLI、实际模型、策略版本和请求编号。调用方只发送逻辑模型名，实际部署由服务端控制。
3. 使用 HTTP 客户端时，为每个业务动作生成独立的 `Idempotency-Key`，在同一身份下复用已受理的键会返回 409。流式交付在结果审查后分片。超时或中断时先核对账单，切勿直接更换请求键重试。

发布请求体如下。

```json
{"version":1,"enabled":true,"mode":"external","secret_ref":"shared"}
```

试调 `POST /api/v1/chat/completions` 的请求体如下。

```json
{"model":"atlas-auto","messages":[{"role":"user","content":"春天之后是什么季节？只回复两个汉字。"}]}
```

响应中的 `gateway.mode` 为 `external`，`gateway.source` 为 `cli`。CLI 与 AppKey 的 Token 使用适配器实际报告的计数。上游未返回用量时不生成计数，费用缺失时返回 `cost_cents=null` 并标记待核对。离线字符估算和合成美元价目只用于演练。

## 正式档位与 AppKey

正式环境使用独立数据库，初始化时指定 `--production https://实际域名`，配置 HTTPS 反向代理，并在 `runtime.env` 设 `ATLAS_GATEWAY_PROFILE=production`。先用隔离验收部署取得 P03 正式评测报告，避免新网关尚未放行时自我依赖。目标必须为 `advisor` 或 `harness`，裁判为 `gateway`，裁判实际使用外部通道并覆盖待发布的物理模型。用报告的实际目标、运行编号及 64 位数据指纹替换以下对应值。生产服务调用还需配置 [调用方白名单](ENGINEERING.md)。

```dotenv
ATLAS_GATEWAY_GATES_JSON='{"shop-a":{"shared":{"run_id":"<评测编号>","target":"advisor","dataset_digest":"<评测数据指纹>"}}}'
```

切换到 AppKey 需要服务管理员显式设置 `ATLAS_LLM_MODE=appkey`、`ATLAS_LLM_MODEL`、`ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`。使用已授权的 HTTPS 兼容端点，地址以 `/v1` 结束。密钥从受限配置传入，控制台仅填 `shared`。实际调用可能收费。变更通道或物理模型后，旧路由拒绝调用，需重新验证并发布。相同通道、模型与引用下的凭据轮换无需改写店铺策略。

## 排查

| 现象 | 复核方法 |
| --- | --- |
| 节点停用或网关未就绪 | 核对部署档位、店铺和节点开关，确认已发布有效路由。 |
| 发布返回 409 | 刷新查看当前策略版本，再核对报告目标、指纹、用例完整性及裁判模型。 |
| 发布返回 503 | 在 P03 检查评测编号及店铺归属，核对两端互联凭据、地址与连通性。 |
| 调用返回 503 | 按请求编号查看调用明细。核对实际模型、通道、模型服务是否就绪与熔断状态。已向外部模型发出的请求不会自动再次提交。 |
| 用量或金额待核 | 通过供应商账单核对，缺失值无法推断为免费。不要将演示估算填入外部账单。 |
