# 架构与数据契约

## 1. 两个进程，一条边界

```
┌─────────────────────────────┐        ┌──────────────────────────────┐
│ orchestrator                │        │ gateway                      │
│                             │        │                              │
│  Plan ──► Executor          │        │  PolicySet ──► DecisionEngine│
│            │  ActionRequest │  HTTP  │                 │            │
│            ├───────────────►│───────►│                 ▼            │
│            │  Decision      │◄───────│            ApprovalStore     │
│            ▼                │        │                 │            │
│         ToolRegistry        │        │            AuditLog (hash)    │
│      （全部副作用收敛处）     │        │                              │
└─────────────────────────────┘        └──────────────────────────────┘
```

- **gateway 是内核**，可脱离 orchestrator 独立部署；它不认识任何具体工具。
- **orchestrator 依赖 gateway，反向不依赖**；它不允许自己解释策略。
- 两者之间只有 `ActionRequest` / `Decision` 两个结构，都能无损走 JSON。

## 2. 一次裁决的固定顺序

顺序即语义，任何一步都不能调换：

| # | 步骤 | 失败时的结果 |
|---|---|---|
| 1 | 风险分级（声明 + 启发式，只升不降） | 分级本身不失败；信号写入 `Decision.signals` |
| 2 | 日配额熔断（策略 `quotas` 中配置了该 actor 时） | `deny`（reason 含 `quota_exceeded`），**不产生票据**；消耗事件 `quota_consumed` / 超限事件 `quota_exceeded` 落同一条审计链 |
| 3 | `risk > risk_ceiling` | `deny`，**不产生票据**，审批也救不回来 |
| 4 | 规则匹配 `(priority 降序, id 升序)`，取第一条命中 | 无命中 → `default_effect`（默认 `deny`） |
| 5 | 规则 `allow` 但 `risk >= review_floor` 且未 `bypass_review` | 升级为 `require_approval`，加义务 `escalated_review` |
| 6 | `require_approval` → 消费票据 / 开新票据 | 票据无效 → 新开票据，义务记 `approval_failed:<原因>` |
| 7 | 落审计（`decision` / `approval_requested` / `approval_consumed`） | 审计写失败则整个裁决抛错（宁可不裁决，也不无记录地放行） |

配额语义（详见 `gateway/quota.py` 与 `gateway/tests/test_quota.py`）：

- 单实例内存记账，日界按 UTC 日期切分，跨日自动重置；**不做分布式配额、不做计费**。
- 配置了配额的 actor 每次 `decide` 消耗 1 步 + 请求 `context.declared_cost` 声明的成本，
  无论该次裁决最终放行与否——配额是资源闸门，不是放行计数器。
- 检查与消耗在同一把锁内原子完成，并发下不超发。
- 未配置配额的 actor 不记账、不留事件。

执行器侧的墙钟预算（`Budget.max_seconds`）：每步执行前检查已耗时，
超限按 `budget_exceeded` 结束，`message` 明确说明是时间这一维（区别于步数/金额）。

## 3. 数据契约

### ActionRequest

| 字段 | 类型 | 说明 |
|---|---|---|
| `tool` | str | 工具名，非空 |
| `args` | object | 参数，≤ 256KB |
| `actor` | str | 发起者标识；参与指纹，防跨主体挪用审批 |
| `task_id` | str | 任务标识 |
| `step` | int ≥ 0 | 任务内序号；参与指纹，防"批一步、跑另一步" |
| `declared_risk` | str? | 工具声明的风险等级，缺省 L0 |
| `context` | object | 透传信息，不参与裁决逻辑 |

指纹：`sha256(canonical_json({tool, args, actor, task_id, step}))[:32]`。

### Decision

| 字段 | 说明 |
|---|---|
| `decision_id` | `dec_` + 12 hex，唯一 |
| `effect` | `allow` / `deny` / `require_approval`，**唯一可执行指令** |
| `risk` | 最终风险等级（含启发式提升后的结果） |
| `rule_id` | 命中的规则；`null` 表示走了默认策略或上限熔断 |
| `reason` | 人类可读理由，含升级/票据失效等附加说明 |
| `obligations` | 附带义务：`escalated_review`、`approval_consumed`、`approval_failed:*`、规则自定义 |
| `requires_approval` | 是否等待人工 |
| `approval_ticket` | 需要审批时的新票据 id |
| `signals` | 风险提升信号（`path_traversal` 等） |
| `policy_hash` | 策略内容哈希，用于事后确认"当时用的是哪份策略" |
| `fingerprint` | 被裁决动作的指纹 |

## 4. 执行器状态机

```
                 ┌──────────────┐
   start ───────►│   step i     │
                 └──────┬───────┘
        deny ◄──────────┼──────────► allow ──► 执行工具 ──► 下一步
                        │
                 require_approval
                        │
                        ▼
                 pending_approval（返回票据，任务挂起）
                        │
              人工 approve / deny
                        │
        run(plan, approvals={step: ticket}, resume_from=i)
                        │
                        └──► 票据消费成功 → 执行 → 继续
                             票据无效 → 重新挂起（新票据）
```

终态：`completed` / `halted` / `pending_approval` / `budget_exceeded`。
预算在执行**之前**判断，避免"超支了才发现"。

## 5. 失败方向（全部指向拒绝）

| 故障 | 行为 |
|---|---|
| 策略文件缺失/非法 | 加载失败，进程不启动 |
| 策略服务不可达 | 执行器记 `gateway_unavailable`，任务 `halted` |
| 参数解析异常 | HTTP 400，不执行 |
| 审批票据缺失/过期/已用/指纹不符 | 退回 `require_approval`，不执行 |
| 审计写盘失败 | 裁决抛错，不返回 allow |
| 工具未注册 | `unknown_tool`，任务 `halted` |
| 工具内部异常 | 记 `error`，不重试、不静默吞掉 |

## 6. 并发与一致性

- `AuditLog` 用单锁串行化写入 + `fsync`，保证链不因并发而分叉（`test_audit.py` 8 线程 × 20 条验证）。
- `ApprovalStore` 单进程内存态；`consume` 的"检查 + 置为 consumed"在同一临界区内完成
  （CPython 下为原子字典操作，多线程下不会双花）。
- 票据不跨进程共享：**多副本部署时审批状态不共享**，需要共享存储才能横向扩展，
  这属于 M2 之后的事，当前明确不支持。

## 7. 扩展点

| 想扩展 | 正确做法 | 不要做什么 |
|---|---|---|
| 接新工具 | 在 `ToolRegistry` 注册 `ToolSpec`，声明风险与成本 | 绕过 registry 直接调用 |
| 新风险维度 | 在 `RiskClassifier` 加信号 + 提升规则，并补测试 | 在 engine 里写 if-else |
| 新裁决策略 | 写 JSON 规则 | 改 engine 求值顺序 |
| 接新宿主语言 | 按 `docs/POLICY-SPEC.md` 调 `/v1/decide` | 复制一份策略求值逻辑 |
| 接不同 LLM 的 tool-call 格式 | 用 `gateway/toolcall.py` 双向映射（OpenAI / Anthropic），畸形输入捕获 `ToolCallFormatError`（带结构化 code） | 引入各家 SDK 或网络依赖 |
