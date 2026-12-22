# wardrail 路线图

> 本文件是**唯一的排期依据**。每一项都写清"做什么 / 验收标准 / 边界"，
> 未写进本文件的功能不实现，哪怕它看起来很有用。

---

## 第〇节 战略校准

### 0.1 定位

wardrail 是 **AI agent 的治理层**，不是 agent 框架、不是执行沙箱、不是可观测平台。

它只提供四类轻量能力：

| 能力 | 一句话 |
|---|---|
| **裁决** | 每次工具调用前给出 allow / deny / require_approval，且必须能解释是哪条规则 |
| **分级** | 把动作折算成 L0–L4 风险，作为裁决的输入，只升不降 |
| **闸门** | 高风险动作走一次性、绑定动作指纹、会过期的人工审批 |
| **留痕** | 裁决与结果进哈希链，事后可逐条复核 |

产品形态约束：**单机可跑、零第三方依赖、10 分钟内可接入**。
一个团队拿过去，写一份 JSON 策略、起一个进程、改三行代码接入，就算用上了。

### 0.2 禁止事项（硬约束，任何里程碑都不得突破）

1. **不做 OS 级硬沙箱。**
   不引入容器、namespace、seccomp、VM、gVisor 之类隔离机制，不做内核态拦截。
   隔离性由部署方（容器平台、云厂商、终端 EDR）负责；wardrail 只做**策略与流程控制**。
   违反信号：出现 `unshare`/`bwrap`/`docker`/`firejail` 依赖，或文档声称"沙箱隔离"。

2. **不做需要驻场人力的功能。**
   不做 7×24 人工审核台、不做代客户运营的规则托管服务、不做咨询式交付、
   不做"必须配一个安全工程师长期守着"的策略体系。
   违反信号：功能验收标准里出现"由我方运营/值守/驻场"。

3. **文档不做超出实现的宣传。**
   不写"零信任""银行级""军工级""绝对安全""100% 拦截"。
   能力矩阵只允许列出**已有单测或 sim 验证**的项；未实现的一律标"未实现"或"不做"。
   违反信号：README 出现无法指向具体测试用例的能力描述。

### 0.3 新需求入列的四道筛子

按顺序过，任一不过就不做：

1. 是否只涉及**策略、流程、留痕**？（涉及隔离/内核/驱动 → 出局）
2. 是否能**零第三方依赖**用 stdlib 实现？（需要引入重依赖 → 降级或出局）
3. 是否**不需要人长期值守**？（需要驻场/值守 → 出局）
4. 验收标准能否写成**可自动执行的断言**？（写不成 → 先补验收标准）

---

## 每次执行的工作规范

单次执行**最多推进 1–2 项**，按下面六步走完，不允许"只写代码不跑门禁"。

0. **同步基线（前置，必须做）**：每轮开始前先把工作区对齐到远端，禁止在陈旧或空的
   本地目录上开工。沙箱是易失的，`/workspace/wardrail` 可能不存在，因此先执行：

   ```bash
   # 每轮开始前：确保拿到最新代码（无凭据时用公开只读 URL）
   if [ -d /workspace/wardrail/.git ]; then
     cd /workspace/wardrail && git stash -u -q 2>/dev/null || true
     git pull --rebase origin main
   else
     git clone https://github.com/Pine1024/wardrail.git /workspace/wardrail
   fi
   ```

   拉取失败（无网络、仓库不可达、本地有无法自动合并的冲突）时**不得继续施工**，
   在汇报里写明原因并退出本轮，不得在空目录上凭空新建项目。

1. **选题**：从「里程碑」里取第一个未勾选项。若该项连续 2 次尝试失败，
   在文末 `[!]` 区记录原因与已尝试的方案，然后跳到下一项。
2. **写代码**：只实现该项验收标准要求的内容，不顺手扩功能、不提前做下一项。
3. **写单测**：新增行为必须有对应测试；测试要断言**语义**（拒绝/放行/票据失效），
   不是只断言"函数返回了"。
4. **同步文档**：README 能力矩阵、`docs/` 相关章节、本文件的勾选状态一并更新；
   文档描述不得超出实现。
5. **跑门禁**（缺一不可，全绿才能算完成）：

   ```bash
   python3 -m pytest gateway/tests orchestrator/tests sandbox/tests -q   # 必须 0 failed
   python3 sim/verify_e2e.py                               # 必须 E2E PASS
   python3 sim/verify_v2.py                                # 必须 V2 PASS
   ```

6. **收尾**：更新本文件勾选 → 追加 `CHANGELOG.md` 条目 → 在 `/workspace`
   重新打包 `wardrail-repo-skeleton.zip` 并同步到 `/workspace/deliverables/`。

**推送节奏（与调度挂钩）**：

- **每日任务**：只做本地提交，**不推送**到 GitHub（`git commit` 即可，禁止 `git push`）。
- **每周任务**：在本轮收尾后统一推送一次到 `origin main`（`git push origin main`）。

如果某项涉及发布到 GitHub：先查 `git remote -v` 与 `gh auth status`，
两者任一不可用就**跳过发布**，并在汇报里明确写出"已跳过及原因"，不得静默跳过。
发布失败按约束**只尝试 1 次**，不得重试循环。

---

## 里程碑

### M1 —— 治理内核最小闭环 ✅

- [x] **策略裁决 + 风险分级 + 审批闸门 + 哈希链审计 + 执行器 fail-closed**

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 策略纯 JSON，加载期全量校验，错误一次报全 | `gateway/tests/test_policy.py`（19 例） |
| 五级风险分级，信号可解释，只升不降 | `gateway/tests/test_risk.py`（14 例） |
| 无规则命中默认拒绝 | `test_engine.py::test_unmatched_action_falls_back_to_deny` |
| 风险上限不可审批放行 | `test_engine.py::test_risk_ceiling_cannot_be_approved` |
| 复核线自动升级审批 | `test_engine.py::test_allow_rule_still_escalates_at_review_floor` |
| 票据绑定指纹 / 一次性 / 过期 / 双人会签 | `test_approvals.py`（15 例） |
| 哈希链篡改可检测、并发安全、可续写 | `test_audit.py`（9 例） |
| HTTP 接入鉴权、请求体上限、状态码语义 | `test_server.py`（13 例） |
| 执行器拒绝即停 / 预算熔断 / 失联即停 | `test_executor.py`（15 例） |
| CLI 退出码语义（0 完成 / 3 拒绝 / 4 待审 / 5 预算） | `test_cli.py`（5 例） |
| 端到端链路（真 HTTP、真审批、真落盘） | `sim/verify_e2e.py` 13/13 |
| v2 治理语义 | `sim/verify_v2.py` 14/14 |

交付形态：`gateway`（可独立部署服务）+ `orchestrator`（执行器）+ `sim`（双仿真）。

---

### M2 —— 预算与配额 ✅

- [x] **三维预算：步数 / 金额 / 墙钟时间；按 actor 的日配额；超限熔断事件可审计**

为什么现在做：M1 已有步数与金额预算（`orchestrator.executor.Budget`），但缺时间维度，
也无法限制"某个 agent 一天能烧多少"。这是最常见的治理诉求，且完全在策略/流程层内。

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| `Budget.max_seconds` 超时按 `budget_exceeded` 结束，message 说明是哪一维 | `orchestrator/tests/test_executor.py::test_time_budget_expires_mid_run` |
| `quotas` 配置进策略 JSON，超限 `decide` 直接 `deny`（reason 含 `quota_exceeded`），不产生审批票据 | `gateway/tests/test_quota.py::test_step_quota_exhausted_denies_without_ticket` |
| 配额消耗与裁决同一条审计链，可按 actor + UTC 日聚合 | `test_quota.py::test_aggregate_usage_by_actor_and_day`、`verify_e2e.py` 第 10 项 |
| 时间超限 / 日配额耗尽 / 跨日重置 / 并发不超发 | `test_executor.py` + `test_quota.py` 四个专项用例 |
| e2e 新增配额场景且保持 PASS | `sim/verify_e2e.py` 第 9–10 项（15/15） |

边界：不做分布式配额（单实例内存记账，UTC 日界，重启清零但审计可复核），不做计费。

---

### M3 —— 策略包版本化与灰度 ✅

- [x] **多版本策略共存、按 actor 灰度、一键回滚、决策可追到 version+hash**

为什么现在做：策略改版是高频动作，改坏了要能立刻回去；且"新版先放给部分 agent 试"
是纯策略/流程层诉求，零依赖可实现。

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 策略目录支持 `name@version.json` 共存，文件名与内容一致性加载期校验 | `gateway/tests/test_registry.py::test_filename_content_mismatch_rejected` |
| `decide` 返回带 `policy_version`（单版本引擎同样带） | `test_registry.py::test_engine_with_registry_decides_by_resolved_version`、`::test_engine_with_single_policy_still_reports_version` |
| 同 actor 稳定落同一版本（通配与 percent 分桶均确定性） | `test_registry.py::test_actor_pattern_canary_pins_actor_to_version`、`::test_percent_canary_is_deterministic`、`::test_percent_canary_bucket_is_stable_across_instances` |
| 回滚仅改一份配置（`routing.json`），版本文件不动、引擎不重启即生效 | `test_registry.py::test_rollback_rewrites_only_routing_file`、`::test_engine_follows_rollback_without_restart` |
| 旧版本裁决仍可用原 hash 复核（`policy_for_version` + 确定性回放） | `test_registry.py::test_old_version_hash_still_verifiable_after_rollback` |
| 配置错误一次性报全（缺 routing.json / 指向不存在版本 / 字段非法） | `test_registry.py::test_validation_errors_reported_all_at_once` 等 5 例 |

边界：不做策略分发的托管服务（改配置就是编辑 routing.json）；配额记账取默认
版本配置，与灰度版本无关；不做多策略名混合目录。

---

### M4 —— 审计导出与离线校验 ✅

- [x] **`wardrail audit export/verify` CLI；head 哈希外部锚定（写入独立文件）**

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 导出 JSONL 可在**无 gateway、无策略**的机器上校验（verify 只用 stdlib 重算哈希链，手工构造的链同样可验） | `gateway/tests/test_audit_cli.py::test_verify_recomputes_handwritten_chain_without_auditlog` |
| 锚定文件缺失或 head 不匹配时明确报"无法证明未被重算"（退出码 4） | `test_audit_cli.py::test_verify_without_anchor_reports_cannot_prove`、`::test_stale_anchor_head_mismatch_reports_cannot_prove`、`::test_tampered_anchor_head_reports_cannot_prove` |
| 链损坏拒绝导出（不把坏链固化成假证据）；就地篡改检出报"哈希不匹配"（退出码 3） | `::test_export_refuses_broken_chain`、`::test_tampered_export_detected_as_broken_chain` |
| 空链 / 输入损坏等边界有明确退出码语义（0 通过 / 2 输入错 / 3 链损坏 / 4 无法证明） | `::test_empty_chain_verifies_with_genesis_anchor`、`::test_corrupt_jsonl_is_input_error` |
| `python3 -m gateway audit export|anchor|verify` 统一入口 | `::test_gateway_entry_dispatches_audit_subcommand` |

边界：锚定只做**独立文件**（不做 Webhook——会引入网络依赖与重试逻辑，运维把
anchor 文件同步到远端 WORM 存储即可）；verify 归档不做自动轮转。

---

### M5 —— 审批人身份与角色 ✅

- [x] **审批人白名单 + 审批动作签名；拒绝匿名/自审（发起人不得批准自己的动作）**

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 未登记审批人的 `approve` 返回 403 | `gateway/tests/test_approvers.py::test_http_unregistered_approver_is_403` |
| `approver == request.actor` 时拒绝（自审禁止始终生效，与白名单配置无关） | `::test_actor_cannot_approve_own_action`、`::test_actor_cannot_approve_own_action_without_whitelist`、`::test_http_self_approval_is_403` |
| 签名错误返回 401；缺签同样 401 | `::test_http_wrong_signature_is_401`、`::test_missing_signature_is_rejected` |
| 审计记录审批人身份与签名摘要（不落原始签名） | `::test_engine_audit_records_identity_and_signature_digest` |
| 签名绑定三元组：票据 + 动作 + 备注，任一不同即失效；approve 签名当不了 deny 用 | `::test_signature_is_bound_to_ticket`、`::test_signature_is_bound_to_action_and_note` |
| 策略 `approvers` 配置加载期校验、错误一次报全；未配置时保持旧行为 | `::test_policy_approvers_validation_errors`、`::test_engine_without_approvers_config_keeps_legacy_behavior` |

边界：密钥明文放策略 JSON，保管与轮换由部署方负责；不做口令轮换、不做多因子、
不做集中式身份系统；多版本策略时白名单取默认版本（与配额同理，不能靠灰度绕开）。

---

### M6 —— 工具调用格式适配（只做映射，不引 SDK）✅

- [x] **OpenAI / Anthropic tool-call JSON ↔ `ActionRequest` 双向映射**

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 两家官方样例可无损转成 `ActionRequest` 并回写（tool/args/元数据 id 逐字段还原） | `gateway/tests/test_toolcall.py::test_openai_round_trip_is_lossless`、`::test_anthropic_round_trip_is_lossless` |
| 不新增第三方依赖（纯 stdlib，`arguments` JSON 字符串 / `input` 对象两种形态都处理） | `test_toolcall.py::test_openai_arguments_json_string_becomes_object`、`::test_anthropic_empty_input_object_is_allowed` |
| 畸形输入返回结构化错误（`ToolCallFormatError` 带 code/message/detail，不抛任意栈） | `test_toolcall.py` 19 例畸形输入参数化用例 + `::test_parse_errors_never_leak_other_exceptions` |
| 同一动作两种格式解析出相同语义（tool/args/指纹一致） | `::test_openai_and_anthropic_map_to_same_action_semantics` |

边界：只做映射，不做流式解析、不做各家 SDK 兼容矩阵；回写时的派生 ID
（无元数据时 `call_`/`toolu_` + 指纹前缀）是确定性的，不代表任何真实会话。

---

### M7 —— 策略测试框架 ✅

- [x] **策略单测 DSL：`{given: [请求...], expect: [裁判...]}`，可作 CI 门禁**

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 一条命令跑完策略用例集 | `python3 -m gateway policytest suite.json`（`gateway/policytest.py`） |
| 失败时打印"第几条请求、期望 vs 实际、命中规则" | `gateway/tests/test_policytest.py::test_policy_change_breaks_suite_and_report_shows_expected_vs_actual` |
| 策略文件变更后用例集不通过则非零退出（退出码 0/1/2 语义） | `::test_policy_change_breaks_suite_and_report_shows_expected_vs_actual`、`::test_cli_exit_codes` |
| 用例集加载期全量校验，错误一次报全（未知字段 / 条数不齐 / 请求非法） | `::test_structural_errors_reported_all_at_once` 等 5 例 |
| 每用例全新引擎：配额/票据不跨用例串扰，结果与顺序无关 | `::test_each_case_gets_fresh_engine` |
| 支持 M3 策略目录作被测对象；`workspace`/`allow_hosts` 透传分级器 | `::test_registry_directory_policy_supported`、`::test_workspace_option_reaches_classifier` |
| 仓库自带示例用例集随门禁回归 | `::test_default_policy_example_suite_passes`、`examples/policy-tests/default-suite.json` |

边界：不做断言 DSL 以外的匹配表达式（只断言 effect / rule_id / risk / requires_approval
四字段）；不做用例集间的参数化继承；不做覆盖率统计。

### M8 —— 进程级执行护栏（容器档资源与流程约束）✅

- [x] **固定 argv + rlimit 逐项降级 + 环境变量白名单 + 强制超时；明确非 OS 硬沙箱**

为什么现在做：工具层的 shell 类副作用此前是裸 `subprocess`——没有资源上限、
没有环境收敛、超时语义散落各处；执行器预算熔断管的是"整个任务"，管不到
"单条命令"。护栏只做**流程与资源限制**，四道筛子全过：不碰内核隔离
（无 unshare/bwrap/docker/firejail）、零第三方依赖、不需值守、验收全部可断言。

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 固定 argv + `shell=False`；字符串拼接 / 非字符串项在进入子进程前结构化拒绝 | `sandbox/tests/test_runner.py::test_string_command_is_rejected`、`::test_non_string_item_is_rejected` |
| 超时强杀标记 `timed_out`，不抛子进程异常；timeout 有硬上限，不可被事实上关闭 | `::test_timeout_kills_process_and_marks_timed_out`、`::test_timeout_above_cap_is_rejected` |
| rlimit 逐项降级：目标超宿主 hard limit 取 hard（只收紧不放宽），单项失败不拖垮执行 | `::test_oversized_limit_degrades_to_hard_and_still_runs` |
| 子进程内可观测 FSIZE 收紧、CORE 归零（限制真的生效，不是摆设） | `::test_child_observes_fsize_and_core_limits` |
| 环境变量白名单：未列入变量对子进程不可见，白名单可配置 | `::test_env_whitelist_hides_non_whitelisted_variable`、`::test_env_whitelist_is_configurable` |
| 命令不存在 / 不可执行返回 127 / 126 结构化结果，不抛异常 | `::test_command_not_found_returns_127_structured` |
| `shell.echo` 走护栏，原有语义（固定 argv、超长拒绝）不变 | `::test_orchestrator_shell_echo_routes_through_guard`、`::test_orchestrator_shell_echo_survives_huge_text_limit` |

边界：这是**资源与流程限制，不是隔离**——有权限的进程可自行放宽 rlimit，
网络在进程级无强制力；隔离性仍由部署方（容器档平台）负责（禁止事项 1）。
不做容器模式（旧 docker 档已随架构迁移移除）；降级记录由父进程按 `getrlimit`
预先计算，是确定性快照、随结果留痕。

---

### M9 —— 审计查询 CLI ✅

- [x] **`wardrail audit query`：按 actor / UTC 日 / effect / 规则 / 事件类型过滤审计链**

为什么现在做：M4 只能全量导出，事后复核"某 agent 某天被拒了哪些动作、命中哪条
规则"要手工翻 JSONL。查询是纯留痕层能力，零依赖可实现，且与 export 同一原则：
**链不完好就拒绝查询**（不把坏链当证据）。

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 一条命令按条件过滤，输出与源链逐字段一致的完整记录（JSONL，stdout 或 `--out`） | `gateway/tests/test_audit_query.py::test_actor_filter_returns_only_that_actor`、`::test_out_file_writes_full_records_verbatim` |
| 过滤维度：`--actor` / `--day`（UTC 日期前缀）/ `--effect` / `--rule-id` / `--event`，可组合 | `::test_combined_filters_narrow_down`、`::test_day_filter_matches_record_utc_date`、`::test_event_filter_excludes_other_event_types` |
| 链被就地篡改或序号断裂 → 退出码 3，**不返回任何记录** | `::test_tampered_record_rejects_query`、`::test_broken_sequence_rejects_query` |
| 文件缺失 / JSONL 损坏 → 退出码 2（输入问题，区别于链被改） | `::test_corrupt_jsonl_is_input_error`、`::test_missing_file_is_input_error` |
| 过滤参数加载期校验，非法项一次报全（day 格式 / effect 枚举 / limit 非负） | `::test_invalid_filters_reported_all_at_once` |
| 0 命中与空链都是有效答案（退出码 0，输出为空） | `::test_no_match_is_exit_zero_with_empty_result`、`::test_empty_chain_is_valid_and_matches_nothing` |
| `--limit` 截取链序前 N 条；export 导出件（无 gateway、无策略）同样可查 | `::test_limit_caps_result_and_keeps_chain_order`、`::test_query_works_on_exported_file` |
| 统一入口 `python3 -m gateway audit query` 可达 | `::test_gateway_entry_dispatches_audit_query` |

边界：查询结果是**源链的过滤视图**（保留原 seq/hash，可回源链核对），本身不是
一条连续链、不作为独立校验对象；只做本地确定性过滤——不做检索服务、不做正则/
模糊匹配、不解析 payload 嵌套字段（actor/effect/rule_id 取 decision 类事件
payload 顶层键）。

---

### M10 —— 审计日报 CLI ✅

- [x] **`wardrail audit report`：按 UTC 日 / actor 聚合审计链，输出事件分布、决策分布、Top 规则**

为什么现在做：M9 只能过滤明细，事后复盘"这个 agent 这天被拒了多少次、命中哪条
规则最多、配额超限几次"仍要人肉数行数。日报是纯留痕层聚合，零依赖可实现，
与 query 同一原则：**链不完好就拒绝出报告**。

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 一条命令输出聚合报告（JSON）：事件分布 / 决策 effect 分布 / 按 actor 聚合（含 quota_exceeded）/ Top 命中规则 / tool_result 成败 | `gateway/tests/test_audit_report.py::test_report_aggregates_decisions_events_and_actors`、`::test_top_rules_sorted_by_count_then_rule_id`、`::test_tool_result_counts_strict_ok` |
| `--day`（UTC 日期前缀）与 `--actor` 过滤可组合；`--actor` 排除 payload 无 actor 的记录 | `::test_day_filter_scopes_to_that_utc_day`、`::test_actor_filter_scopes_and_excludes_actorless_records`、`::test_combined_filters_narrow_down` |
| 链被就地篡改或序号断裂 → 退出码 3，**不输出任何报告** | `::test_tampered_record_rejects_report`、`::test_broken_sequence_rejects_report` |
| 文件缺失 / JSONL 损坏 → 退出码 2（输入问题，区别于链被改） | `::test_missing_file_is_input_error`、`::test_corrupt_jsonl_is_input_error` |
| 参数加载期校验，非法项一次报全（day 格式 / top 非负 / actor 非空白） | `::test_invalid_filters_reported_all_at_once` |
| 空链 / 0 命中都是有效答案（退出码 0，head=GENESIS、计数全零） | `::test_empty_chain_is_valid`、`::test_day_miss_is_exit_zero_with_zero_counts` |
| 报告确定性（同链同参数两次输出逐字节一致）；`--out` 写文件、stdout 不重复输出 | `::test_report_is_deterministic`、`::test_out_file_writes_json_report` |
| export 导出件（无 gateway、无策略）同样可出日报；统一入口 `python3 -m gateway audit report` 可达 | `::test_report_works_on_exported_file`、`::test_gateway_entry_dispatches_audit_report` |

边界：只做本地确定性聚合——不做实时监控、不做推送/告警（那是需要值守的方向，
违反禁止事项 2）、不做图表；聚合键只取 payload 顶层字段，不解析嵌套结构；
`tool_result` 成败按 payload.ok 严格为 True 计成功，其余计失败。

---

### M11 —— 审计取证解释 CLI ✅

- [x] **`wardrail audit explain`：单条裁决的结构化解释 + 链内关联事件（审批闭环 / 配额 / 执行结果）**

为什么现在做：M9 query 回答"哪些记录符合过滤条件"，M10 report 回答"某天整体
怎么样"，但事后取证"**这一条裁决到底发生了什么**——命中哪条规则、谁批的、
票据何时消费、执行成没成"仍要把 JSONL 全文读给人看。解释是纯留痕层聚合，
零依赖可实现，与 query/report 同一原则：**链不完好就拒绝解释**。
（本项实施前先修复了门禁中一处时间相关测试缺陷：`test_audit_report.py` 的
"day 未命中"用例用墙钟推日期，撞上夹具固定日期后必然失败；改为从夹具基准日
推导，不再依赖真实时间。）

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 一条命令输出单条裁决的结构化解释（explanation：effect / risk / rule_id / signals / obligations / policy_hash / fingerprint / actor / tool / task_id / step） | `gateway/tests/test_audit_explain.py::test_explain_returns_decision_with_rule_and_signals` |
| 关联规则确定性：审批请求/消费按指纹、签署/批准/拒绝按票据号串联、配额按 actor+tool+task、tool_result 按 task+tool；无关事件不串入 | `::test_related_approval_events_correlated_by_fingerprint_and_ticket`、`::test_quota_and_tool_result_correlated_by_task_actor_tool` |
| `--decision-id` / `--seq` 二选一；选择器缺失/冲突、取值非法一次报全（退出码 2） | `::test_selector_required_exactly_once_all_at_once`、`::test_invalid_selector_values_reported_all_at_once` |
| 指定对象不存在 / seq 指向非决策事件 → 退出码 2 并明确报错 | `::test_decision_id_not_found_is_input_error`、`::test_seq_pointing_to_non_decision_is_input_error` |
| 链被就地篡改或序号断裂 → 退出码 3，**不输出任何解释** | `::test_tampered_chain_rejects_explain`、`::test_broken_sequence_rejects_explain` |
| 文件缺失 / JSONL 损坏 / 空链（无决策可解释）→ 退出码 2 | `::test_corrupt_jsonl_is_input_error`、`::test_missing_file_is_input_error`、`::test_empty_chain_is_input_error` |
| 输出确定性（同链同参数逐字节一致）；`--out` 写文件、stdout 不重复输出 | `::test_explain_is_deterministic_and_out_file` |
| export 导出件（无 gateway、无策略）同样可解释；统一入口 `python3 -m gateway audit explain` 可达 | `::test_explain_works_on_exported_file`、`::test_gateway_entry_dispatches_audit_explain` |

边界：只读本地 JSONL 做确定性关联——不做检索服务、不做跨链关联、不解析
payload 嵌套字段；关联是"同一链内按显式键匹配"，不推断审批与消费之间的
因果关系（由人按链序自行判断）；decision 事件不回放、不重算裁决
（payload 未记录完整请求参数，重放需扩展审计格式，暂不做）。

---

### M12 —— 策略变更对照 CLI ✅

- [x] **`wardrail policy diff`：两份策略逐字段对照，输出确定性 JSON 差异，可作改版评审/CI 门禁**

为什么现在做：M3 让策略可以多版本共存与一键回滚，但"新版到底改了什么"仍要
人肉对两份 JSON。改版评审是纯策略层诉求：规则增删改、复核线/风险上限变化、
配额调整、审批人名单增减，一条命令列清楚，退出码 0（一致）/ 1（有差异，与
`diff(1)` 同义）可直接进 CI。四道筛子全过：不碰隔离、零第三方依赖、不需值守、
验收全部可断言。

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| 两份语义一致（含规则在数组中顺序不同）的策略对照结果 identical、退出码 0 | `gateway/tests/test_policy_diff.py::test_identical_policies_yield_empty_diff`、`::test_rule_reordering_in_json_is_not_a_change` |
| 规则新增/删除按 id 排序输出；修改按字段列出 old→new | `::test_rule_add_and_remove_detected_with_ids`、`::test_rule_change_reports_field_level_old_new` |
| 全局配置（version / review_floor 等）与 quotas 逐 key 变化可对照 | `::test_meta_and_quota_changes_reported` |
| 审批人白名单变化只报名单（新增/移除的审批人名），**密钥明文不出现在报告里** | `::test_approvers_change_reports_names_not_secrets` |
| 报告携带两份策略 hash（与裁决留痕的 policy_hash 同源，可对上审计链） | `::test_diff_report_carries_both_policy_hashes` |
| 两份文件各自的输入错误（缺失 / JSON 非法 / 策略校验失败）一次报全 | `::test_both_files_missing_reports_both_errors_at_once`、`::test_invalid_json_and_invalid_policy_both_reported` |
| 退出码语义：0 一致 / 1 有差异 / 2 输入错（含子命令非法）；`--out` 写文件不重复输出 | `::test_cli_exit_codes_identical_vs_diff`、`::test_cli_missing_file_is_input_error`、`::test_cli_bad_subcommand_is_input_error`、`::test_cli_out_file_writes_report_without_stdout_duplication` |
| 同输入同参数输出逐字节一致 | `::test_cli_report_is_deterministic_bytes` |
| 统一入口 `python3 -m gateway policy diff` 可达 | `::test_gateway_entry_dispatches_policy_diff` |

边界：只做**两份本地策略文件**的确定性对照——多版本策略目录里的版本文件
（`name@version.json`）本身就是策略 JSON，直接当两个文件传参即可，不另做
`--registry` 选择器；不做语义级"影响面分析"（哪些请求会被改判——那是
policytest 用例集的职责：改版前后各跑一遍即知）；报告不解析、不展示规则
正则的匹配效果；策略 JSON 里的审批人密钥是明文（M5 边界不变），diff 只对
名单做增减对照、不回显密钥。

---

### M13 —— 文档与实现对齐（收敛轮）✅

- [x] **逐条核对 README 能力矩阵的用例数与"30 秒上手"命令，修正漂移；不新增任何能力**

为什么现在做：M1–M12 每项都在追加能力，README 里的数字靠手写维护，已经出现
漂移（门禁总数停留在 M9 时期的 312，实际 327；`test_approvers.py` 记 17 例，
实际 21 例）。这类漂移直接违反禁止事项 3（文档不做超出实现的宣传）的**镜像面**：
写少了同样让人无法把描述对回测试。收敛轮只做对齐，零新概念。

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| README「30 秒上手」的门禁数字与实际一致（327 passed） | 本节实施时实测 `pytest gateway/tests orchestrator/tests sandbox/tests -q` → 327 passed；`grep -n '327 passed' README.md` |
| 能力矩阵每行标注的用例数与 `pytest <file> -q` 实测一致 | 逐文件比对：`test_approvers.py` 由 17 例修正为 21 例；其余 8 个文件实测一致 |
| README 目录清单包含 M10/M11/M12 的模块（不得漏列已有文件） | `grep -n 'audit_report.py\|audit_explain.py\|policy_diff.py' README.md` 均命中 |
| 「30 秒上手」四条命令可原样执行成功（含 `policytest` 用例集 PASS、`orchestrator run benign.json` 得到 `status=completed`） | 实施时实测：`policytest` PASS（5 用例 / 6 断言）；起服务后 `orchestrator run examples/tasks/benign.json` 两步 `ok`、`status=completed` |
| 门禁全绿，行为零变化（本项不改任何运行时代码） | `327 passed` + E2E 15/15 + V2 14/14 |

边界：只改文档，不改运行时代码；不批量重排 README 章节、不重写措辞、不追求
"更好看的"能力表——只修与实测不符的数字与遗漏的模块条目。

---

### M14 —— 审计时间窗切片 CLI（`audit slice`）✅

- [x] **把审计链按 `--from` / `--to` 时间窗切出子链，重新从 genesis 链接成可独立校验的片段，并输出该片段 head 锚点**

为什么现在做：审计 JSONL 是只追加的，跑久了越来越大。要给审计员/季度归档
**只交一段时间窗内的记录**时，现状只能整份导出（`audit export` 无时间过滤），
把无关时段也一并交出去。`audit query` 能按天过滤，但输出的是**原链的散记录**
（`prev`/`hash` 指向原链），不能脱离原链独立校验——它证明不了"这一段本身是
连续的、没被抽条"。切片需要一段**自洽、可从 genesis 重算校验**的子链。纯 stdlib。

验收标准（全部已满足）：

| 验收点 | 证据 |
|---|---|
| `--from`/`--to` 时间窗（UTC ISO 时间，含边界）内的记录被抽出，**seq 重编号为 1..N 且 prev 从 GENESIS 起重新链接**，`hash` 用 `_digest` 逐条重算 | `gateway/tests/test_audit_slice.py::test_slice_relinks_from_genesis` |
| 切片输出可被 `audit verify --file slice.jsonl --anchor slice-anchor.json` **独立校验通过**（不依赖原链） | `::test_slice_verifies_standalone` |
| 时间窗为空（无记录命中）时输出空 JSONL 并给出明确提示，退出码 0（不是错误） | `::test_empty_window_yields_empty_slice` |
| 原链本身已损坏（就地篡改）时**拒绝切片**（退出码 3），不得对坏链切片 | `::test_refuses_to_slice_broken_chain` |
| `--from`/`--to` 格式非法（非 ISO / from>to）一次报全，退出码 2；缺 `--to` 视为"到最新" | `::test_bad_window_is_input_error`、`::test_open_ended_to_slice` |
| 切片锚定文件含 `kind=wardrail-audit-anchor`、`count` 与窗口内记录数一致、`head` 与切片尾条 hash 一致 | `::test_slice_anchor_matches_tail` |
| 同输入同参数输出逐字节一致 | `::test_slice_is_deterministic_bytes` |
| 统一入口 `python3 -m gateway audit slice` 可达 | `::test_gateway_entry_dispatches_audit_slice` |

边界：**只做时间窗切片**——按 `--from`/`--to` 过滤；不做按 actor/规则等其它维度的
切片（那是 `audit query` 的职责，且那些维度的"窗口"语义未定义）；切片输出里
**保留原记录的 `ts`/`event`/`payload`，只重写 `seq`/`prev`/`hash` 使其自洽**；
切片锚点仅声明"这个片段从 genesis 重算是完整的"，**不改变**原链锚定的语义（原链
抗重算仍靠运维把 anchor 同步到独立存储，M4 边界不变）；不做跨片段的整体连续性证明
（相邻两片能否拼回原链不在本项范围）。

---

### M15 —— 审批台账 CLI（`audit approvals`）⬜

- [ ] **从审计链聚合审批事件成一张台账：每张票据从 `approval_requested` 到裁决（granted/denied/consumed/failed）的完整闭环，可按 actor / 票据 / 状态查**

为什么现在做：审计链里有 `approval_requested`/`approval_granted`/`approval_signed`/
`approval_denied`/`approval_consumed`/`approval_failed` 多种事件，但它们散落在
JSONL 里，要看"某张票到底被谁批了、有没有消费、有没有过期"只能手动 grep。
`audit query` 按单维度过滤，`audit explain` 只看单条裁决——**没有一张按票据聚合
的审批台账**。这是复核"人工审批环节"最常用的视角。纯 stdlib。

验收标准：

| 验收点 | 证据 |
|---|---|
| 同一票据的事件聚合为一条台账记录：ticket / actor / tool / 发起时间 / 结果状态 | `gateway/tests/test_audit_approvals.py::test_groups_events_by_ticket` |
| 状态判定：requested+granted+consumed→`consumed`；requested+denied→`denied`；仅 requested→`pending`；出现 `approval_failed`→`failed` | `::test_status_transitions` |
| 可按 `--actor` / `--ticket` / `--status` 过滤（非法枚举/空值一次报全，退出码 2） | `::test_filters_and_validation` |
| 坏链拒绝出报告（退出码 3）——与 query/report/explain 同一原则 | `::test_refuses_broken_chain` |
| 输出为确定性 JSON（按 ticket 排序），同输入同参数逐字节一致 | `::test_deterministic_json` |
| 统一入口 `python3 -m gateway audit approvals` 可达 | `::test_gateway_entry_dispatches` |

边界：只从**审计链已有事件**聚合，不新增运行时事件、不接入审批服务实时状态；
状态判定基于事件类型的出现顺序与集合（不重算票据 TTL，过期与否以审计里
是否出现对应事件为准）；不做跨 actor 的审批效率统计（那是 `audit report` 的范畴）。

---

### M16 —— 策略生效矩阵 CLI（`policy matrix`）⬜

- [ ] **对「actor × 工具」的笛卡尔积跑一遍引擎裁决，输出每个组合的生效规则 / 效果 / 风险级——策略评审与改版前的快照**

为什么现在做：改策略前想知道"这次改动到底影响哪些 actor × 工具组合"，现状只能
靠 `policytest` 用例集或手写请求来试。`policy diff` 只报**文本差异**，不报
**行为影响面**。matrix 用引擎对全组合做一次确定性求值，给出一张**可 diff 的
行为快照**（配合 `policy diff` 用）。纯 stdlib。

验收标准：

| 验收点 | 证据 |
|---|---|
| 输入 actors 列表 + tools 列表，逐个组合走 `DecisionEngine.decide`（不执行副作用），输出 effect/rule_id/risk | `gateway/tests/test_policy_matrix.py::test_matrix_matches_engine_decisions` |
| 输出含每组 actor 解析到的策略版本与 `policy_hash`（多版本灰度时各不相同） | `::test_records_policy_version_per_actor` |
| 确定性：相同输入输出逐字节一致；矩阵按 (actor, tool) 排序 | `::test_deterministic_bytes` |
| `--out` 写文件不重复输出 stdout；输入错误（未知 actor/工具字段非法）退出码 2 | `::test_cli_out_and_input_error` |
| 与 `policy diff` 组合用法文档化：两次 matrix 结果可肉眼/工具 diff | `::test_matrix_snapshot_diffable` |
| 统一入口 `python3 -m gateway policy matrix` 可达 | `::test_gateway_entry_dispatches` |

边界：只做**静态全组合求值**——不带真实参数（用每个工具的"最小合法参数"或空参，
按引擎默认路径）；不产生审批票据、不写审计链（只读求值）；
不做"影响面评分"，只给事实数据；不做性能基准。

---

### M17 —— 锚定比对 CLI（`audit anchor-diff`）⬜

- [ ] **比对两份锚定文件，检出异常重算痕迹（head 相同但 count 不同 / count 相同 head 却变 / 无共有窗口等）**

为什么现在做：M4 的锚定是"某时刻 head=X 的纸条"。运维会把锚定文件定期存档；
要判断"链是否被悄悄重算过"，把**前后两份锚定**放在一起比对是最直接的证据。
现状只有 `audit verify`（单份锚定 vs 当前文件），**没有"两份锚定互相对照"**。纯 stdlib。

验收标准：

| 验收点 | 证据 |
|---|---|
| `--older a.json --newer b.json`：仅比锚定文件本身（不再重算审计文件），输出关系判定 | `gateway/tests/test_audit_anchor_diff.py::test_compares_two_anchors` |
| 分类：`ok`（newer.count ≥ older.count 且非异常） / `rewritten`（older.head 在 newer 链里不可达或 count 倒退） / `diverged`（同 count 不同 head） | `::test_classifies_ok_rewritten_diverged` |
| 任一份锚定格式非法（kind/version 不对、字段缺失）一次报全，退出码 2 | `::test_invalid_anchor_format` |
| 结论确定性输出（含两份锚定各自的 head/count/ts 摘要） | `::test_deterministic_output` |
| 与 `audit verify` 的边界写清：anchor-diff 只看锚定之间的关系，不读取审计数据 | `::test_no_audit_file_required` |
| 统一入口 `python3 -m gateway audit anchor-diff` 可达 | `::test_gateway_entry_dispatches` |

边界：**只比对锚定文件**（两份 head/count/ts），不读取/不重算审计记录；
不证明"哪一个是真的"（锚定文件的可信性仍由存放位置决定，M4 边界不变）；
只做三方判定，不做"重建链"。

---

### M18 —— 策略静态检查 CLI（`policy lint`）⬜

- [ ] **对单份策略做静态体检：不可达规则、互相遮蔽、过宽 allow、缺 default_effect、配额与风险上限不一致等**

为什么现在做：策略 JSON 校验（`PolicySet.load`）只保证**语法/结构合法**，
不保证**语义没坑**：比如一条永远轮不到的规则、一条 `*` 全通配的 allow、
超过 `risk_ceiling` 的规则永远是死代码。改策略时这些很难肉眼发现。纯 stdlib。

验收标准：

| 验收点 | 证据 |
|---|---|
| 检测「不可达规则」：被更早的规则在同 tool 同参数条件下永久遮蔽的规则 | `gateway/tests/test_policy_lint.py::test_detects_unreachable_rule` |
| 检测「过宽 allow」：`tool="*"` 或参数全通配的 allow 规则给出 warning | `::test_flags_overbroad_allow` |
| 检测「风险上限冲突」：规则要求 allow 但声明的 risk 等级 > `risk_ceiling` | `::test_flags_risk_ceiling_conflict` |
| 输出按规则 id 排序的 JSON 列表（severity/rule_id/message），确定性；无问题输出空列表 + 退出码 0 | `::test_deterministic_and_clean_exit` |
| 非法策略（结构错）走既有 `PolicyError` 报全，退出码 2 | `::test_invalid_policy_reports_all_errors` |
| 统一入口 `python3 -m gateway policy lint` 可达 | `::test_gateway_entry_dispatches` |

边界：**仅静态分析**，不改策略、不阻断加载；lint 是建议而非强制（warning 不
影响引擎行为）；不实现"自动修复"；分析规则集合时只对**结构相同签名**做遮蔽
判定，不做通用定理证明。

---

### M19 —— 审批积压 / 超时报告 CLI（`audit overdue`）⬜

- [ ] **从审计链找出「已发起但既未 granted 也未 denied」超过给定阈值的票据，列成超时审批清单**

为什么现在做：审批是"一次性、会过期"的，但**谁在什么时候发起的、已经挂多久了**
需要一张清单——值班/审计场景要快速看到"有没有长期没人处理的待审票"。
`audit query --event approval_requested` 只给原始事件，不给"已过多久"。纯 stdlib。

验收标准：

| 验收点 | 证据 |
|---|---|
| 识别 `approval_requested` 且其后无 granted/denied/consumed 的票据 = 挂起 | `gateway/tests/test_audit_overdue.py::test_identifies_pending_tickets` |
| 超时判定：当前时间 - 发起时间 > `--older-than` 阈值（如 1h/24h），输出超时清单 | `::test_threshold_filters_by_age` |
| 可按 `--actor` 过滤；非法阈值一次报全（退出码 2） | `::test_actor_filter_and_validation` |
| 坏链拒绝（退出码 3）；确定性输出（按发起时间/票据排序） | `::test_refuses_broken_chain_and_deterministic` |
| 时间基准可注入（`--now`），便于测试与重放 | `::test_now_injection` |
| 统一入口 `python3 -m gateway audit overdue` 可达 | `::test_gateway_entry_dispatches` |

边界：只读审计链，**不改变票据状态**（超时报告≠自动拒绝/自动过期）；
不重算 TTL（票据真实过期仍以 store 为准）；"当前时间"默认取系统 UTC，可用
`--now` 注入；不做告警推送（那是运维编排的职责）。

---

### M20 —— 部署自检 CLI（`wardrail selfcheck`）⬜

- [ ] **一条命令检查部署是否满足威胁模型前提：审计文件 / 锚定目录是否分离、策略可读、目录权限、是否带默认策略**

为什么现在做：`docs/THREAT-MODEL.md` 列了 5 条**部署假设**（审计文件在 agent
无写权限的位置、锚定存独立存储、策略走 code review 等）。这些现在只在文档里，
**没有可执行的自检**。把假设变成一条可跑的命令（输出 PASS/WARN/FAIL 清单），
让接入方自证合规。纯 stdlib（用 `os.stat` / 权限位判断）。

验收标准：

| 验收点 | 证据 |
|---|---|
| 检查项：审计文件存在且不在 workspace 内 / 锚定目录与审计目录不同 / 策略文件可读且当前生效版本的 hash 可打印 / 审计文件可写（append） | `gateway/tests/test_selfcheck.py::test_checks_expected_conditions` |
| 每项输出 `PASS`/`WARN`/`FAIL` + 一句原因，整体结论：有 FAIL 则退出码 3，仅 WARN 退出码 0（或不失败） | `::test_status_and_exit_codes` |
| 与 `audit verify`/`audit anchor` 协同：能对当前审计链做一次 verify（头链完好性） | `::test_runs_audit_chain_verification` |
| 不修改任何文件（纯只读检查） | `::test_is_read_only` |
| 输出确定性（按检查项名排序）；`--json` 输出结构化 | `::test_deterministic_and_json_mode` |
| 统一入口 `python3 -m gateway selfcheck`（或 `python3 -m wardrail`）可达 | `::test_gateway_entry_dispatches` |

边界：只做**环境事实检查**，不做修复（不创建/不移动/不改权限——检测到问题就
报告，处置留给部署方）；不做"安全评分"夸大成"已合规"；不联网、不读系统内核
隔离状态（不是 OS 级检测）。

---

## 失败与搁置记录

| 项 | 尝试次数 | 原因 | 已尝试 | 结论 |
|---|---|---|---|---|
| — | — | 暂无 | — | — |
