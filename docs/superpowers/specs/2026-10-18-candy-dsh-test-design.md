# 糖果测试 DeepSeek Harness 自动测试设计

日期：2026-10-18

状态：设计稿，供用户审阅；尚未开始实现。

## 目标与已确认范围

在“糖果测试”页面现有“API 自动测试”“Codex 自动测试”两个标签页之后，增加第三个“DeepSeek Harness 自动测试”标签页。三种方式共用同一道糖果题、同一套判分规则、同一套批次编排与结果表。

用户已确认：

- 只增加糖果测试页面的入口，不修改“模型测试”页面。
- 模型与推理强度跟随本机 DeepSeek Harness 桌面版当前配置，页面只读展示，不提供模型选择器。
- 复用 DSH 桌面版已保存的登录，不要求用户另填 API Key。
- 先完成设计稿与实施计划，再开始实现。

第一版不增加模型切换、会话复用、历史记录、DSH 多实例并发、跨平台支持。

## 可行性结论与实测依据

本机实测确认 DSH 自带命令行，可直接发起一次性模型请求：

- 入口：`%LOCALAPPDATA%\Programs\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd`，`dsh --version` 返回 `0.2.1-rc.2`，耗时约 0.2 秒。
- 一次性任务：`dsh --profile headless --json`，题目从标准输入或位置参数传入，进程打印最终回答后退出，退出码 0 表示完成、1 表示中止或失败。
- 输出：标准输出为行 JSON 事件流，`final` 事件携带最终回答，`status` 的 `step_end` 事件携带本次请求用量，`turn_end` 的 `reason` 携带结束原因。
- 单轮耗时：约 2.2～2.7 秒（含 Electron 运行时冷启动）。

同时确认了三个必须处理的约束：

1. headless profile 默认禁用凭据存储、authorization 与 DeepSeek 账号消费方，直接运行会以 `MISSING_CREDENTIAL` 失败；需要追加 `--patch` 覆盖层恢复这三项，并按桌面版配置指定默认模型。
2. 命令行没有列出或选择模型的参数，模型只能来自 profile 配置。
3. `--json` 的标准输出仍会混入 `[llm-deepseek-account] ...` 这类非 JSON 诊断行，标准错误还会出现 Electron crashpad 噪声；解析必须逐行容错。

## 非目标

- 不在“模型测试”页面增加 DSH 入口。
- 不通过 DSH 采集指纹或重建指纹库。
- 不修改用户的 DSH profile、settings 或凭据文件。
- 不实现 DSH 会话复用、`--session-id` 续跑或历史清理。
- 不解析或展示 `thinking` 事件内容。
- 不把 DSH 的 `[llm-deepseek-account]` 日志、crashpad 噪声或内部堆栈返回给页面。

## 架构与复用边界

```text
糖果测试页（浏览器）
  ├─ API 标签页    → POST /api/candy/api/probe   → enrollment.request_completion_result
  ├─ Codex 标签页  → POST /api/candy/codex/probe → codex_runner.request_codex_completion_result
  └─ DSH 标签页    → POST /api/candy/dsh/probe   → dsh_runner.request_dsh_completion_result

状态检查
  └─ POST /api/dsh/status → dsh_runner.get_dsh_status

三种 probe 共同使用
  → candy_testing.build_candy_result（计时、判分、TPS）
  → candy_routes._timed_probe（结构化错误与脱敏）
  → 前端 candy-test-core.mjs 的批次编排与统计
```

新增：

- `dsh_runner.py`：运行时发现、状态检查、临时 patch 生成、子进程执行、事件解析、错误转换。
- `dsh_routes.py`：`/api/dsh/status` 蓝图。
- `candy_routes.py` 增加 `/api/candy/dsh/probe`（与另两种模式同属糖果评测边界）。
- `tests/test_dsh_runner.py`、`tests/test_dsh_routes.py`。

不修改 `codex_runner.py`、`codex_routes.py`、`candy_testing.py`、`fingerprint.py`、`bank_builder.py`、`enrollment.py` 和任何指纹数据文件。进程树回收、输出合并与脱敏是少量独立工具函数，DSH 模块自带实现，避免改动 Codex 路径及其既有测试夹具。

## DSH 运行时发现

DSH 可执行文件为 `dsh.cmd`。手动路径始终优先；未填写时按以下顺序发现，并返回实际选中的完整路径：

1. 请求中的显式路径（界面手动填写）。
2. `MODELTRACE_DSH_PATH` 环境变量。
3. `%LOCALAPPDATA%\Programs\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd`。
4. `shutil.which("dsh.cmd")`，即用户通过 DSH 的“管理 dsh 命令”把它加入 PATH 后的位置。

每个候选必须是存在的普通文件、文件名（不区分大小写）为 `dsh.cmd`，并能在 15 秒内成功执行 `--version`。版本输出按 `数字.数字.数字` 加可选预发布后缀解析；解析失败或退出码非零即视为该候选无效。显式路径无效时不回退自动发现，直接报错。

非 Windows 环境直接返回“DeepSeek Harness 自动测试仅支持 Windows”。

## 状态检查

`get_dsh_status()` 返回结构化状态，不访问网络、不发起模型请求：

```json
{
  "available": true,
  "signed_in": true,
  "path": "C:\\...\\runtime\\cli\\bin\\dsh.cmd",
  "source": "desktop",
  "version": "0.2.1-rc.2",
  "model": {"provider": "deepseek-account", "model": "deepseek-flash", "reasoning_effort": "max"}
}
```

- `source` 取值为 `manual`、`environment`、`desktop`、`path`。
- `model` 来自 `<DSH_HOME>/profiles/desktop/cordis.patch.yml` 中 `agent-default-model` 条目的 `provider`、`model`、`reasoningEffort`；条目不存在或字段缺失时整体为 `null`。
- `signed_in` 表示 `<DSH_HOME>/.credentials.yaml` 中存在至少一条凭据记录。它只用于提示，不作为开始测试的硬性条件，因为环境变量或 `.env` 中的 `DEEPSEEK_API_KEY` 同样可用。
- 不可用时 `available=false` 并通过 `error` 给出中文原因，其余字段按可获取程度返回。
- `DSH_HOME` 取环境变量，未设置时为 `%USERPROFILE%\.dsh`。

读取桌面版 patch 只做只读扫描：定位 `- id: agent-default-model` 条目，读取其 `config` 下的 `provider`、`model`、`reasoningEffort` 三个标量。不修改该文件，不做完整 YAML 解析。

## 执行方式

每一轮启动一个独立的 `dsh` 进程，轮次之间没有会话历史。

固定命令语义：

```text
dsh.cmd --profile headless --patch <临时patch文件> --json
```

题目通过标准输入以 UTF-8 写入，不使用位置参数，避免 Windows 命令行长度与引号转义问题。子进程使用参数列表与 `shell=False`，并创建新进程组。

工作目录为本次调用新建的临时目录，结束后递归删除。代理即使违规调用工具，也只会看到一个空目录；写入由只读沙盒拒绝，读取与命令执行则由临时 patch 禁用的工具插件兜住（见下一节）。

### 临时 patch

每次调用生成一个临时 YAML 文件，进程退出后删除。内容由三部分组成：

1. 恢复凭据与账号消费方：

```yaml
- id: credentials
  disabled: false
- id: authorization
  disabled: false
- id: deepseek-account
  disabled: false
```

2. 复用桌面版模型选择（仅当状态检查读到完整 `provider` 与 `model` 时写入）：

```yaml
- id: agent-default-model
  config:
    provider: deepseek-account
    model: deepseek-flash
    reasoningEffort: max
```

`provider` 和 `model` 必须匹配 `[A-Za-z0-9._/-]{1,128}`，`reasoningEffort` 必须属于 `off`、`minimal`、`low`、`medium`、`high`、`max`、`xhigh`；任一不合法就省略整个条目或该字段，绝不把未校验文本写入 YAML。

3. 基准测试专用权限：

```yaml
- id: permission
  config:
    presets:
      modeltrace-benchmark:
        sandbox: read-only
        approval: never
    defaultPreset: modeltrace-benchmark
```

4. 禁用会访问本机文件、执行命令或联网的工具插件：

```yaml
- id: tool-fs
  disabled: true
- id: tool-pwsh
  disabled: true
```

完整禁用清单：`tool-fs`、`tool-fs-search`、`tool-pwsh`、`tool-bash`、`tool-jobs`、`tool-web`、`tool-skill`、`tool-subagent`、`tool-subagent-fork`、`tool-subagent-control`、`tool-subagent-list-agents`、`tool-workflow`、`tool-working-directory`、`tool-plugin-manager`。

DSH 的只读沙盒只限制写入，不阻止读取文件、执行命令或联网；糖果题要求“不使用任何外部工具”，所以基准运行必须把工具面本身关掉，而不能依赖沙盒。审批策略固定为 `never`，防止无界面进程等待一个永远不会到来的审批。清单只覆盖 headless profile 实际挂载的条目；DSH 升级后若条目改名，运行会以真实错误暴露，而不是静默放开。

### 超时与回收

- 超时沿用糖果测试的 `timeout_seconds`（30～1800 秒，默认 600）。
- 超时后先按进程树终止（`taskkill /PID <pid> /T /F`），再兜底调用 `process.kill()`，并回收剩余输出。
- 无论成功、失败、超时还是解析异常，都删除临时 patch、临时工作目录与所有临时文件。

## 事件解析与用量映射

逐行读取标准输出：能解析为 JSON 对象的行进入事件处理，其余行（例如 `[llm-deepseek-account]` 诊断）直接忽略。

- `session`：记录 `sessionId`，仅用于诊断，不返回给页面。
- `status` 且 `phase=step_end`：读取 `usage`，以最后一个带 `usage` 的 `step_end` 为准。多步骤（模型调用工具）时按最后一次请求计量，避免把累积上下文重复计入。
- `status` 且 `phase=turn_end`：`reason.kind` 为 `completed` 表示正常完成，其他值按失败处理，并取 `reason.error.code` 与 `reason.error.message`。
- `error`：直接驱动的失败，流中没有 `final`，取 `message`。
- `final`：最终回答文本，允许为空字符串。
- `thinking`、`text`、`tool_call`、`tool_result` 一律忽略。

用量映射：

| 糖果字段 | 来源 |
|---|---|
| `input_tokens` | `inputTokens + cacheReadTokens + cacheWriteTokens`，缺项按 0 计；三项都缺失时为 `null` |
| `output_tokens` | `outputTokens` |
| `reasoning_tokens` | 恒为 `null`，DSH 事件流没有独立推理计数 |

输入包含缓存读取，与设计稿中 Anthropic“输入含缓存输入”的口径一致；推理 tokens 不重复计入输出。所有数值必须是大于等于 0 的整数，否则该字段记 `null`。整个 `usage` 三项都不可用时返回 `null`。

## HTTP 接口

### `POST /api/dsh/status`

请求：

```json
{"dsh_path": "C:\\optional\\path\\dsh.cmd"}
```

`dsh_path` 可省略或为空，此时自动发现。成功与不可用都返回 HTTP 200，响应体为上一节的状态结构。请求体不是 JSON 对象或 `dsh_path` 不是字符串时返回 400。

### `POST /api/candy/dsh/probe`

请求：

```json
{
  "question_id": "candy-v1",
  "dsh_path": "C:\\optional\\path\\dsh.cmd",
  "timeout_seconds": 600
}
```

不接受题目文本、模型、推理强度或任意 CLI 参数。成功响应与另两种模式完全一致：

```json
{
  "question_id": "candy-v1",
  "status": "correct",
  "answer": "...<final-answer>21</final-answer>",
  "final_answer": 21,
  "grading_reason": "答案正确",
  "usage": {"input_tokens": 6773, "output_tokens": 24, "reasoning_tokens": null},
  "elapsed_seconds": 2.61,
  "tps": 9.2,
  "error": null
}
```

状态码：

- 400：请求字段非法或超时超出范围，不启动模型请求。
- 409：题目标识与服务端不一致，不启动模型请求。
- 200 + `status="error"`：找不到可用的 `dsh.cmd`、凭据缺失、执行失败、超时或空回答。与另两种模式一致，单个失败轮仍返回结构化结果，保留实际耗时，不把失败当作答案错误。

失败时若已拿到部分用量或部分回答，按 `StructuredCompletionError.details` 保留，供 `_timed_probe` 写回本轮结果。凭据类错误（`MISSING_CREDENTIAL`、`ACCOUNT_SIGN_IN_REQUIRED`、`ACCOUNT_TOKEN_INVALID`）与升级提示（`CLIENT_UPGRADE_REQUIRED`）转换为可操作的中文错误文本，其余错误透出 CLI 返回的简化原因。

## 前端交互

糖果测试页标签页顺序为“API 自动测试”“Codex 自动测试”“DeepSeek Harness 自动测试”。

DSH 表单包含：

- DSH 路径：可留空自动检测，也可填写完整 `dsh.cmd` 路径；“自动检测”按钮忽略当前输入重新发现并回填实际路径。
- 运行时状态：显示版本、模型（`provider / model`）、推理强度与登录提示；失败时显示可操作的中文原因。
- 测试轮数：默认 5，范围 1～50。
- 请求超时：默认 600 秒，范围 30～1800。
- “开始测试”按钮。

模型区域只读，不提供下拉与刷新按钮。切换标签页不触发重复检测；首次进入该标签页时执行一次状态检查，与 Codex 标签页的初始化时机一致。

开始批次前先做状态检查：`available` 为假时不开始批次并显示原因；`signed_in` 为假只提示，不阻断，因为环境变量密钥可能可用。批次开始后冻结配置，`updateAutomaticControls` 把 DSH 表单纳入统一的禁用与互斥规则。

结果区标题为“DeepSeek Harness 糖果测试”，配置摘要为 `DeepSeek Harness · deepseek-account/deepseek-flash · 推理强度 max`；读不到模型时显示 `DeepSeek Harness · DSH 默认模型`。表格、统计、停止按钮与答案折叠区不新增字段。

第一版不持久化 DSH 路径，也不把路径写入 localStorage；自动发现覆盖常见场景，手动路径在本次页面会话内有效。

## 安全与稳定性

- 只执行通过校验的 `dsh.cmd`，使用参数列表，不拼接命令行，不经过 shell。
- 题目只走标准输入；临时 patch 只写固定条目与白名单校验过的字段。
- 临时目录与临时文件在 `finally` 中清理；超时路径必须回收进程树。
- 不返回、不记录 `.credentials.yaml`、账号 token、API Key 或任何环境变量值；状态检查只做存在性判断（是否有至少一条凭据记录），不解析也不保留其内容。错误文本沿用现有脱敏规则（隐藏 `Bearer`、`sk-`、`token=` 等）。
- 页面只收到最终回答、用量、耗时与中文错误，不返回 `thinking`、工具调用、内部日志或堆栈。
- Flask 仍只绑定 `127.0.0.1`；该接口不是为多用户远程服务设计的。

## 错误处理

| 情况 | 页面表现 |
|---|---|
| 找不到 `dsh.cmd` | 该轮调用失败：“未找到 dsh.cmd，请确认已安装 DeepSeek Harness 桌面版”；开始前的状态检查会先阻断批次 |
| 手动路径无效 | “DSH 路径无效或版本检查失败：<路径>” |
| 未登录或凭据缺失 | 该轮调用失败：“DSH 未登录或缺少可用凭据，请在 DeepSeek Harness 桌面版完成登录” |
| 模型不可用 | 该轮调用失败，透出 CLI 返回的简化原因（如 `MODEL_UNSUPPORTED`） |
| 超过超时 | 该轮调用失败：“DeepSeek Harness 执行超过 <n> 秒，已终止” |
| 无最终回答 | 该轮调用失败：“DeepSeek Harness 未返回有效回答” |
| 回答缺标签 | 不报错，按既有规则记“待判定” |

失败轮保留实际耗时；已取得的用量与部分回答一并保留，但不对部分回答做正确性判定。单轮失败不终止整批，前端按既有规则继续下一轮。

## 已知副作用

每次调用会在 DSH 的会话目录留下一条一次性会话记录（用于持久化与投影缓存）。第一版不清理这些记录；如需清理，属于后续独立需求。

## 测试策略

使用 Python 标准库 `unittest`，不增加生产依赖。所有行为先写失败测试。

`tests/test_dsh_runner.py` 覆盖：

- 显式路径、环境变量、桌面版安装目录、PATH 的发现优先级与来源标记。
- 文件名不符、路径不存在、非 Windows、`--version` 失败、版本格式异常。
- 状态响应：可用、不可用、模型读取成功与缺失、凭据存在与缺失。
- 桌面 patch 解析：标准条目、缺少字段、无关条目干扰、文件不存在。
- 命令构造：`--profile headless`、`--patch`、`--json`、题目走标准输入、不使用 shell。
- 临时 patch 内容与字段校验（非法 provider/model/effort 被省略）。
- 事件解析：正常完成、混入非 JSON 行、`turn_end` 失败、`error` 事件、空 `final`。
- 用量映射：完整字段、缓存字段缺失、零值、非法值、无用量。
- 超时终止与临时文件回收；子进程启动失败。
- 错误脱敏：不泄露 `Bearer`、`sk-`、token。

`tests/test_dsh_routes.py` 覆盖：

- `/api/dsh/status` 的 200、400 与不可用响应。
- `/api/candy/dsh/probe` 的 200 成功、200 失败轮、400、409。
- probe 只接收固定题目，不转发模型或任意参数。

`tests/test_test_page.py` 增加：

- 第三个标签页、DSH 表单控件、只读模型展示区域存在。
- 现有两种模式的断言保持不变。

手工集成验证：

1. 打开糖果测试页，切到 DSH 标签页，确认自动发现路径、版本与模型。
2. 以默认 5 轮执行一次，确认判分、用量、耗时、TPS 与统计正确。
3. 故意填写无效路径，确认错误提示可操作。
4. 确认运行后 `git status` 不包含项目文件改动（只有 DSH 自己的会话目录变化）。

## 验收标准

1. 糖果测试页出现第三个标签页，另外两个标签页行为不变。
2. 不填路径时能自动发现桌面版自带的 `dsh.cmd`，并把完整路径回填到输入框。
3. 状态区显示版本、模型（provider/model）与推理强度，且与 DSH 桌面版当前配置一致。
4. 默认 5 轮、600 秒配置下能完成真实调用，判分、用量、耗时与 TPS 显示正确；推理 tokens 显示“未提供”。
5. 输入 tokens 含缓存读取，数值与 DSH 事件流一致。
6. 轮数、超时校验与 400/409/200 失败轮语义与另两种模式一致。
7. 超时能回收进程树，临时 patch、临时目录不残留。
8. 页面与响应中不出现凭据、`thinking` 内容或内部日志；基准运行不向代理提供文件、命令或网络工具。
9. 新增测试与现有全部测试通过，`git diff` 不包含指纹数据或算法文件变更。
