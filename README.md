# ModelTest · 一站式模型测试

ModelTest（一站式模型测试）是一个本地运行的模型测试工具，基于 ModelTrace 扩展，集成 ModelTrace、Dubias 两套独立的模型指纹测试，以及糖果测试。支持手动输入、API 调用和本机 Codex 自动测试；Dubias 与糖果测试还支持 DeepSeek Harness。

ModelTrace 指纹引擎通过三条独立的长整数生成挑战提取多视角输出指纹，在统一候选库中判断模型家族和具体版本，并对未收录的库外模型拒绝归因；Dubias 使用自己的指纹库和评分器。

## 运行

### Python 后端版

Windows 用户安装 Python 3.11 或更新版本后，双击根目录的 `start.bat` 即可启动。安装 Python 时请启用 Python Launcher，或勾选 **Add Python to PATH**。

脚本只使用项目内的 `.venv`：不存在时自动创建，已有时直接使用。每次启动都在此环境中按 `requirements.txt` 安装或更新依赖，然后运行 `start.py` 并打开浏览器。本机 Python 仅用于首次创建环境；更新依赖不会升级 Python 解释器本身，获取依赖可能需要联网。

运行期间请保留命令窗口，按 `Ctrl+C` 停止服务。依赖安装失败时不会启动应用，并会保留窗口显示错误；已有虚拟环境损坏或版本不符合要求时，请将 `.venv` 重命名备份后重新运行脚本。

也可以手动安装依赖并启动：

```powershell
python -m pip install -r requirements.txt
python start.py
```

页面地址为 `http://127.0.0.1:7860/`。

### 纯静态浏览器本地版（GitHub Pages）

`static/index.html` 是不依赖后端的手动测试版本，特征提取、归因计算和指纹库读取都在浏览器本地完成：

```powershell
python -m http.server 8080 -d static
```

## 使用

- **手动测试**：复制三条挑战，分别发送给同一个待测模型，再粘贴每次完整输出。
- **API 自动测试**：填写 Base URL、API Key、模型名及并发数（默认 `3`）。程序会自动尝试 OpenAI Chat Completions 与 Anthropic Messages 格式，以三份有效回答为目标并发完成归因。
- **Codex 自动测试**：仅支持 Windows。打开该页签会自动发现桌面版自带的 Codex CLI，并显示完整 `codex.exe` 路径、来源、版本和登录状态；也可手动填写路径。使用当前 Codex 登录，默认模型为 `gpt-6-astra`，推理强度为 `low`。点击“自动检测”会重新发现桌面版 CLI，忽略当前输入路径。
- **指纹库管理**：位于“模型指纹测试(ModelTrace)”内，与“指纹测试”并列为子页签；可以新建指纹库，或通过 API 为现有指纹库添加模型指纹。

API Key 只用于当前页面发起请求，不写入磁盘。
API 测试按所选并发数执行，Codex 测试按顺序执行；最多尝试六条挑战，收齐三份有效回答后停止。

## 模型指纹测试(Dubias)

侧边栏的 **模型指纹测试(Dubias)** 是独立检测入口，通过 [Dubias 的 Python SDK（lmfpd）](https://github.com/Ikaleio/dubias/tree/main/sdk/python) 使用其挑战、参考库和评分器，不读取或修改 ModelTrace 指纹库。

页面分为“指纹测试”和“指纹库查看”两个子页签。指纹库查看展示当前评分库的模型名称、模型标识、家族和版本，可搜索或按家族筛选；刷新列表重新读取当前库，沿用 SDK 的缓存及后台更新机制，不调用待测模型。

“更新指纹库”会立即从配置的数据源下载当前发布的指纹库，下载及校验成功后替换缓存并刷新列表；失败时保留原有缓存。设置了内部镜像时使用该镜像；使用本地目录时，请先更新目录内的数据，再点击“刷新列表”。

- **手动测试**：生成三条 Dubias 挑战，粘贴一至三份回答后评分。一至两份有效回答只显示排名，不显示置信度。
- **API 自动测试**：支持 OpenAI Responses、Chat Completions、Anthropic Messages 和 Gemini；可选择 JSON 或 SSE、推理强度及 1–3 并发。每轮发出三次请求，失败项保留错误摘要；剩余有效回答仍可评分。本入口不自动重试。
- **Codex 自动测试**：仅支持 Windows，复用本机 Codex 的自动发现、登录检查和模型目录。默认三题并发、每题失败重试一次（可选 0–3 次），重试保持原挑战不变，间隔一秒；每次尝试默认超时 120 秒。推理强度留空时遵循 Codex 默认配置。挑战和评分均使用 Dubias。
- **DeepSeek Harness 自动测试**：仅支持 Windows，自动检测本机 `dsh.cmd`，使用 Harness 桌面版当前模型、推理强度和已有凭据。默认逐题采集，每题失败重试一次，每次尝试超时 600 秒；可调整并发数和重试次数。挑战和评分使用 Dubias SDK，Harness 调用由本项目适配器提供。
- **结果解释**：结果是 Dubias 库内候选排名，置信度不是模型身份证明，也不能与 ModelTrace v6 的开集归因概率直接比较。无有效回答或数列未通过检查时不显示排名。

Codex 采样按 [Dubias CLI 的实现](https://github.com/Ikaleio/dubias/blob/main/cli/codex-cli.ts) 对齐：每次在新建的空临时目录运行 `codex exec --strict-config --json`，使用只读沙箱、关闭网页搜索，读取用户配置；对完整 JSON 事件流检查工具调用、未知完成项、CLI 错误、退出码及 `turn.completed`，只取最后一条最终回答。成功完成后才用 Dubias 的解析器截取要求数量的整数，不接受被中断的部分输出。临时工作目录会清理，但与上游一样，不使用 `--ephemeral`，Codex 会按自身设置保存会话。进程超时继续使用本项目的 Windows 进程树清理逻辑。原 ModelTrace 的 Codex 测试行为保持不变。

Harness 每题也使用独立的空临时目录，复用只读沙箱和工具禁用配置；只接受正常结束且未调用工具的最终回答，再用 Dubias 数字解析器处理。超时会清理进程树，失败重试保持同一挑战。Harness 会话留存遵循其 CLI 配置。

重新运行 `start.bat` 会安装 `requirements.txt` 中固定版本的 SDK。首次检测下载 Dubias 参考数据到 `.cache/dubias/data.bin`，之后可复用缓存，SDK 默认每天检查更新。模型请求前先检查参考数据可用性。API Key 不写入磁盘，手动和 API 测试的回答不主动保存；本机 CLI 的会话留存遵循上述说明。

企业内网可以先在联网环境完成一次检测，再将 `.cache/dubias/data.bin` 随项目复制过去；也可通过环境变量配置数据来源：

- `MODELTRACE_DUBIAS_CACHE`：指定缓存文件的完整路径。
- `MODELTRACE_DUBIAS_SOURCE`：指定内部数据镜像 URL，或包含 Dubias `unified_bank.json` 与 `shared_detector.bin` 的本地目录。本地目录模式不会联网，也不能指向 ModelTrace 的 `data/`。

SDK 在有缓存时可以离线评分；无缓存且所有来源不可用时会提示加载失败。JSON 模式的超时覆盖完整响应；SSE 模式只限制首字节等待时间，流开始后没有整轮时间上限。当前集成不包含 Dubias CLI 独有的分词器探测、图片模式及建库命令。纯静态版仍使用 ModelTrace，引入 Dubias 的入口需要 Python 后端。

Dubias 及其 SDK 使用 [MIT 许可证](https://github.com/Ikaleio/dubias/blob/main/LICENSE)。本项目通过公开 SDK 接入，依赖包保留原有许可信息。

## 指纹库覆盖范围（5 大家族 · 30 个模型）

```text
gpt-5.4
gpt-5.5
gpt-5.6-sol
gpt-5.6-terra
gpt-5.6-luna
gpt-6-astra
gpt-6-sol
gpt-6-luna
gpt-6.1-sol
gpt-6.1-terra
gpt-6.2-astra
gpt-6.2-sol
claude-haiku-4-5-20251001
claude-haiku-5-5
claude-sonnet-4-6
claude-sonnet-5
claude-sonnet-5-5
claude-opus-4-6
claude-opus-4-7
claude-opus-4-8
claude-opus-5
claude-opus-5-5
deepseek-flash-0910
deepseek-flash-1017
volcengine-deepseek-v4-flash-ga-260731
glm-5.3
glm-5.3-flash
glm-5.2
glm-5.1
k3
```

GPT 采集自官方订阅 Codex，Claude 采集自 [OAIPro](https://api.oaipro.com/)。

## Codex 任务内监测插件

[ModelTrace Guard](codex-plugin/modeltrace-guard/README.md) 按工具调用次数，在后台从原 Codex 任务的冻结快照分别 fork 进行普通检测和异常复测，测后清理临时分支。正常结果静默保存，主任务无需等待检测。用户可调整工具间隔、复测次数（默认 3）、有效期和十种语言，不设每轮或任务累计探针上限。网页仪表盘提供完整历史分页和实时提醒；首次不一致要求智能体告知并暂停工作，额外复测全部不一致时停止原任务并拦截后续受支持的工作工具。探针由 Codex 自身生成并消耗对应推理额度，评分使用插件附带的 ModelTrace 指纹库，页面刷新不消耗模型额度。

安装后在 Codex CLI 的 `/hooks` 中审阅并信任插件 hooks，再在目标任务中开启监测。安装、配置和结果解释详见[插件使用说明](codex-plugin/modeltrace-guard/README.md)。

## 项目结构

```text
app.py                  Web 接口
v6_portable.py          双精度多视角特征提取与开集归因推理引擎
v6_builder.py           指纹库训练、校准与紧凑量化构建器
fingerprint.py          指纹归因入口与挑战生成
bank_builder.py         单库构建入口
challenge_suite.py      自动建库挑战套件
enrollment.py           API 调用与指纹采集
codex_runner.py / codex_routes.py  Codex 自动测试
dsh_runner.py / dsh_routes.py      DeepSeek Harness 糖果测试
rebuild_unified_bank.py 重建统一全局库
data/                   参考数据与指纹库
static/                 纯静态页面与浏览器本地推理核心 (fingerprint-core.js)
templates/              页面模板
```

## 声明

测试结果仅供参考，并非判断模型的决定性证据。

若待测模型不在指纹库中或置信度不足，系统将拒绝归因。`gpt-6.1-sol` 与 `gpt-6-astra` 的输出分布非常接近，两者之间的分辨结果可能不准确（在高推理强度下尤为明显），请谨慎参考。Claude Code 的系统提示词会影响模型偏好，测试结果存在较大偏差，建议不要在 Claude Code 中测试。

## 致谢

感谢 [hanlinwenyuan/hlwy-ai-checker](https://github.com/hanlinwenyuan/hlwy-ai-checker)。该项目较早将语言模型的随机数字生成偏差用于第三方 API 渠道一致性检查，为 ModelTrace 提供了重要参考。

[LINUX DO](https://linux.do/)
