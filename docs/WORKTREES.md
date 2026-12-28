# P05-06　任务工作树、差异核验与人工签收

[原工程记录](ENGINEERING.md) 说明了生产首访取消样例写入的背景。这里用独立合成仓库把同类策略变更从提案走到机器归档。合成记录只证明协作工具本身，不补签原变更，也不代表网关的生产测试已经通过。

## 在干净环境复跑

在本仓根目录运行。需要 Linux、本地支持目录锁和原子替换的文件系统、Python 3.11 及以上、`/usr/bin/git` 和支持 `-Y verify` 的 `/usr/bin/ssh-keygen`。仅用标准库。临时目录须可写并留有工作树副本及差异计算空间。无需安装网关依赖、登录、联网、模型服务或数据库。

```bash
python3 -I -B engineering/test_worktrees.py Tasks.test_lifecycle
python3 -I -B engineering/test_worktrees.py
python3 -I -B engineering/worktrees.py --help
```

首条命令在临时目录装入一个固定合成基线对象，主检出与两个任务均使用 detached HEAD。它不会把当前仓库当成测试目标。完整套件还会生成一次性测试密钥，只为 CI 机器角色签测试消息。全部临时数据随对应测试目录退出清理，工具本身没有删除工作树的命令。

| 步骤 | 实际操作 | 复核点 |
| --- | --- | --- |
| propose | 为 `policy` 锁定 `policy.json`，为 `manual` 锁定 `notes.md`，共享只读的 `contract.json` | 各任务的规格、负责人、完整基线、接口对象号及预算在同一总账内 |
| apply | 两次调用 Git 创建物理分离的工作树，各自修改一个文件 | `git worktree list --porcelain` 看到三个分离检出。另一任务仍读到各自的基线内容，主检出干净且无分支引用 |
| verify | 把合成开关由布尔真改成布尔假，检查声明式断言和真实补丁 | 独立执行的 `git diff --full-index HEAD --` 与工具生成的补丁逐字节一致。增加 1 行、删除 1 行，任务暂存区为空 |
| archive | 重新扫描、重算差异后保存事件、规格、接口和验证摘要 | 阶段为 `archived`，人工状态为 `pending`。验收后再编辑会阻断旧证据复用 |
| gate | 尝试放行演练任务 | 退出码 2，保留待审状态。演练没有升级为正式任务的路径 |

本次本地复跑使用 Python 3.12.16、Git 2.50.1，固定合成基线为 `e39c36225cab7367f44dfa477cc9b8c4ad783b79`，上述策略差异 SHA-256 为 `51c4a597f8920098e6bde61458aa28ab81294a5d14c812bec4b78cd08829f6fd`。测试以运行时独立 Git 输出作对照，不依赖这些示例数值。实际工具入口见 [worktrees.py](../engineering/worktrees.py)，反例见 [test_worktrees.py](../engineering/test_worktrees.py)，协作步骤见[仓内技能](../engineering/skills/atlas-worktrees/SKILL.md)。

## 适用范围

- 适合一台受信 Linux 主机上的同一主仓和多个分离工作树。每次从受控位置用 `python3 -I -B` 启动已审工具，参数 `--repo` 显式指向有实际 `.git` 目录的主仓根。工具不搜索默认项目，不操作远端，不创建分支、提交、合并或推送。
- 任务目录固定为主仓的同级目录 `主仓目录名--任务标识`。创建前检查空闲并独占创建，已有目录、文件、悬空链接均拒绝。总账位于主仓 `.git/atlas-worktrees/tasks.json`。目录权限 0700，按目录加排他锁，原子替换并同步磁盘。所有任务使用同一份总账，禁止通过不同克隆绕过范围冲突。
- 操作主仓、父目录与信任配置的控制进程必须受保护。让成员仅编辑各自的工作文件，外部签名者通过受信渠道取得原文与补丁。Git worktree 共享对象和管理数据，无法隔离持有同一系统身份且可修改 Git 管理目录的恶意用户。互不信任的成员应使用独立账户或容器、只读管理数据及受保护的 CI 控制器。
- 仅接收已核验来源的本地普通仓库。拒绝符号链接、子模块、外部过滤器、配置包含、稀疏检出与按需获取对象。禁用钩子、外部差异、文本转换、交互凭据、网络协议及继承的 Git 环境。工具不会读取并执行提案里的任意命令，也不会运行候选代码、模型、仓内测试脚本或解释器。外部 AI 与 CI 应在各自隔离环境中完成工作。
- 基线最多 20,000 个普通文件，展开后最多 128 MiB。任务扫描上限为 40,000 个目录项及 128 MiB 内容。每个改动文件最多 1 MiB，限 UTF-8 文本。拒绝删除、改执行位、链接和特殊文件。每份提案限 64 KiB，任务文件与冻结接口各 1–32 个，变更预算为 1–1,500 增删行之和。超出时拆分或另行评审，不通过跳过文件来压低差异。总账上限 16 MiB，接近上限时由管理员备份并规划迁移。

## 提案与并行前检查

下例解释测试使用的结构。正式协作时按目标仓实际文件和 `git rev-parse HEAD` 生成提案，将 JSON 放在工作树之外。示例中的基线只存在于合成测试。

```json
{
  "task": "policy",
  "owner": "operator",
  "base": "e39c36225cab7367f44dfa477cc9b8c4ad783b79",
  "goal": "生产禁用首访样例",
  "architecture": "仅修改读取侧默认策略，保持接口不变",
  "acceptance": "样例开关必须为布尔假",
  "rollback": "保留旧指针并关闭异常入口",
  "files": ["policy.json"],
  "interfaces": ["contract.json"],
  "max_lines": 8,
  "checks": [{"file": "policy.json", "keys": ["seed_demo"], "expected": false}]
}
```

1. **文件互斥**　按确切相对路径登记，禁止通配符、绝对路径、路径穿越、Git 管理路径、大小写别名及父子文件冲突。两个并发提案争抢同一文件时只有一个可以登记。新增文件也要明确列出。
2. **接口稳定**　各任务必须使用同一完整基线。接口清单必须引用受版本管理的实体，如 OpenAPI、数据契约或公共类型。检查主检出暂存区和实际文件，创建并行工作树前再核对其他在途工作树。任何一方不得写入对方冻结的接口。只冻结了声明文件的内容和模式，协议行为兼容性仍需契约测试。
3. **范围有界**　实际改动文件集合必须与 `files` 完全相等。未跟踪、被忽略和标记为假定未变的文件也会被发现。不要把缓存、报告或构建产物放在任务树内。检查命令不会代为暂存，任务暂存区有变更时拒绝核对。

`checks` 只支持 JSON 对象的逐键精确比较，区分布尔值和数字，最多 64 条，键深度最多 12。无适用 JSON 时显式传空数组，此时业务测试仍由 CI 签收。Python 变更按 AST 核对中文文档字符串、跨仓导入和调试调用，另用 Git 检查空白。静态检查不能证明业务正确或恶意代码安全。

## 正式任务与独立签名

下列命令用于获授权的受控仓。预先设置 `TOOL` 为受信脚本绝对路径，`PRIMARY` 为主仓根，`PLAN` 为上面的实际提案文件，`TASK` 为同一任务标识，`RECEIPTS` 为工作树外的受控空目录。退出码 0 表示该步成功，2 表示拒绝或输入错误，必须检查结果再继续。演练使用上面的独立测试即可。手工演练可在隔离仓对 `propose` 显式加 `--rehearsal`，后续 `apply` 不提供签名，此属性不可在生命周期内改变。

```bash
python3 -I -B "$TOOL" --repo "$PRIMARY" propose "$PLAN"
python3 -I -B "$TOOL" --repo "$PRIMARY" packet "$TASK" --role architect > "$RECEIPTS/architect.json"
```

控制器管理员在受保护的 `.git/atlas-worktrees/trust.json` 配置四个键 `architect`、`ai-review`、`ci`、`reviewer`。每个值是包含 `identity` 和 `key` 的对象。身份与任务标识均以小写字母开头，只含小写字母、数字及短横线，最多 48 字符。公钥为无注释的 OpenSSH Ed25519 公钥，保留算法名与编码之间的一个空格。四种身份和公钥须分别唯一，禁止作者自审。控制器仅持有公钥。私钥由对应签名方独立保管，不放进仓库、工作树或回执目录。

每个签名方先独立查看内容和相应证据，确认通过后才在己方运行下列签名命令。`SIGNING_KEY` 是该方本机私钥路径，`PACKET` 是按原样接收的对应 JSON 文件。命令生成同名附加 `.sig` 的文件，交回控制器时使用角色名，例如 `architect.sig`。禁止格式化或修改签名原文。

```bash
ssh-keygen -Y sign -f "$SIGNING_KEY" -n atlas-worktrees-v1 "$PACKET"
```

架构负责人核对意图、文件范围、接口冻结与回退方式后，控制器验证其签名再创建工作树。只在返回的 `tree` 路径中实施，使用精确提案文件，不手动切分支或暂存。

```bash
python3 -I -B "$TOOL" --repo "$PRIMARY" apply "$TASK" --signature "$RECEIPTS/architect.sig"
python3 -I -B "$TOOL" --repo "$PRIMARY" status "$TASK"
```

完成实际编辑后运行以下步骤。`diff` 只在显式请求时输出原始补丁，可能含业务内容。限授权评审通道查看，禁止把补丁直接发布到公开日志。临时索引和临时对象库把新增文件也计入 Git 差异，原任务索引保持不变。

```bash
python3 -I -B "$TOOL" --repo "$PRIMARY" diff "$TASK" > "$RECEIPTS/change.patch"
python3 -I -B "$TOOL" --repo "$PRIMARY" verify "$TASK"
python3 -I -B "$TOOL" --repo "$PRIMARY" archive "$TASK"
python3 -I -B "$TOOL" --repo "$PRIMARY" packet "$TASK" --role ai-review > "$RECEIPTS/ai-review.json"
python3 -I -B "$TOOL" --repo "$PRIMARY" packet "$TASK" --role ci > "$RECEIPTS/ci.json"
```

AI 初审服务对照规格与补丁，CI 对同一基线和补丁执行适用的测试。网关变更应关联 [原工程验证命令](ENGINEERING.md) 及实际 CI 日志。涉及提示词、模型、工具或检索时，对应 P03 回归通过且无必要用例漏跑才可出具 CI 回执。签名方应核对补丁摘要、版本与报告，在受控审查系统保留运行 ID、原始结果、审核意见和拒绝原因。工具只验证绑定到本次规格与差异的签名，不代跑外部检查，也无法独立证明签名方完成了全部业务流程。

收到两份自动回执后，控制器再次校验实际差异、架构签名和自动回执，才可生成终审材料。终审原文包含两份自动回执摘要。独立审核人审查原始规格、架构、补丁、实际回归及初审意见后，才可签发 `reviewer.sig`。

```bash
python3 -I -B "$TOOL" --repo "$PRIMARY" packet "$TASK" --role reviewer --receipts "$RECEIPTS" > "$RECEIPTS/reviewer.json"
python3 -I -B "$TOOL" --repo "$PRIMARY" gate "$TASK" --receipts "$RECEIPTS"
```

`gate` 重新验签并核对工作树。只有对应规格、差异、角色和回执全部一致才能记录 `human_gate=signed`。签收是特定快照的历史证据，`status` 不会重新判定当前代码是否可发布。正式集成仍应对目标基线和实际补丁复核，再按现有受保护流程合入。工具不会自动合入或发布，也不替代模型流量放行。

## 失败恢复与复盘

| 发现的问题 | 处理方式 |
| --- | --- |
| 范围冲突或接口变化 | 停止并行，协调责任人，恢复有效契约或将接口升级拆为先行变更。未完成的提案可以关闭后用新编号重提 |
| 检出中断或出现已有目录 | 保留原路径和 Git 登记，用 `git worktree list --porcelain` 核实归属。工具不会覆盖、强删或自动重试半成品 |
| 核验后又有修改 | 归档前重新执行 `verify`。归档后禁止覆盖旧证据，保全补丁与历史后另立任务。签名缺失、过期版本或错误身份不能转成人工通过 |
| 回执缺失、密钥轮换或信任表异常 | 维持待审，受保护的控制器核对授权和可信公钥后重新收取相应回执。禁止把签名错误降为警告 |
| 工作树需要退役 | 负责人独立确认改动已经保全，并经授权在工具之外完成工作树移除。再运行下方命令释放范围。已登记或仍存在的任务工作树无法直接关闭 |

```bash
python3 -I -B "$TOOL" --repo "$PRIMARY" close "$TASK"
```

总账按任务保存规格、冻结接口、UTC 事件、差异摘要、行数、断言数和通过的签名证据。关闭保留记录并释放互斥范围，任务编号不可复用。总账由受控主机备份，不随 Git 克隆复制。正式归档应由负责人将脱敏规格增量、可复现测试、关联评审及回退办法纳入相同受审变更。复盘遇到新的漏检先增加反例，再修补工具并保留回归证据。
