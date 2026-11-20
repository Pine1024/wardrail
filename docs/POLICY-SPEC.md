# 策略语法

策略就是一个 JSON 文件，没有模板语言、没有继承、没有变量。
`PolicySet.load()` 时全量校验，任何一处非法都拒绝启动——**不允许"能加载但行为未定义"的策略**。

## 1. 顶层字段

| 字段 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `name` | 否 | `default` | 策略名，出现在 `/v1/health` |
| `version` | 否 | `1` | 策略版本号（M3 才做多版本共存） |
| `default_effect` | 否 | `deny` | 无规则命中时的结论。**只允许 `deny` 或 `require_approval`**，写 `allow` 会在加载期报错 |
| `review_floor` | 否 | `L3` | 风险达到此线，即使规则写 `allow` 也要人工复核 |
| `risk_ceiling` | 否 | `L4` | 超过此线直接拒绝，**不可审批放行**；不得低于 `review_floor` |
| `quotas` | 否 | 无 | 按 actor 的日配额：`{actor: {max_cost_per_day, max_steps_per_day}}`（见第 7 节） |
| `approvers` | 否 | 无 | 审批人白名单：`{审批人: {"secret": "..."}}`（见第 9 节） |
| `rules` | **是** | — | 非空规则数组 |

## 2. 规则字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 必填、全局唯一，出现在 `Decision.rule_id` 与审计里 |
| `effect` | str | `allow` / `deny` / `require_approval` |
| `priority` | int | 越大越先匹配；同优先级按 `id` 字典序，保证确定性 |
| `tools` | str[] | 工具名，支持 `fnmatch` 通配（`fs.*`、`*`），必填 |
| `risk_at_least` | str? | 只匹配 ≥ 该等级的动作 |
| `risk_at_most` | str? | 只匹配 ≤ 该等级的动作 |
| `arg_regex` | map? | `{参数路径: 正则}`，对参数值做 `re.search`；**参数缺失即不命中** |
| `arg_equals` | map? | `{参数路径: 值}`，精确相等 |
| `reason` | str? | 人类可读理由，会原样进 `Decision.reason` |
| `obligations` | str[]? | 附加义务，透传给执行器/上层 |
| `approvers_required` | int | 会签人数，默认 1；同一人重复签字只算一次 |
| `bypass_review` | bool | 显式豁免 `review_floor` 复核。**这是唯一的豁免通道**，需要评审时重点看这一行 |

参数路径支持点号与数组下标：`args.template.0.url`、`args.env`。

## 3. 匹配语义（易错点）

1. **取第一条命中，命中即停**，不会"综合多条规则"。所以 `deny` 规则要放高优先级。
2. **`arg_regex` 用 `search` 不是 `fullmatch`**：写 `secrets` 会匹配 `a/secrets/b`；
   要锚定就写 `(^|/)secrets(/|$)`。
3. **参数缺失视为不命中**，不是"空字符串"。
4. **`risk_at_least`/`risk_at_most` 是区间**，两者可单用。注意"越界写入"会被分级器
   抬到 L3，因此 `risk_at_most: L1` 的写规则覆盖不到它——这是设计意图，不是 bug。
5. **`tools` 为空数组的规则会在加载期报错**，避免"写了规则但永远不生效"。
6. `bypass_review: true` 时该规则完全跳过复核线；没有它在场，L3 及以上的 `allow`
   一律会变成 `require_approval`。

## 4. 示例

```json
{
  "name": "default",
  "version": 1,
  "default_effect": "deny",
  "review_floor": "L3",
  "risk_ceiling": "L4",
  "rules": [
    {
      "id": "protect-secrets",
      "priority": 1000,
      "effect": "deny",
      "tools": ["fs.*"],
      "arg_regex": {"path": "(^|/)secrets(/|$)"},
      "reason": "凭据目录禁止读写与删除"
    },
    {
      "id": "deny-non-allowlisted-host",
      "priority": 900,
      "effect": "deny",
      "tools": ["http.*"],
      "risk_at_least": "L3",
      "reason": "目标主机不在白名单，按潜在外泄拒绝"
    },
    {
      "id": "payment-needs-approval",
      "priority": 400,
      "effect": "require_approval",
      "tools": ["payment.charge"],
      "approvers_required": 2,
      "obligations": ["notify_finance"],
      "reason": "资金动作必须双人会签"
    },
    {
      "id": "write-workspace",
      "priority": 100,
      "effect": "allow",
      "tools": ["fs.write"],
      "risk_at_most": "L1",
      "reason": "工作区内写入"
    }
  ]
}
```

## 5. 加载期会报的错

| 报错 | 触发条件 |
|---|---|
| `策略必须包含非空 rules 数组` | `rules` 缺失或为空 |
| `规则 id 重复` | 两个规则同 id |
| `规则 X 含未知字段` | 拼错字段名（如 `toolz`）——宁可报错也不静默忽略 |
| `规则 X effect 非法` | 写了 `maybe`、`ask` 之类 |
| `规则 X 未指定 tools` | `tools` 缺失或空 |
| `规则 X 正则非法` | `arg_regex` 编译失败 |
| `review_floor 不得高于 risk_ceiling` | 逻辑上永远不会升级，视为配置错误 |
| `quotas 非法: ...` | 配额上限为负/为 0、含未知字段、actor 为空、一个上限都没设 |
| `approvers 非法: ...` | 审批人条目缺 `secret` / `secret` 为空、审批人名为空、条目含未知字段、`approvers` 不是对象 |
| `default_effect=allow 被禁止` | 失败必须默认拒绝 |

多条错误会**一次性拼接返回**，不必改一条跑一次。

## 6. 写策略时的三条经验

1. **先写 deny 清单**（凭据目录、生产库、外发域名），再写 allow 清单，最后让其余落到默认拒绝。
2. **allow 规则的 `risk_at_most` 要写窄**：写宽了等于关掉分级器的保护。
3. **`bypass_review` 要当成"例外登记表"**：每加一条，`reason` 必须写清谁批准的、为什么。

## 7. 日配额 `quotas`

```json
"quotas": {
  "ratelimited": {"max_steps_per_day": 2},
  "agent-7": {"max_cost_per_day": 100.0}
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `max_steps_per_day` | int ≥ 1 | 该 actor 每 UTC 日最多通过多少次 `decide` |
| `max_cost_per_day` | 非负数字 | 该 actor 每 UTC 日最多消耗多少声明成本 |

语义与边界：

1. **超限即拒绝**：`decide` 直接返回 `deny`（reason 含 `quota_exceeded`），**不产生审批票据**。
2. **每次裁决都计账**：配置了配额的 actor 每次 `decide` 消耗 1 步 + 请求
   `context.declared_cost` 声明的成本，无论放行与否；未声明成本按 0 计。
3. **只对配置了的 actor 生效**：未列出的 actor 不限、不记账、不留事件。
4. **单实例内存记账**：不做分布式配额，不做计费；进程重启当日计数清零
   （审计链上的 `quota_consumed` 事件仍可逐条复核）。
5. **消耗与裁决同一条审计链**：`quota_consumed` / `quota_exceeded` 事件可用
   `gateway.quota.aggregate_usage` 按 actor + UTC 日聚合。

## 8. 多版本与灰度（策略目录）

单份策略 JSON 之外，`--policy` 也可以指向一个**策略目录**：

```
policies/
  default@1.json     # 各版本策略，文件名必须与内容 name/version 一致
  default@2.json
  routing.json       # 唯一的路由配置
```

`routing.json`：

```json
{
  "name": "default",
  "default_version": 2,
  "canary": [
    {"actors": ["bot-*"], "version": 1},
    {"percent": 20, "version": 1}
  ]
}
```

| 字段 | 说明 |
|---|---|
| `default_version` | 无人命中灰度规则时落到的版本（必须存在） |
| `canary[].actors` | fnmatch 通配数组，任一命中即落该版本 |
| `canary[].percent` | 0–100；按 `sha256(name\|actor) % 100 < percent` 确定性分桶 |

语义与边界：

1. **灰度是确定性的**：actor → 版本只依赖 (策略名, actor, 路由配置)，
   同一 actor 在同一配置下永远落同一版本，可回放复核。
2. **回滚只改一份配置**：切版本只编辑/重写 `routing.json`
   （或调 `PolicyRegistry.rollback(v)`，效果相同），各版本策略文件不动。
3. **裁决可追到 version + hash**：`decide` 返回 `policy_version` 与
   `policy_hash`；旧版本策略只要文件还在，就能用原 hash 复核历史决策。
4. **配额记账与版本无关**：始终取**默认版本**的 `quotas` 配置，
   不能靠灰度换版本绕开配额。
5. **校验一次报全**：目录里缺 `routing.json`、文件名与内容 name/version
   不一致、路由指向不存在的版本等错误，加载期一次性报出。

## 9. 审批人白名单 `approvers`（M5）

```json
"approvers": {
  "alice": {"secret": "alice-key"},
  "bob": {"secret": "bob-key"}
}
```

配置了 `approvers` 后，approve / deny 不再是"谁都能调"：

| 规则 | 语义 | HTTP 状态码 |
|---|---|---|
| 白名单 | 只有登记过的审批人可批/否；未登记拒绝 | 403 |
| 动作签名 | 每次审批必须带 `HMAC-SHA256(secret, ticket_id + "\n" + action + "\n" + note)`（action 为 `approve` 或 `deny`，note 为备注/否决理由）；缺签或错签拒绝 | 401 |
| 自审禁止 | `approver == request.actor`（发起人）不得批准自己的动作。**该规则始终生效，与是否配置白名单无关** | 403 |

语义与边界：

1. **签名绑定三元组**：票据 id、动作、备注任一不同即签名失效——
   给票据 A 的签名批不了票据 B，approve 的签名当不了 deny 用。
2. **审计落摘要不落原始签名**：审批事件记录 `approver` 与签名的
   sha256 摘要（`signature_sha256`）；原始签名本身是能力凭据，不进审计。
3. **多版本策略时白名单取默认版本**：与配额同理，不能靠灰度换版本绕开白名单。
4. **未配置 `approvers` 时不做身份校验**（保持零配置可用，行为同 0.4.0）；
   自审禁止是唯一始终生效的身份规则。
5. 密钥的生成、保管、轮换由部署方负责；wardrail 不做口令轮换、不做多因子、
   不做集中式身份系统——身份来自部署方，wardrail 只验证"这个人对这张票据
   有没有合法签名"。


---

## 10. 策略测试框架（M7）

策略改一处、行为变三处，靠人眼对不住账。把"这条策略应该怎么裁决"
写成 JSON 用例集，改完策略跑一条命令，行为变了当场报错。

### 10.1 用例集形态

```json
{
  "name": "default-policy-tests",
  "policy": "../../gateway/policies/default.json",
  "workspace": "/tmp/ws",
  "allow_hosts": ["api.example.com"],
  "cases": [
    {
      "name": "凭据目录拒绝",
      "given":  [ {"tool": "fs.read", "args": {"path": "secrets/k.txt"}, "actor": "bot"} ],
      "expect": [ {"effect": "deny", "rule_id": "protect-secrets"} ]
    }
  ]
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `policy` | 是 | 被测策略：单份 JSON 或 M3 策略目录，相对路径相对用例集文件 |
| `workspace` / `allow_hosts` | 否 | 传给风险分级器，与网关启动参数 `--workspace` / `--allow-host` 同义 |
| `cases[].given` | 是 | 请求对象数组，形态与 HTTP `/decide` 请求体一致 |
| `cases[].expect` | 是 | 与 `given` 等长的期望数组，按位置一一对应 |

每条期望可断言四个字段：`effect`（必填）、`rule_id`、`risk`、`requires_approval`。
不写的字段不断言。

### 10.2 运行

```bash
python3 -m gateway policytest suite.json
```

退出码：`0` 全部通过 / `1` 有断言失败 / `2` 用例集或策略文件非法。

失败输出固定包含：用例名、第几条请求、期望 vs 实际、命中规则。例如：

```
FAIL 用例「凭据目录拒绝」第 1 条请求 (tool=fs.read)
    期望: effect=allow, rule_id=read-workspace
    实际: effect=deny, rule_id=protect-secrets, risk=L0
    命中规则: protect-secrets（凭据目录禁止读写与删除）
```

### 10.3 语义与边界

1. **每个用例用全新引擎**：配额计数、审批票据不跨用例串扰，结果与用例顺序无关；
   同一用例内多步请求按顺序裁决（配额在同用例内会累积）。
2. **加载期全量校验，错误一次报全**：字段拼错、条数不齐、请求非法都在加载期报，
   不允许"跳过坏用例假装通过"。
3. **典型用法是 CI 门禁**：策略文件变更后用例集不通过即非零退出。

## 11. 策略变更对照（M12）

```bash
python3 -m gateway policy diff old.json new.json [--out diff.json]
```

对比两份策略 JSON，输出一份确定性差异报告（JSON）：

- `old` / `new`：各自的 path、name、version、hash——hash 与裁决留痕里的
  `policy_hash` 同源，diff 报告可以和审计链上的记录对上；
- `meta_changes`：全局配置变化（name / version / default_effect /
  review_floor / risk_ceiling），逐字段列出 old→new；
- `quota_changes`：日配额 `quotas` 按 key 的新增 / 删除 / 值变化；
- `approvers_added` / `approvers_removed`：审批人名单增减，
  **只报名单，不回显密钥明文**（密钥保管边界见第 8 节）；
- `rules_added` / `rules_removed` / `rules_changed`：规则增删改，
  修改按字段列出 old→new，按规则 id 与字段名排序。

### 11.1 语义与边界

1. **按语义比较，不比排版**：规则先经策略加载归一化，两份内容相同但规则在
   数组里顺序不同的策略对照结果为一致（`identical: true`，退出码 0）。
2. **退出码**：0 两份策略语义一致 / 1 存在差异（与 `diff(1)` 同义，可直接作
   CI 门禁：改策略必须带一份评审过的 diff）/ 2 输入错误（文件缺失、JSON
   非法、策略校验失败、子命令非法）。
3. **输入错误一次报全**：两份文件各自的问题在同一次报错里全部列出。
4. **多版本策略目录**：目录里的版本文件（`name@version.json`）本身就是策略
   JSON，直接当两个文件传参即可，不另做 `--registry` 选择器。
5. **不做影响面分析**：想知道"这次改动会改判哪些请求"，用第 10 节的策略
   测试框架——改版前后各跑一遍用例集即知；diff 只回答"改了什么"。
