# 给 Coding Agent 的任务：给 AionsHome（YY）接入 CodeBuddy CLI（ACP）本机线路

请在我自己的 AionsHome 仓库里实现这个功能。先检查当前版本、项目约定、模型注册表和私聊／群聊调用链，再参考包里的代码接进去。优先复用已有的线路管理、模型选择器、角色设置、哨兵和聊天分发结构，不要另起一套框架。

前置条件：本机已安装 CodeBuddy Code CLI（`codebuddy` 命令可用，当前已实测版本 **`2.191.3`**）并完成**官方登录**。线路通过本机 `codebuddy --acp` 复用登录态，不保存账号密码、Token 或 API Key，不读取或抓取浏览器登录态。

> 品牌说明：腾讯云 CodeBuddy 全平台已逐步升级为 **WorkBuddy Code**，CLI 命令仍为 `codebuddy`。

## 官方规则优先（开始前先确认）

- 本插件只通过 CodeBuddy 官方 CLI 和官方 ACP 接口调用模型；不绕过鉴权、配额、计费、权限或工具限制，不调用非官方账单/额度接口，不伪造或抓取官方登录凭据。
- CodeBuddy 官方会按当前版本、套餐和账号策略调整命令行参数、ACP 行为、模型目录、积分系数、免费额度和限额规则；**一切以 CodeBuddy 官方文档、实际 CLI 行为和账号条款为准**。升级 CodeBuddy CLI 后，先按官方文档核对启动参数、ACP 方法、模型字段和用量字段，再重新跑测试和真实探测；发现与本文不一致时以官方行为和实际探测为准，并同步修订插件。
- CLI、IDE 和插件共享同一账号资源配额；在线路里使用时仍会消耗账号积分，频次和自动化调用请遵守官方使用条款和额度规则。不要承诺未经官方接口提供的剩余额度、准确账单或风控结果。
- 尊重官方本地数据：只读需要的字段，不把会话内容、账号标识、本机路径或凭据写入仓库；接入前备份运行数据，测试用隔离数据。

## 我要的效果

- 设置页新增内置线路「CodeBuddy · 本机订阅」，不需要填 Key。模型清单由本机 CodeBuddy ACP 会话探测得到，并缓存到本地数据目录（不入库、不进 Git）。
- **「获取模型」弹窗勾选**：拉取仅作预览，不提前改动运行时模型表或磁盘缓存；用户可在弹窗中按需勾选要启用的模型（支持保存空列表 `[]`，与未保存时的默认目录区分），弹窗内显示积分花费系数（日间模式使用浅色弹窗和高对比琥珀色徽标）。已勾选模型保留自定义键并刷新元信息，新增模型键冲突时自动分配唯一键。
- 每个基础模型在模型列表和选择器里只占 **一项**（默认方案，见下文 Effort 适配说明），每个模型支持哪些档位保存在 `thought_levels` 字段里，`/api/models` 同时返回 `reasoning_efforts`。
- ACP 目录返回的积分花费系数（如 `x0.29 credits` 归一为 `0.29x`）保存在模型的 `credits` 字段里，随 `/api/models` 和线路注册表下发。模型选择器显示为 `Hy4 · 0.29x · CodeBuddy · 本机订阅`，哨兵主模型与备援模型下拉列表也显示系数。
- 设置页提供 **「CodeBuddy ACP 提示词模式」开关（`codebuddy_strip_prompt`）**：
  - **默认关闭 = 标准官方模式（推荐）**：保留官方系统提示词与工具声明，通过 `--append-system-prompt` 追加陪伴约束，权限层显式拦截危险工具，带图回合仅允许 `ViewImage` 读取 CLI 中继图片目录（支持 `GLM-5.3` 等 `relay` 模型看图）。
  - **勾选开启 = 精简去壳模式**：使用 `--tools ""` 和自定义 `--agent`，显式拒绝全部 92 项内置工具，遇到任何工具事件或权限请求即中止；可节省输入 token，但依赖 `ViewImage` 中继看图的模型（如 `GLM-5.3`、`GLM-5.2`、`DeepSeek-V4-Pro` 等）在该模式下无法看图。
  - 保存后下一轮对话按完整启动命令指纹（`profile_hash`）自动热切换 ACP 工作进程，无需重启服务。
- 私聊、群聊、QQ 等已有聊天入口都能用 CodeBuddy 模型，支持流式文字、思考内容（独立记入 `reasoning_content`）、原生图片输入和 token 用量统计。
- 哨兵线路下拉列出 CodeBuddy 的视觉模型；哨兵默认走 `low` 档，模型不支持低档时取它支持的最低档位。文本哨兵和图片哨兵都能用，图片以内联 base64 发给 ACP。

## 思考强度（Effort）两种适配方式

CodeBuddy ACP 协议将 `model` 与 `thought_level`（如 `low` / `medium` / `high` / `xhigh` / `max`）分开传输；不同模型支持的档位列表不同，可通过 `probe_catalog()` 返回的 `efforts` 字段动态获取。

### 默认档位行为
当 `thought_level` 留空（对应 UI 中的「模型默认 / `default`」）时，适配器不会发送 `session/set_config_option("thought_level", ...)`，直接沿用 CodeBuddy CLI / 服务端对该模型的默认思考档位（单档模型如 `hy4std` 为 `high`，多档模型由服务端决定）。

### 下游接入二选一（按目标 AionsHome 版本决定）

#### 方案 A：独立 Effort 选择器（本插件默认，推荐）
- **模型列表**：每个基础模型只注册 1 条，并附带 `thought_levels` 列表。
- **UI 适配**：在角色/会话设置页，仅当当前选中模型为 `codebuddy_cli` 且 `reasoning_efforts` 非空时，动态显示思考档位下拉框（`模型默认` + 该模型实际支持的档位），按 `(actor, model)` 保存（如 `aion_efforts` / `connor_efforts`）。
- **调用方式**：调用 `stream(prompt, model, ..., thought_level=selected_effort)`（选「模型默认」时传 `""`）。
- **优缺点**：模型下拉列表干净不膨胀；需要宿主项目增加一个小型 UI 控件和配置字段。

#### 方案 B：按档位拆分模型项（兼容上游 AionsHome 的 AGY 方式）
- **适用场景**：宿主项目不想修改前端角色页，也不想维护独立的 effort 配置字段。
- **模型列表**：在目录层把每个模型按 `efforts` 展开为多条（例如 `CodeBuddy · GLM-5.3 (Low)` → `glm-5.3@low`、`CodeBuddy · GLM-5.3 (High)` → `glm-5.3@high`；建议使用 **`@`** 而非 `-` 作为分隔符，避免与 `minimax-m4-highspeed` 等自带连字符的模型 ID 冲突）。
- **调用方式**：在调用入口把 `model` 按 `@` 拆成 `(base_model, thought_level)` 后再传给 `stream(...)`；不带 `@` 时传 `thought_level=""` 使用模型默认。
- **优缺点**：零前端改动、与上游 AGY 模型选择器体验完全一致；代价是模型列表条目数会乘以各模型档位数。

## 陪伴隔离与权限边界（重要，CodeBuddy 2.191.3 实测）

这是给陪伴聊天用的线路，不能把整个 Coding Agent 的执行能力带进来。升级 CodeBuddy CLI 后请务必重新跑实测探针：

1. **必须使用 `--setting-sources none`（不要传空字符串 `""`）**：
   - 在 CodeBuddy `2.191.3` 中，空字符串 `--setting-sources ""` 会回落到默认设置来源，从而加载用户本地的 `trustedDirectories` 和插件；必须使用 **`--setting-sources none`** 才能真正禁用用户、项目和本地设置来源。
2. **不要依赖裸 `"*"` 拒绝规则**：
   - 在 CodeBuddy `2.191.3` 中，`permissions.deny: ["*"]` 的裸 `"*"` **匹配不到内置工具名**（如 `Read` / `ViewImage`），叠加 `dontAsk` 自动放行受信任目录只读操作时，`Read` 会实际执行。
   - 必须**显式列出内置工具名**（当前版本枚举共 92 项，见 `codebuddy_cli.py`）：
     - 文本回合与精简模式：`Read(**)`、`Bash(**)` 以及其余 90 个内置工具名（含 `ViewImage`、`SendMessage`、`Glob`、`Grep` 等），无 `allow` 项。
     - **标准模式 + 图片回合（`allow_view_image=True`）**：因为 `ViewImage` 继承 `Read` 拒绝规则，改用 `Read(<cwd>/**)`、`ViewImage(<cwd>/**)`、`Bash(**)` + 其余工具名拒绝，**仅放行** `ViewImage(<CLI home>/blobs/**)`（默认 `~/.codebuddy/blobs`，若设了 `CODEBUDDY_CONFIG_DIR` 则使用该目录下的 `blobs`）。
     - 注：不要把 `tools` 设成空数组 `[]` 放在 `--agents` 里（旧版会被视为全量默认工具）；精简去壳模式使用顶层 **`--tools ""`** 且 `--agents` 省略 `tools` 字段，实测模型请求工具列表为空 `[]`（不再需要历史上的 `SendMessage` 白名单）。
3. **为什么要区分标准官方模式与精简去壳模式**：
   - **`relay` 看图模型兼容**：CodeBuddy `2.191.3` 内部将 `glm-5.1`、`glm-5.2`、`glm-5.3`、`hy3`、`hy4`、`deepseek-v4-flash`、`deepseek-v4-pro` 标为 `relay` 模式（例外：`glm-5.3-flash`、`glm-5.3-flashx`、`hy4-dev` 走 `direct`）。对 `relay` 模型发送图片时，CLI 会把图存进 `blobs/` 并向用户消息注入 `Use the ViewImage tool...`。如果使用 `--tools ""` 强行去壳，模型既没有 `ViewImage` 又被提示调用工具，会导致思考链漏进正文、甚至不吐最终回复。
   - **更贴近官方客户端特征**：标准官方模式保留官方系统提示词与工具声明，用权限层拦截并允许被拒绝的工具尝试在返回拒绝后自然接回正文。
   - **不建议再加“保留工具但去掉官方提示词”的第三档**：既削弱防风控特征，又去掉了 `# Tool usage policy` 约束，反而更容易误调工具。
4. **ACP 运行时兜底与已知边界**：
   - `session/request_permission` 在两种模式下都一律回复 `cancelled` 并立即中止。
   - **精简模式（`strict_companion=True`）**：收到任何 `tool_call` 或 `tool_call_update` 立即中止。
   - **标准模式（`strict_companion=False`）**：允许被权限层拒绝（`failed`）的工具尝试继续回复；任何未授权工具出现 `completed` 或其他非预期状态立即中止。图片回合按 `toolCallId` 校验并绑定 `image_path`（无状态变更立即撤销旧验证、工具名晚到补验缓存）。
   - **残余边界（如实告知）**：CLI 的文件权限规则按**路径字符串**匹配，且 ACP `session/update` 通知是非阻塞的，因此客户端真实路径校验与 CLI 实际读取之间仍有竞态。不要把这些隔离参数当成绝对沙箱；面向不可信访客的入口（如会客室）应固定保持标准模式 + 全部 92 项工具显式拒绝，绝不放行 `ViewImage`。

## 隐私与模型优化（重要）

1. **为什么光在 IDE 里关开关还不够**：
   - 根据《腾讯云 WorkBuddy Code 隐私保护声明》（2026-12-17 版，第 2.6.3 条），使用默认模型时，对话输入/输出默认可能经过脱敏加密后用于“优化模型”，关闭入口位于 **「WorkBuddy Code IDE → 设置 → 通用偏好 → 体验优化计划」**（PC 端 WorkBuddy 则是 **「设置 → 通用 → 体验优化计划」**）。
   - 核查本机 CodeBuddy CLI `2.191.3` 源码确认：IDE 开关会把 `"enableModelOptimization": {"enabled": false}` 写入 `~/.codebuddy/settings.json`；**非企业账号未读到该字段时默认视为开启（`true`）**。
   - 由于本插件为了隔离本地插件与 `trustedDirectories` 传入了 `--setting-sources none`，CLI 会**忽略 `~/.codebuddy/settings.json`**！
2. **本插件已做的防护**：
   - `codebuddy_cli.py` 已在每次启动的内联 `--settings` JSON 中显式写入 **`"enableModelOptimization": {"enabled": false}`**（标准模式和精简模式均生效），不受 `--setting-sources none` 影响。
   - 同时传入环境变量：`DISABLE_TELEMETRY=1`（一并禁用 Galileo 上报）、`DISABLE_ERROR_REPORTING=1`、`DISABLE_AUTOUPDATER=1`、`CODEBUDDY_DISABLE_AUTO_MEMORY=1`、`CODEBUDDY_DISABLE_PARENT_MEMORY=1`、`CODEBUDDY_DISABLE_SHELL_SNAPSHOT=1`、`CODEBUDDY_DISABLE_CRON=1`、`CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS=1`，以及 `--no-session-persistence`（本地不落盘会话）。
3. **建议用户侧同时操作**：
   - 在 **WorkBuddy Code IDE**（或插件）里手动关闭 **「设置 → 通用偏好 → 体验优化计划」**；若同时使用 PC 端 **WorkBuddy**，一并关闭 **「设置 → 通用 → 体验优化计划」**。
   - *注：服务端最终如何处理数据仍以腾讯官方最新隐私政策与服务条款为准，插件侧只负责不通过 CLI 主动开启优化或上报遥测。*

## 记忆总结脱敏建议（可选，本模块不含补丁）

> 本工具包**不修改**宿主项目的 `memory.py`；以下仅为使用建议，按需自行决定是否采纳。

如果你在 AionsHome 中同时启用了**向量记忆自动/手动总结**和 **CodeBuddy / Vertex / 严审 Custom API** 线路：
- 一旦某次亲密或成人向互动被原样写进记忆库（含露骨词或敏感关键词），之后**每次普通聊天**只要召回到这条记忆，都会被反复塞进上下文发给这些平台，容易误触内容风控甚至影响账号安全。
- **推荐做法（源头留白，不靠机械关键词屏蔽）**：在宿主项目的记忆总结 Prompt 里加一条规则，例如：
  > 安全与措辞脱敏：涉及亲密或成人向敏感互动时，严禁在记忆正文、`keywords` 或 `discard_summary` 中写入露骨词汇、身体部位细节或具体生理动作；若确有情感或关系进展值得保留，一律改用含蓄、中性的情感概括（如“当晚相处亲密、关系进一步拉近”），不要原样摘抄露骨原话。
- 情绪氛围和关系进展依然能完整保留，同时避免敏感词随记忆召回反复外发。

## 模型目录、花费系数与额度（注意事项）

- 模型目录从 ACP `session/new` 返回的 `models.availableModels`（或 `configOptions` 的 model 选项）读取名称、`supportsImages`、`effortOptions` 和 `_meta.credits`；`credits` 只按官方实际返回解析，缺失时留空，不要写死模型系数表。
- 同名模型显示名要友好区分，例如 Hy4 系列显示为 `Hy4`、`Hy4 Flash Free`、`Hy4 Flash`，不要机械拼接原始模型 ID 造成重复文案；无法友好区分的才附加 `[模型ID]`。
- 当前官方 ACP 的模型目录只给单一 `credits` 系数，没有峰谷分时价字段；界面只显示紧凑的 `0.29x`。不要编造官方未返回的价格。
- 当前版本官方 CLI/ACP 不提供可靠的账户剩余积分、月额度或账单周期查询接口；界面不要伪造准确余额。

## ACP 生命周期与进程轮转

- `--no-session-persistence` **不是每条消息新起一个进程**。常驻一个 `codebuddy --acp` 工作进程，每轮聊天/哨兵在这个进程里 `session/new` 完成本轮后不落盘；下一轮继续复用。
- 工作进程默认空闲 30 分钟关闭、累计 60 轮或存活满 4 小时轮转；`profile_hash` 对**完整启动命令 JSON** 计算哈希，切换标准/精简模式、切换文本/图片权限或改动参数都会自动更换工作进程。
- 哨兵与聊天共用同一个常驻工作进程和优先队列（前台聊天优先，后台任务完成后短暂冷却）；哨兵轮次也计入轮转。

## 包里的代码怎么接

- `aion-chat/codebuddy_cli.py`：查找并解析 `codebuddy` 启动命令（兼容 `.cmd` 包装器和通过 Node 启动），构造标准/精简两种 ACP 启动参数、`enableModelOptimization: {"enabled": false}`、92 项显式工具规则、`blob_dir()` / `is_relayed_image_path()`，准备隔离工作目录，探测模型目录并做限频缓存。
- `aion-chat/codebuddy_acp.py`：常驻 ACP 工作进程与优先队列，按完整命令指纹轮转，支持 `strip_prompt` / `strict_companion` 双模式、`ViewImage` `toolCallId -> image_path` 校验状态机、取消意外权限请求、流式读取文字/思考内容/`usage_update`、原生与内联图片、超时与空闲回收。
- `aion-chat/test_codebuddy_cli.py`：覆盖目录解析、模型勾选预览不污染缓存、子集与空列表保存、标准/精简双模式参数、`enableModelOptimization`、92 项拒绝规则、图片路径逃逸/无状态变更/工具名晚到校验、工作进程轮换、设置往返与转发（28 项测试）。
- `integration.patch`：早期基准版本（参考 `b853717`）对既有文件的完整接线差异，**只作对照，不要盲目套用**。
- `updates-2026-12-22.patch`：最新增量接线差异（不含 `memory.py`），演示如何接上 `codebuddy_strip_prompt` 开关、`config.is_codebuddy_strip_prompt_enabled()`、`ai_providers.call_codebuddy_acp` 透传、设置页卡片以及模型选择弹窗日间样式与积分徽标修复。

## 交付前请实际试

- 跑 Python 单测（`test_codebuddy_cli.py`）和相关 JS 设置/选择器测试（`test_model_picker.js`、`test_settings_startup.js`、`test_model_transport_settings_ui.js`、`test_characters_ui.js`）。
- 用真实 CodeBuddy 登录态至少验证：
  - ACP 目录探测与「获取模型」弹窗勾选（取消不污染运行时/磁盘）；
  - `MiniMax-M4` 等文本模型多轮对话及诱导调用 `Read` / `Bash` / `SendMessage`，确认权限层拦截且不执行、能自然接回正文；
  - `GLM-5.3` 等 `relay` 看图模型在标准模式下通过 `ViewImage` 读取中继图片，确认识别准确且思考内容未漏进正文；
  - 切换到精简去壳模式后，确认遇到工具事件立即中止且工作进程自动轮换；
  - 取消后恢复与 `usage_update` 统计正常。
- 在隔离实例（不同端口、复制数据快照、关闭后台服务）里验收设置页、日间/夜间弹窗样式、角色思考强度保存及真实聊天，再考虑并入日用。
