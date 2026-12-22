# CHANGELOG

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循语义化版本。本项目只记录**已通过门禁**的变更。

## [0.13.0] - 2026-12-22

M14 审计时间窗切片 CLI（`audit slice`）：把审计链按 `--from`/`--to` UTC 时间窗
切出子链，**seq 重编号为 1..N、prev 从 GENESIS 起重新链接、hash 用 `_digest` 逐条
重算**，使片段可脱离原链独立校验（`audit verify --file slice.jsonl --anchor
slice-anchor.json` 通过）。与 `audit query` 的区别：query 输出原链散记录（不能
独立校验），slice 输出自洽的一段。纯 stdlib，不改原链锚定语义。

### Added

- `gateway/audit_slice.py`：`audit slice` 子命令（`--audit/--from/--to/--out/--anchor-out`）。
  - 时间窗含边界；缺 `--to` 视为到最新；空窗口输出空切片（退出码 0，空结果是有效答案）。
  - 坏链拒绝切片（退出码 3）；时间参数非法（非 ISO / from>to）一次报全（退出码 2）。
  - 输出保留原记录 `ts`/`event`/`payload`，只重写 `seq`/`prev`/`hash` 使其自洽；
    同输入同参数输出逐字节一致；写出 head 锚定文件（`kind=wardrail-audit-anchor`）。
- `gateway/tests/test_audit_slice.py`（10 例）：重链、时间窗过滤、独立校验、空窗口、
  坏链拒切片、参数校验、锚定一致、确定性、统一入口可达。

### Changed

- `gateway/audit_cli.py`：挂载 `slice` 子命令（`register_slice_subcommand` + dispatch）。
- `README.md`：能力矩阵新增 M14 一行、目录清单新增 `audit_slice.py`、门禁数字 337 passed。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests sandbox/tests -q` | 337 passed |
| `python3 sim/verify_e2e.py` | E2E PASS (15/15) |
| `python3 sim/verify_v2.py` | V2 PASS (14/14) |

## [0.12.3] - 2026-12-22

文档/流程对齐：在 ROADMAP「每次执行的工作规范」新增第 0 步「同步基线」——
每轮开始前先对 `/workspace/wardrail` 执行 `git pull --rebase origin main`，
不存在则从 `https://github.com/Pine1024/wardrail.git` 克隆；拉取失败则退出本轮，
禁止在空目录上凭空新建项目。同时明确推送节奏：每日任务只 `git commit` 不推送，
每周任务收尾后统一 `git push origin main`。**不改任何运行时代码。**

## [0.12.2] - 2026-11-23

CI 门禁一致性修复：`.github/workflows/ci.yml` 的单测步骤此前只跑
`pytest gateway/tests orchestrator/tests -q`，漏了 `sandbox/tests`——
M8 进程级执行护栏（rlimit 逐项降级、环境变量白名单、强制超时、固定 argv）
只在本地门禁被验证，CI 里完全没有覆盖。补齐后 CI 与 ROADMAP 规定的
门禁命令一致。不改任何运行时代码。

### Fixed

- CI 单测步骤改为 `pytest gateway/tests orchestrator/tests sandbox/tests -q`
  （与 ROADMAP「跑门禁」章节及 README「30 秒上手」的命令一致）。

### Verified

- 本地门禁 `327 passed` / E2E PASS (15/15) / V2 PASS (14/14) 不变
  （本项只改 CI 配置，不影响测试结果）。

## [0.12.1] - 2026-11-20

路线图 M13：文档与实现对齐（收敛轮）。不改任何运行时代码，只把 README 里
靠手写的数字与清单对回实测——写少了同样是"文档对不上测试"。

### Fixed

- `README.md`「30 秒上手」的门禁数字停留在 M9 时期（`312 passed`），
  修正为实测 `327 passed`；
- 能力矩阵 `test_approvers.py` 标注 17 例，实测 21 例，修正；
- README 目录清单补上已有的 `policy_diff.py`（M12）。

### Verified

- 能力矩阵逐文件比对实测：其余 8 个测试文件标注数与 `pytest -q` 一致；
- 「30 秒上手」四条命令原样执行通过：`policytest` PASS（5 用例 / 6 断言）、
  `orchestrator run examples/tasks/benign.json` → `status=completed`；
- 门禁：`327 passed` / E2E PASS (15/15) / V2 PASS (14/14)。

## [0.12.0] - 2026-11-20

路线图 M12：策略变更对照 CLI。M3 让策略可以多版本共存与一键回滚之后，
"新版到底改了什么"仍要人肉对两份 JSON——一条命令列清规则增删改、复核线/
配额/审批人名单变化，退出码与 `diff(1)` 同义，可直接进 CI 作改版门禁。

### Added

- `gateway/policy_diff.py`：`python3 -m gateway policy diff OLD.json NEW.json [--out FILE]`
  - 规则差异：新增 / 删除 / 修改（逐字段 old→new），按规则 id 与字段名排序，
    规则在 JSON 数组中的顺序不影响结果（语义级比较，经策略加载归一化）；
  - 全局配置变化（name / version / default_effect / review_floor /
    risk_ceiling）与 `quotas` 逐 key 对照；
  - 审批人白名单变化只报**名单**（`approvers_added` / `approvers_removed`），
    密钥明文不进报告（M5 边界不变：密钥仍是明文放策略 JSON，diff 不回显）；
  - 报告携带两份策略 hash（与裁决留痕的 `policy_hash` 同源，可对上审计链）；
  - `--out` 写文件（stdout 不重复输出）；同输入同参数输出逐字节确定；
  - 退出码：0 一致 / 1 有差异 / 2 输入错误（文件缺失、JSON 非法、策略校验
    失败、子命令非法）；两份文件各自的错误一次报全。
- `python3 -m gateway policy diff` 统一入口可达（`gateway/__main__.py`）。
- 测试：`gateway/tests/test_policy_diff.py`（15 例），全量门禁 327 passed。

### 边界

- 只做两份本地策略文件的确定性对照；多版本策略目录里的版本文件
  （`name@version.json`）本身是策略 JSON，直接当两个文件传参，不做
  `--registry` 选择器；
- 不做影响面分析（哪些请求会被改判）——那是 policytest（M7）的职责，
  改版前后各跑一遍用例集即知；diff 只回答"改了什么"。

## [0.11.0] - 2026-11-15

路线图 M11：审计取证解释 CLI。M9 query 与 M10 report 之后，事后取证
"这一条裁决到底发生了什么——命中哪条规则、谁批的、票据何时消费、执行成没成"
一条命令即可回答，与 query（过滤明细）、report（聚合摘要）互补。

### Added

- `gateway/audit_explain.py`：`python3 -m gateway audit explain`
  - `--decision-id` / `--seq` 二选一定位决策记录，输出结构化解释 JSON：
    explanation（effect / risk / rule_id / signals / obligations / policy_hash /
    fingerprint / actor / tool / task_id / step）+ decision 完整记录；
  - 链内关联事件（确定性规则，只取 payload 顶层键）：
    approval_requested / approval_consumed 按指纹匹配，approval_signed /
    approval_granted / approval_denied 按票据号串联，quota_consume /
    quota_exceeded 按 actor+tool+task 三元组，tool_result 按 task+tool 二元组；
  - `--out` 写文件（stdout 不重复输出）；同链同参数输出逐字节确定；
  - 退出码语义（沿用 M4/M9/M10，无 4）：0 解释生成 / 2 输入错误（文件缺失、
    JSONL 损坏、参数非法、指定对象不存在或非决策事件）/ 3 哈希链损坏。
- `python3 -m gateway audit explain` 统一入口可达；export 导出件
  （无 gateway、无策略）同样可解释。
- 测试：`gateway/tests/test_audit_explain.py`（16 例），全量门禁 312 passed。

### Fixed

- `gateway/tests/test_audit_report.py::test_day_miss_is_exit_zero_with_zero_counts`：
  原用"当天减 3 天"的墙钟日期断言 day 过滤未命中，随真实日期漂移会撞上夹具
  固定日期（2026-11-12/13）导致门禁偶发红；改为从夹具基准日推导未命中日期，
  不再依赖真实时间。

### 边界

- **链不完好拒绝解释**（退出码 3，不输出任何内容）：与 export/query/report
  同一原则，不把坏链当复核证据；
- 关联是"同一链内按显式键匹配"，不推断审批与消费之间的因果关系；不做跨链
  关联、不解析 payload 嵌套字段；不回放裁决（payload 未记录完整请求参数）。

## [0.10.0] - 2026-11-14

路线图 M10：审计日报 CLI。事后复盘"某 agent 某天被拒了多少次、命中哪条规则最多、
配额超限几次"不再需要人肉数 JSONL——一条命令输出聚合摘要，与 M9 query
（过滤明细）互补。

### Added

- `gateway/audit_report.py`：`python3 -m gateway audit report`
  - 聚合维度：事件类型分布 / 决策 effect 分布（allow/deny/require_approval）/
    按 actor 聚合（total / allow / deny / require_approval / quota_exceeded）/
    Top 命中规则（按次数降序、并列按 rule_id 升序，`--top` 截取，默认 5）/
    tool_result 成败计数（payload.ok 严格为 True 计成功）；
  - `--day`（记录 ts 的 UTC 日期前缀）与 `--actor`（payload.actor 精确匹配）
    过滤可组合；`--actor` 会排除 payload 无 actor 的记录（如 tool_result）；
  - 输出 JSON（stdout 或 `--out` 文件），报告含链 head 与范围内记录数，
    同链同参数输出逐字节确定；
  - 参数加载期全量校验，非法项一次报全（day 格式 / top 非负 / actor 非空白）。
- 退出码语义（沿用 M4/M9，无 4——日报不涉及锚定）：0 报告生成（含空链与
  0 命中）/ 2 输入错误（文件缺失、JSONL 损坏、参数非法）/ 3 哈希链损坏。
- `python3 -m gateway audit report` 统一入口可达；export 导出件
  （无 gateway、无策略）同样可出日报。

### 边界

- **链不完好拒绝出报告**（退出码 3，不输出任何内容）：与 export/query 同一
  原则，不把坏链当复核证据；
- 只做本地确定性聚合：不做实时监控、不做推送/告警、不做图表；聚合键只取
  payload 顶层字段，不解析嵌套结构。
- 测试：`gateway/tests/test_audit_report.py`（18 例），全量门禁 296 passed。

## [0.9.0] - 2026-11-13

路线图 M9：审计查询 CLI。事后复核"某 agent 某天被拒了哪些动作、命中哪条规则"
不再需要手工翻 JSONL——一条命令按条件过滤，输出与源链逐字段一致的完整记录。

### Added

- `gateway/audit_query.py`：`python3 -m gateway audit query`
  - 过滤维度：`--actor` / `--day`（记录 ts 的 UTC 日期前缀）/ `--effect`
    （allow/deny/require_approval）/ `--rule-id` / `--event`，可自由组合；
  - 输出 JSONL（stdout 或 `--out` 文件），记录与源链逐字段一致（保留原
    seq/hash，可回源链核对——查询结果是过滤视图，不作为独立校验对象）；
  - `--limit` 截取链序前 N 条命中记录；
  - 过滤参数加载期全量校验，非法项一次报全（day 格式 / effect 枚举 / limit 非负）。
- 退出码语义（沿用 M4，无 4——查询不涉及锚定）：0 查询完成（含 0 命中）/
  2 输入错误（文件缺失、JSONL 损坏、参数非法）/ 3 哈希链损坏。
- `--day` / `--effect` / `--rule-id` 取 decision 类事件 payload 顶层键；
  非 decision 事件（如 quota_consume）按 `--event` / `--actor` 过滤。

### 边界

- **链不完好拒绝查询**（退出码 3，不返回任何记录）：与 export 同一原则，
  不把坏链当复核证据；
- 只做本地确定性过滤：不做检索服务、不做正则/模糊匹配、不解析 payload 嵌套字段；
- 测试：`gateway/tests/test_audit_query.py`（18 例），全量门禁 278 passed。

## [0.8.0] - 2026-11-11

路线图 M8：进程级执行护栏。`sandbox/` 包（stdlib-only），shell 类副作用
从裸 `subprocess` 收敛到"资源上限 + 环境收敛 + 强制超时"的统一入口。

### Added

- `sandbox/runner.py`：
  - `SandboxRunner.run(argv, workdir, timeout)`：固定 argv + `shell=False`；
    字符串拼接 / 非字符串项 / 空 argv 在进入子进程前以 `GuardError` 拒绝
    （fail-closed，不产生半执行状态）；
  - rlimit 四项（AS / NPROC / FSIZE / CORE=0）**逐项降级**：目标值高于宿主
    hard limit 时取 hard（只收紧不放宽），宿主拒绝修改时沿用现状——
    单项失败不拖垮整条执行链路（吸收旧版 wd_sandbox 的 setrlimit 崩溃教训）；
    降级记录由父进程按 `getrlimit` 预先计算，随 `ExecResult.degraded_limits`
    确定性留痕；
  - 环境变量白名单：未列入变量对子进程不可见，白名单可配置；
  - 强制超时：超时强杀并标记 `timed_out`；`timeout` 有硬上限
    （`MAX_TIMEOUT_SECONDS=3600`），调用方不能超大 timeout 事实上关闭超时；
  - 命令不存在 / 不可执行返回 127 / 126 结构化结果，不抛子进程异常。
- `sandbox/tests/test_runner.py` 18 例：断言语义（拒绝 / 收敛 / 超时 /
  降级 / 子进程内可观测限制），并含与 `orchestrator.tools` 的集成用例。

### Changed

- `orchestrator/tools.py`：`shell.echo` 改经 `SandboxRunner` 执行；
  对外行为不变（固定 argv、超长文本拒绝、成功返回 stdout）。
- 单测门禁扩为 `pytest gateway/tests orchestrator/tests sandbox/tests`
  （`pytest.ini`、`Makefile` 同步）；README / ROADMAP / THREAT-MODEL
  同步护栏边界声明：**资源与流程限制，不是 OS 级隔离**（禁止事项 1 不变）。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests sandbox/tests -q` | 全绿（260 passed，新增 18 例） |
| `python3 sim/verify_e2e.py` | E2E PASS (15/15) |
| `python3 sim/verify_v2.py` | V2 PASS (14/14) |

### Known limitations

- rlimit 是软限制：有权限的进程可自行放宽；网络在进程级无强制力。
  护栏不提供隔离性，隔离由部署方（容器档平台）负责；
- 降级记录反映父进程视角的宿主限额，子进程内个别 setrlimit 被拒绝时
  沿用宿主现状（该限制保持宿主既有上限，不会比不设更宽）；
- 不做容器模式（旧 docker 档已随治理层轻量化迁移移除，见 ROADMAP 禁止事项 1）。

## [0.7.0] - 2026-11-09

路线图 M7：策略测试框架。`{given, expect}` JSON 用例集 + `policytest` 子命令，
策略变更一条命令验收，可作 CI 门禁。

### Added

- `gateway/policytest.py`：
  - 用例集 DSL：`{policy, workspace?, allow_hosts?, cases: [{name, given: [请求...], expect: [裁判...]}]}`；
    每条期望可断言 effect / rule_id / risk / requires_approval 四字段，不写不断言；
  - 加载期全量校验，错误一次报全（`SuiteError`）：未知字段、given/expect 条数不齐、
    请求非法、effect 非法等；
  - 每个用例用全新引擎：配额计数、审批票据不跨用例串扰，结果与用例顺序无关；
  - 失败报告固定包含：用例名、第几条请求、期望 vs 实际、命中规则；
  - 退出码语义：0 全部通过 / 1 有断言失败 / 2 用例集或策略文件非法。
- `python3 -m gateway policytest suite.json` 子命令（与 `audit` 同级分发）；
  被测策略支持单份 JSON 或 M3 策略目录（name@version.json + routing.json）。
- 示例用例集 `examples/policy-tests/default-suite.json`（对 default 策略 5 用例 / 6 断言）。

### Changed

- 无行为变更：`gateway/policytest.py` 是纯增量模块，engine / server / executor 均未改动；
  `gateway/__main__.py` 仅新增 `policytest` 子命令分发。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests -q` | 全绿（242 passed，新增 17 例） |
| `python3 sim/verify_e2e.py` | E2E PASS (15/15) |
| `python3 sim/verify_v2.py` | V2 PASS (14/14) |

### Known limitations

- 只断言 effect / rule_id / risk / requires_approval 四字段，不做自定义匹配表达式；
- 每用例独立引擎意味着配额测试只能表达"单用例内累积"，不能表达跨用例累计；
- 不做覆盖率统计、不用例集间继承/参数化。

## [0.6.0] - 2026-11-08

路线图 M6：工具调用格式适配。OpenAI / Anthropic tool-call JSON ↔ `ActionRequest`
双向映射，只做映射不引 SDK。

### Added

- `gateway/toolcall.py`：
  - `from_openai` / `to_openai`：chat-completions tool_call（`function.arguments`
    为 JSON 字符串）与 `ActionRequest` 互转；
  - `from_anthropic` / `to_anthropic`：tool_use 内容块（`input` 为 JSON 对象）
    与 `ActionRequest` 互转；
  - `ToolCallFormatError`：畸形输入的结构化错误（`code` ∈ not_an_object /
    missing_field / bad_type / bad_json，附 `to_dict()`），是 `ValueError`
    子类，调用方可统一捕获；除该类型外不允许任何异常逃逸。
- 无损往返：`id` / `type` 等元数据存入 `request.context["toolcall"]` 回写时
  优先还原；无元数据时回写用确定性派生 ID（`call_`/`toolu_` + 指纹前缀）。
- 同一动作在两种格式下解析出相同 tool/args/指纹（映射不改变治理语义）。

### Changed

- 无行为变更：`gateway/toolcall.py` 是纯增量模块，engine / server / executor 均未改动。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests -q` | 全绿（新增 31 例） |
| `python3 sim/verify_e2e.py` | E2E PASS |
| `python3 sim/verify_v2.py` | V2 PASS |

### Known limitations

- 只做映射：不解析流式响应、不维护各家 SDK 兼容矩阵、不做网络请求。
- 派生 ID 是指纹前缀，仅保证确定性回写，不代表真实供应商会话 ID。

## [0.5.0] - 2026-11-07

路线图 M5：审批人身份与角色。审批人白名单 + 审批动作签名，拒绝匿名与自审。

### Added

- `gateway/approvers.py`：`ApproverRegistry`（白名单与 HMAC-SHA256 签名）、
  `parse_approvers`（策略 `approvers` 配置校验，错误一次报全）、
  `signature_digest`（审计用 sha256 摘要，原始签名不落审计）。
- 策略顶层新增 `approvers` 字段：`{审批人: {"secret": "..."}}`；加载期校验
  （缺 secret / 空值 / 未知字段 / 非对象均拒绝启动）。
- 审批身份三条规则：
  - **白名单**：未登记审批人 approve/deny 一律拒绝（HTTP 403）；
  - **动作签名**：每次审批必须带 `HMAC-SHA256(secret, ticket_id + "\n" + action + "\n" + note)`，
    签名绑定票据 + 动作 + 备注三元组，缺签/错签拒绝（HTTP 401）；
  - **自审禁止**：发起人（`request.actor`）不得批准自己的动作（HTTP 403），
    始终生效，与是否配置白名单无关。
- 审计事件（`approval_granted` / `approval_signed` / `approval_denied`）
  记录 `approver` 与 `signature_sha256`。
- `orchestrator/gateway_client.py`：进程内与 HTTP 客户端的 approve/deny
  均支持可选 `signature` 参数。

### Changed

- **未配置 `approvers` 时行为同 0.4.0**（不做身份校验，零配置可用）；
  配置后立即强制白名单 + 签名。多版本策略下白名单取默认版本配置（与配额同理）。
- 审批接口错误状态码细分：签名错 401、未登记/自审 403、状态机迁移冲突 409（不变）。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests -q` | 194 passed（新增 17 例） |
| `python3 sim/verify_e2e.py` | E2E PASS (15/15) |
| `python3 sim/verify_v2.py` | V2 PASS (14/14) |

### Known limitations

- `approvers.secret` 明文存于策略 JSON：能读策略文件的人就能签名；
  密钥保管、轮换、人员进出白名单由部署方负责（见 docs/THREAT-MODEL.md 第 4 节）。
- 不做口令轮换、多因子、集中式身份系统；身份来自部署方，
  wardrail 只验证"这个人对这张票据有没有合法签名"。

## [0.4.0] - 2026-11-06

路线图 M4：审计导出与离线校验。`wardrail audit export/anchor/verify` CLI，
head 哈希外部锚定，锚定缺失或不匹配时明确报"无法证明未被重算"。

### Added

- `gateway/audit_cli.py`：三个子命令，接入 `python3 -m gateway audit ...`。
  - `export`：链完好才允许导出（坏链拒绝固化成假证据，退出码 3），
    可同时写出 head 锚定文件（`--anchor-out`）。
  - `anchor`：只写 head 锚定文件（kind/version/head/count/ts），不导出记录。
  - `verify`：只用 stdlib 从零重算哈希链，不需要起 gateway、不需要策略文件；
    未提供锚定、锚定缺失/损坏、head 或 count 不匹配 → 退出码 4 并明确报
    "无法证明未被重算"；就地篡改检出 → 退出码 3。
  - 退出码语义：0 通过 / 2 输入错误（文件缺失、JSONL 损坏）/ 3 哈希链损坏 /
    4 无法证明未被重算。
- 锚定文件只是"某时刻 head 是 X"的纸条：wardrail 负责生成，不代管存放；
  抗抵赖强度取决于运维把锚定同步到独立存储（WORM / 对象存储）。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests -q` | 173 passed（新增 13 例） |
| `python3 sim/verify_e2e.py` | E2E PASS (15/15) |
| `python3 sim/verify_v2.py` | V2 PASS (14/14) |

### Known limitations

- 锚定不做 Webhook 推送：独立文件 + 运维同步已满足验收，不引入网络依赖。
- 导出/校验不做自动轮转与压缩；审计量增长时手动 `export` 归档。
- 锚定文件与审计存放在同一账号/同一台机器时，有写权限者可连纸条一起重写——
  这是哈希链方案的固有边界，不是 bug（见 docs/THREAT-MODEL.md）。

## [0.3.0] - 2026-11-06

路线图 M3：策略包版本化与灰度。多版本策略共存、按 actor 确定性灰度、
一键回滚，决策可追到 version + hash。

### Added

- `gateway/registry.py`：`PolicyRegistry` 加载策略目录
  （`name@version.json` 多版本共存 + 唯一的 `routing.json` 路由配置）。
  加载期校验一次报全：缺 `routing.json`、文件名与内容 name/version 不一致、
  路由指向不存在的版本、canary 字段非法等。
- 灰度路由 `routing.json`：`default_version` + 有序 `canary` 规则
  （`actors` fnmatch 通配 / `percent` 0–100 确定性分桶，分桶键
  `sha256(name|actor)`）。同一 actor 在同一配置下永远落同一版本，可回放复核。
- `PolicyRegistry.rollback(version)`：回滚 = 清空灰度 + 改默认版本，
  只重写一份 `routing.json`，各版本策略文件不动；引擎无需重启即生效。
- `gateway/engine.py`：`DecisionEngine` 支持传入 `PolicyRegistry`；
  每次 `decide` 先按 actor 解析生效版本，全程只用这一份策略求值。
  配额记账与版本无关，始终取默认版本的 `quotas`，不能靠换版本绕配额。
- `gateway/decide.py`：`Decision` 新增 `policy_version` 字段（JSON 可无损往返），
  与既有 `policy_hash` 一起把每条裁决钉到具体版本；旧版本策略只要文件还在，
  即可用原 hash 复核历史决策。
- `gateway/__main__.py`：`--policy` 现在接受策略目录（含 `routing.json`），
  单份策略 JSON 用法不变；`/v1/health` 的 policy 块新增 `version`。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests -q` | 160 passed（新增 17 例） |
| `python3 sim/verify_e2e.py` | E2E PASS (15/15) |
| `python3 sim/verify_v2.py` | V2 PASS (14/14) |

### Known limitations

- 不做策略分发的托管服务：切版本就是编辑 `routing.json`（或调 `rollback`），
  不提供推送/热下发。
- 旧版本可复核的前提是其策略文件仍保留在目录里；删掉 `name@N.json` 后
  该版本 hash 只能靠外部留存的策略文件复核。
- 灰度分桶基于 actor 名哈希，不含时间因素：调整 `percent` 只影响新裁决。



## [0.2.0] - 2026-11-06

路线图 M2：预算与配额。三维预算补齐时间维度，gateway 侧新增按 actor 的日配额。

### Added

- `orchestrator/executor.py`：`Budget` 增加 `max_seconds`（墙钟时间），
  每步执行前检查，超限按 `budget_exceeded` 结束且 `message` 明确说明是
  步数/金额/时间哪一维超限；执行器把工具成本声明进请求
  `context.declared_cost`，供 gateway 配额记账。计划 JSON 的 `budget`
  支持 `max_seconds` 字段。
- `gateway/quota.py`：`QuotaStore` 按 actor 的日配额（`max_steps_per_day` /
  `max_cost_per_day`），UTC 日界、跨日自动重置；检查与消耗同一把锁内
  原子完成，并发不超发；`aggregate_usage` 按 actor + UTC 日聚合审计事件。
- `gateway/policy.py`：`PolicySet` 新增可选 `quotas` 顶层字段，加载期校验
  （负数/未知字段/空上限一次报全）。
- `gateway/engine.py`：求值链固定顺序更新为
  `分级 → 配额熔断 → 上限熔断 → 规则匹配 → 复核升级 → 票据 → 审计`；
  配额超限直接 `deny`（reason 含 `quota_exceeded`），**不产生审批票据**；
  `quota_consumed` / `quota_exceeded` 事件与裁决同一条哈希链。
- `gateway/policies/default.json`：示例 `ratelimited` actor（日步数上限 2）。
- `sim/verify_e2e.py`：新增配额场景 2 项（超限拒绝无票据 / 审计聚合），13 → 15 项。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests -q` | 143 passed（新增 15 例） |
| `python3 sim/verify_e2e.py` | E2E PASS (15/15) |
| `python3 sim/verify_v2.py` | V2 PASS (14/14) |

### Known limitations

- 配额为单实例内存记账：进程重启当日计数清零（审计链上的消耗事件仍可逐条复核）；
  不做分布式配额，不做计费。

## [0.1.0] - 2026-11-03

首个成型版本：仓库骨架 + 路线图 M1（治理内核最小闭环）。
这不是增量发布，而是仓库的起点，因此下面按能力域列全量内容。

### Added

**gateway —— 策略裁决内核（可独立部署，零第三方依赖）**

- `policy.py`：策略即 JSON（`default_effect`/`review_floor`/`risk_ceiling` + 规则数组）。
  加载期全量校验，错误一次性报全；求值顺序固定为 `(priority 降序, id 升序)`，
  同一条策略在任何进程中结果一致，可回放复核。
- `risk.py`：L0–L4 五级风险；声明等级 + 参数启发式（路径穿越、越界绝对路径、
  shell 元字符、非白名单主机、超阈值金额），**只升不降**，每次提升都留下信号名。
- `decide.py`：`ActionRequest` / `Decision` 数据契约，可无损走 JSON；
  动作指纹 = `sha256(tool, args, actor, task_id, step)`，用于审批绑定。
- `engine.py`：固定求值链 `分级 → 上限熔断 → 规则匹配 → 复核升级 → 票据 → 审计`。
  无规则命中按默认拒绝；`risk_ceiling` 之上的动作**不可审批放行**。
- `approvals.py`：一次性审批票据，绑定动作指纹、默认 15 分钟过期、支持 N 人会签
  （同一人重复签字不计数）；进程重启后在途票据全部失效（失效方向为拒绝）。
- `audit.py`：append-only 哈希链（JSONL，fsync 落盘），可检测就地篡改与删行，
  支持并发写入与续写。
- `server.py`：stdlib HTTP 接入，Bearer 鉴权、1MB 请求体上限、
  `200 不等于放行`（只有 `decision.effect == "allow"` 才是允许）。
- `policies/default.json`、`policies/strict.json` 两套示例策略。

**orchestrator —— 执行器与工具层**

- `executor.py`：按计划逐步执行，每步先取裁决；`deny` 即停、`require_approval` 挂起、
  预算（步数/金额）在**执行前**校验；支持 `resume_from` 从挂起点续跑；
  策略服务失联时直接停止（fail-closed）。
- `tools.py`：全部副作用收敛处（`fs.list/read/write/delete`、`http.get`、
  `shell.echo`、`payment.charge`），路径越界由 `gateway.paths` 拦截。
- `gateway_client.py`：`InProcessGateway` 与 `HttpGateway` 行为等价，便于快测与真实链路。
- `cli.py`：`python3 -m orchestrator run <plan.json>`，退出码 0 完成 / 2 参数或计划错误 /
  3 拒绝 / 4 待审批 / 5 预算耗尽。

**sim —— 仿真验证**

- `sim/verify_e2e.py`：真起 HTTP 服务、真审批、真落盘的端到端链路，13 项断言。
- `sim/verify_v2.py`：治理语义验证（复核升级、显式豁免、风险上限、票据绑定/一次/过期/
  会签、篡改检测、策略确定性、默认拒绝、接入层防护、失联即停），14 项断言。

**docs**

- `README.md`：定位、30 秒上手、能力矩阵（只列已验证项）、明确不承诺项。
- `docs/ARCHITECTURE.md`、`docs/POLICY-SPEC.md`、`docs/THREAT-MODEL.md`。

### Security

- 默认拒绝：未命中任何规则、参数解析异常、策略服务不可达，一律不执行。
- 审批不可挪用：票据与动作指纹绑定，换参数/换步骤/换任务即失效。
- 审批不可复用：票据消费后作废，重放退回重新审批。
- 审计可追溯：每条裁决带 `policy_hash` 与 `decision_id`，与结果事件同链。

### Verified

| 门禁 | 结果 |
|---|---|
| `python3 -m pytest gateway/tests orchestrator/tests -q` | 128 passed |
| `python3 sim/verify_e2e.py` | E2E PASS (13/13) |
| `python3 sim/verify_v2.py` | V2 PASS (14/14) |

### Known limitations

- 审计为无密钥哈希链：能发现就地篡改，不能抵抗有写权限者重算全链（外部锚定见 M4）。
- 审批接口当前无审批人身份校验，任何能访问 gateway 的人都能批准（见 M5）。
- `payment.charge` 为模拟记账；`shell.echo` 仅以固定 argv 执行，不做通用命令执行。
- 路径限制属策略层校验，**不是** OS 级隔离。
