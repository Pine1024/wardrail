# wardrail

**给 AI agent 加一道"闸"：每次工具调用先裁决、再执行、留痕迹。**

wardrail 不是 agent 框架，也不替你做隔离。它只解决一件事——
当 agent 要动手时，**谁来判断这一步该不该做，以及事后能不能说清楚为什么**。

```
agent 想调用工具
      │
      ▼
┌──────────────┐   ActionRequest    ┌───────────────┐
│ orchestrator │ ─────────────────► │   gateway     │
│  （执行器）   │ ◄───────────────── │ （策略裁决）   │
└──────┬───────┘     Decision       └───────┬───────┘
       │ allow 才执行                        │
       ▼                                    ▼
   工具（收敛的副作用）              哈希链审计 / 审批票据
```

## 30 秒上手

```bash
cd wardrail

# 1) 单测门禁
python3 -m pytest gateway/tests orchestrator/tests sandbox/tests -q     # 337 passed

# 2) 端到端仿真（真起 HTTP 服务、真审批、真落盘）
python3 sim/verify_e2e.py                                  # E2E PASS (15/15)

# 3) 治理语义仿真（复核升级、票据绑定、篡改检测……）
python3 sim/verify_v2.py                                   # V2 PASS (14/14)

# 4) 策略用例集（改策略后跑一遍，行为变了当场报错）
python3 -m gateway policytest examples/policy-tests/default-suite.json
```

跑一个真实任务：

```bash
mkdir -p /tmp/ws && echo "hello" > /tmp/ws/notes.txt

python3 -m gateway --policy gateway/policies/default.json \
    --workspace /tmp/ws --allow-host api.example.com --port 8787 &

python3 -m orchestrator run examples/tasks/benign.json --workspace /tmp/ws \
    --gateway http://127.0.0.1:8787
```

## 一次调用的完整链路

1. 执行器把"工具 + 参数 + 谁 + 哪个任务 + 第几步"打包成 `ActionRequest`；
2. 引擎按 actor 解析生效策略版本（多版本灰度时确定性落版本）；
3. 引擎做**风险分级**（声明等级 + 参数启发式，只升不降）；
4. 该 actor 配了日配额且已耗尽 → 直接拒绝（`quota_exceeded`），不产生审批票据；
5. 超过 `risk_ceiling` → 直接拒绝，审批也救不回来；
6. 按 `(priority 降序, id 升序)` 匹配规则，**无命中即拒绝**；
7. 规则写 allow 但风险达到 `review_floor` → 升级为人工审批（除非策略显式 `bypass_review`）；
8. 需要审批 → 开一张**绑定动作指纹、一次性、会过期**的票据；
9. 裁决、配额消耗与结果写入**哈希链审计**，任何一条被改动都能被发现。

## 能力矩阵

只列**已经通过单测与仿真验证**的能力。未验证的一律不写。

| 能力 | 状态 | 证据 |
|---|---|---|
| 策略即 JSON，加载即全量校验 | 已实现 | `gateway/tests/test_policy.py` |
| 五级风险分级 + 可解释信号 | 已实现 | `gateway/tests/test_risk.py` |
| 失败默认拒绝（fail-closed） | 已实现 | `test_engine.py::test_unmatched_action_falls_back_to_deny` |
| 风险上限熔断（不可审批） | 已实现 | `test_engine.py::test_risk_ceiling_cannot_be_approved` |
| 复核升级 `review_floor` | 已实现 | `sim/verify_v2.py` 第 1 项 |
| 审批票据：指纹绑定 / 一次性 / 过期 / 会签 | 已实现 | `test_approvals.py`、`verify_v2.py` 第 4–7 项 |
| 哈希链审计 + 篡改检测 | 已实现 | `test_audit.py`、`verify_v2.py` 第 10 项 |
| 执行器：拒绝即停、三维预算熔断、失联即停 | 已实现 | `test_executor.py`（步数/金额/墙钟时间） |
| 按 actor 日配额（步数/金额），超限拒绝不产票据 | 已实现 | `gateway/tests/test_quota.py`、`verify_e2e.py` 第 9–10 项 |
| HTTP 接入：Bearer 鉴权、1MB 请求体上限 | 已实现 | `test_server.py`、`verify_v2.py` 第 12 项 |
| 策略包版本化与灰度（多版本共存 / 确定性灰度 / 一键回滚） | 已实现 | `gateway/tests/test_registry.py` |
| 审计导出 / 离线校验 CLI / head 外部锚定 | 已实现 | `gateway/tests/test_audit_cli.py`（13 例） |
| 审计查询 CLI：按 actor / UTC 日 / effect / 规则过滤（坏链拒绝查询） | 已实现 | `gateway/tests/test_audit_query.py`（18 例） |
| 审计日报 CLI：按 UTC 日 / actor 聚合（事件/决策/actor/Top 规则，坏链拒绝出报告） | 已实现 | `gateway/tests/test_audit_report.py`（18 例） |
| 审计取证解释 CLI：单条裁决的结构化解释 + 链内关联事件（坏链拒绝解释） | 已实现 | `gateway/tests/test_audit_explain.py`（16 例） |
| 审计时间窗切片 CLI：`audit slice` 按时间窗切出可独立校验的子链（重链/重编号，坏链拒绝切片） | 已实现 | `gateway/tests/test_audit_slice.py`（10 例） |
| 审批人身份：白名单 + 动作签名 + 自审禁止 | 已实现 | `gateway/tests/test_approvers.py`（21 例） |
| 工具调用格式适配：OpenAI / Anthropic tool-call ↔ ActionRequest 双向映射 | 已实现 | `gateway/tests/test_toolcall.py`（31 例） |
| 策略测试框架：`{given, expect}` JSON 用例集，一条命令可作 CI 门禁 | 已实现 | `gateway/tests/test_policytest.py`（17 例） |
| 策略变更对照：`policy diff` 逐字段差异、审批人名单不泄密钥、退出码可作 CI 门禁 | 已实现 | `gateway/tests/test_policy_diff.py`（15 例） |
| 进程级执行护栏：固定 argv / rlimit 逐项降级 / 环境白名单 / 强制超时（**不是隔离**） | 已实现 | `sandbox/tests/test_runner.py`（18 例） |
| OS 级隔离（容器/命名空间/VM） | **不做**（见 ROADMAP 禁止事项） | — |

## 明确不承诺

- **不提供 OS 级隔离**：`fs.*` 的路径限制是策略层校验，进程被攻陷后不成立。
- **审计不是防篡改存储**：哈希链能发现就地修改，不能抵抗有写权限者重算全链。
  `wardrail audit verify` 缺锚定或 head 不匹配时会明确报"无法证明未被重算"；
  锚定文件（`audit export --anchor-out` / `audit anchor` 生成）必须由运维存放到
  独立存储，锚定在哪、是否可信，决定了这套机制的强度。wardrail 只生成纸条，不代管存放。
- **审批人身份是部署方的职责，wardrail 只验证签名**：策略配置了 `approvers`
  白名单后，approve/deny 必须来自登记人且携带正确 HMAC 签名（未登记 403、
  签名错 401），发起人自审始终被禁止。**未配置 `approvers` 时不做身份校验**
  （零配置可用，行为同 0.4.0）；密钥管理与口令轮换由部署方负责，不是身份系统。
- **配额是单实例内存记账**：进程重启当日计数清零（审计链上的消耗事件仍可复核）；
  不做分布式配额，不做计费。
- **`payment.charge` 是模拟记账**，不产生真实资金动作；`shell.echo` 用固定 argv + `shell=False` 执行。
- **执行护栏不是隔离**：`sandbox/` 只做资源上限（rlimit）、环境收敛与强制超时，
  有权限的进程可自行放宽 rlimit，网络在进程级无强制力；隔离性由部署方（容器档）负责。

## 目录

```
gateway/        策略裁决内核（可独立部署为服务）
  policy.py       规则集、校验、确定性求值
  registry.py     多版本策略目录 + routing.json 灰度路由（M3）
  risk.py         风险分级与命中信号
  decide.py       ActionRequest / Decision 数据契约
  toolcall.py     OpenAI / Anthropic tool-call ↔ ActionRequest 双向映射（M6）
  policytest.py   策略测试框架：JSON 用例集一条命令跑完（M7）
  policy_diff.py  策略变更对照 CLI（M12）：两份策略逐字段差异
  engine.py       分级 → 配额 → 熔断 → 匹配 → 升级 → 票据 → 审计
  approvals.py    一次性审批票据
  approvers.py    审批人白名单与动作签名（M5）
  quota.py        按 actor 的日配额（步数/金额，UTC 日界）
  audit.py        哈希链日志
  audit_cli.py    审计导出 / 锚定 / 离线校验 CLI（M4）
  audit_query.py  审计按条件查询 CLI（M9）：actor / UTC 日 / effect / 规则过滤
  audit_report.py 审计日报 CLI（M10）：按 UTC 日 / actor 聚合摘要
  audit_explain.py 审计取证解释 CLI（M11）：单条裁决解释 + 关联审批/配额/结果
  audit_slice.py  审计时间窗切片 CLI（M14）：按时间窗切出可独立校验的子链
  server.py       HTTP 接入（stdlib，无第三方依赖）
  policies/       default.json / strict.json
orchestrator/   执行器与工具层
  executor.py     计划执行、预算、fail-closed
  tools.py        全部副作用收敛处
  gateway_client.py  进程内 / HTTP 两种客户端
sim/            仿真验证（gate / 回归）
sandbox/        进程级执行护栏（资源限制与流程控制，非 OS 级隔离）
  runner.py       固定 argv / rlimit 逐项降级 / 环境白名单 / 强制超时（M8）
docs/           架构、策略语法、威胁模型
```

零第三方依赖，Python ≥ 3.10。

## 文档

- [架构与数据契约](docs/ARCHITECTURE.md)
- [策略语法](docs/POLICY-SPEC.md)
- [威胁模型与边界](docs/THREAT-MODEL.md)
- [路线图与战略校准](ROADMAP.md)
- [变更记录](CHANGELOG.md)
