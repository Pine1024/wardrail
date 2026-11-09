# CHANGELOG

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循语义化版本。本项目只记录**已通过门禁**的变更。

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
