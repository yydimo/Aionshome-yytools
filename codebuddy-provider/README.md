# 给 Coding Agent 的任务：给 AionsHome（YY）接入 CodeBuddy CLI（ACP）本机线路

请在我自己的 AionsHome 仓库里实现这个功能。先检查当前版本、项目约定、模型注册表和私聊／群聊调用链，再参考包里的代码接进去。优先复用已有的线路管理、模型选择器、角色设置、哨兵和聊天分发结构，不要另起一套框架。

前置条件：本机已安装 CodeBuddy Code CLI（`codebuddy` 命令可用）并完成**官方登录**。线路通过本机 `codebuddy --acp` 复用登录态，不保存账号密码、Token 或 API Key，不读取或抓取浏览器登录态。

## 官方规则优先（开始前先确认）

- 本插件只通过 CodeBuddy 官方 CLI 和官方 ACP 接口调用模型；不绕过鉴权、配额、计费、权限或工具限制，不调用非官方账单/额度接口，不伪造或抓取官方登录凭据。
- CodeBuddy 官方会按当前版本、套餐和账号策略调整命令行参数、ACP 行为、模型目录、积分系数、免费额度和限额规则；**一切以 CodeBuddy 官方文档、实际 CLI 行为和账号条款为准**。升级 CodeBuddy CLI 后，先按官方文档核对启动参数、ACP 方法、模型字段和用量字段，再重新跑测试和真实探测；发现与本文不一致时以官方行为和实际探测为准，并同步修订插件。
- CLI、IDE 和插件共享同一账号资源配额；在线路里使用时仍会消耗账号积分，频次和自动化调用请遵守官方使用条款和额度规则。不要承诺未经官方接口提供的剩余额度、准确账单或风控结果。
- 尊重官方本地数据：只读需要的字段，不把会话内容、账号标识、本机路径或凭据写入仓库；接入前备份运行数据，测试用隔离数据。

## 我要的效果

- 设置页新增内置线路「CodeBuddy · 本机订阅」，不需要填 Key。模型清单由本机 CodeBuddy ACP 会话探测得到，并缓存到本地数据目录（不入库、不进 Git）；之后可手动「获取模型」刷新。
- 每个基础模型在模型列表和选择器里只占 **一项**，不再把思考档位拆成几十个同名模型。每个模型支持哪些档位保存在模型的 `thought_levels` 字段里，`/api/models` 同时返回 `reasoning_efforts`。
- ACP 目录返回的积分花费系数（如 `x0.29 credits` 归一为 `0.29x`）保存在模型的 `credits` 字段里，随 `/api/models` 和线路注册表下发。模型选择器显示为 `Hy4 · 0.29x · CodeBuddy · 本机订阅`，设置页线路模型行显示同款系数徽章（白天模式黑字、夜间不变），哨兵主模型与备援模型下拉列表也显示系数且文字颜色跟随模型名。
- 角色页（Aion / Connor）选中 CodeBuddy 模型后显示「思考强度」下拉，沿用已有的按角色、按原始模型保存方式（`aion_efforts` / `connor_efforts`），下一次回复生效。「模型默认」时不显式传档位，交给 CodeBuddy 自己决定。
- 私聊、群聊、QQ 等已有聊天入口都能用 CodeBuddy 模型，支持流式文字、思考内容（可记入元数据）、原生图片输入和 token 用量统计。
- 哨兵线路下拉列出 CodeBuddy 的视觉模型；哨兵默认走 `low` 档，模型不支持低档时取它支持的最低档位。文本哨兵和图片哨兵都能用，图片以内联 base64 发给 ACP。

## 模型目录、花费系数与额度（注意事项）

- 模型目录从 ACP `session/new` 返回的 `models.availableModels`（或 `configOptions` 的 model 选项）读取名称、`supportsImages`、`effortOptions` 和 `_meta.credits`；`credits` 只按官方实际返回解析，缺失时留空，不要写死模型系数表。
- 同名模型显示名要友好区分，例如 Hy4 系列显示为 `Hy4`、`Hy4 Flash Free`、`Hy4 Flash`，不要机械拼接原始模型 ID 造成重复文案；无法友好区分的才附加 `[模型ID]`。
- 当前官方 ACP 的模型目录只给单一 `credits` 系数，没有峰谷分时价字段；界面只显示紧凑的 `0.29x`，不要把峰谷价全塞进列表。若以后官方 ACP 增加分时字段，列表仍只显示主系数，完整明细放悬停提示或详情卡片；不要编造官方未返回的价格。
- 单轮用量可在 ACP `usage_update` / 会话结果里读取 token 与积分消耗（不同版本字段可能变化，以实际探测为准）；YYH 若需要 24h／今天／7 天消耗，可在自己的调用记录里累计，或只读汇总本机 CodeBuddy 持久化会话中官方记录的每轮 `credit`，并明确标注统计范围（不包含其他设备和未持久化调用）。不要把本机私人会话内容上传或提交。
- 当前版本官方 CLI/ACP 不提供可靠的账户剩余积分、月额度或账单周期查询接口（实测 `quota/status` 可能返回方法不存在；`/cost`、`/stats` 是会话/本地统计）；免费模型的 `quota` 字段只是该模型自身的额度窗口，不等于付费账户月度余额。界面不要伪造准确余额；如要展示估算，必须明确标注为按官方套餐额度与本地已统计消耗估算，并提供可配置的上限和重置周期，或引导用户到官方页面核对。

## ACP 生命周期与进程轮转

- `--no-session-persistence` **不是每条消息新起一个进程**。常驻一个 `codebuddy --acp` 工作进程，每轮聊天/哨兵在这个进程里 `session/new` 完成本轮后不落盘；下一轮继续复用。
- 工作进程默认空闲 30 分钟关闭、累计 60 轮或存活满 4 小时轮转；轮转只换本地进程，不改变账号身份，也不影响上下文。YYH 每轮都自己把角色人设、记忆和近期历史拼进 prompt，不依赖 CodeBuddy 的跨轮 session 记忆。
- 当前 CodeBuddy ACP 未提供可用的 `session/close`（可能返回 Method not found），旧会话对象会留在进程内存，所以保留轮转用于控制内存。实测短对话下子进程基线约 250～350MB、每轮增加几 MB；可按需增加基于子进程 RSS 的内存软上限，但不要把阈值设得过低导致频繁重启。可选：用 `psutil` 读取子进程 RSS，超过软上限在下一轮换进程。
- 哨兵与聊天共用同一个常驻工作进程和优先队列（前台聊天优先，后台任务完成后短暂冷却）；哨兵轮次也计入轮转。不要在每条消息或每次哨兵时另起一个独立进程。

## 陪伴隔离（重要）

这是给陪伴聊天用的线路，不能把整个 Coding Agent 的执行能力带进来：

- 启动 ACP 时禁用用户/项目设置源、MCP、会话落盘、自动记忆、shell 快照、定时任务和后台任务；工作目录固定在项目数据目录下被忽略的子目录（例如 `aion-chat/data/codebuddy-workspace`），不要用源码目录。仅使用官方文档支持的参数/环境变量。
- 自定义主 agent 只能通过 `--agents` 传入。**不要把 `tools` 设成空数组**：当前 CodeBuddy 会把 `tools: []` 当成“使用全部默认工具”。当前做法是最小白名单 `["SendMessage"]`，同时用 `--settings '{"permissions":{"deny":["*"]}}'` 在权限层拒绝所有工具，并在 ACP 会话层发现任何 `tool_call` / `tool_call_update` 或 `session/request_permission` 就立即中止并给取消结果。
- 自定义 agent 的 `prompt` 只负责陪伴约束：按用户设定自然回复，不调用工具、不提及内部工具。角色人设、记忆、历史等仍按项目原来的 `[System Instruction]` / 消息格式拼成 prompt 发送。CodeBuddy 自带的基础系统提示词无法通过官方参数完全关闭，要在说明里如实告知用户。
- 不要把这些隔离参数当成绝对沙箱；CodeBuddy 升级后先核对行为测试。若官方提供更彻底的禁工具方式，优先采用并同步更新测试。

## 包里的代码怎么接

- `aion-chat/codebuddy_cli.py`：查找并解析 `codebuddy` 启动命令（兼容 `.cmd` 包装器和通过 Node 启动），构造 ACP 启动参数与自定义 agent，准备隔离工作目录，探测模型目录（名称、`supportsImages`、`effortOptions`、`credits`），并做限频缓存。
- `aion-chat/codebuddy_acp.py`：常驻 ACP 工作进程与优先队列（前台聊天优先于后台任务，后台完成后有短暂冷却），每轮新建 session，工作进程 60 轮 / 4 小时 / 空闲 30 分钟轮转，按配置选择模型和思考档位，流式读取文字、思考内容与 `usage_update`，支持原生图片、内联图片、取消、超时、空闲回收和轮转。若目标版本的 ACP `usage_update` 字段路径或 `quota` 字段不同，以实际探测为准并更新测试。
- `aion-chat/test_codebuddy_cli.py`：覆盖目录解析、名称精简、单模型多项、角色档位、花费系数、哨兵默认档、ACP 命令隔离、工具拦截、用量解析与转发。
- `integration.patch`：在参考版本（YYH `main` `b853717`）上对既有文件的完整接线差异，**只作对照，不要盲目套用**。请按自己的版本阅读后手工接入，主要改动点：
  - `config.py`：新增模型缓存文件路径与读取／替换函数；`PROVIDER_PROTOCOLS` 与协议别名加入 `codebuddy_cli`；`BUILTIN_PROVIDERS` 增加 `builtin_codebuddy`；模型注册表、内置模型归一化和 provider 输出保留 `thought_levels` 与 `credits` 并允许无 Key 线路；`get_sentinel_config` 为 CodeBuddy 选默认档位并返回所需字段。
  - `ai_providers.py`：新增 `call_codebuddy_acp`（拼 CLI 风格 prompt、收集图片、记录 `reasoning_effort` 与 token 元数据、错误文案）和 `call_codebuddy_sentinel`（文本或内联图片，超时转换为项目可识别的错误）；聊天分发路由到新 provider；聊天空闲超时识别 `codebuddy_cli`。
  - `routes/settings.py`：后台刷新模型目录（无缓存时等待首次刷新）、线路测试／模型拉取接口支持 CodeBuddy 探测，`/api/models` 返回 `credits` 与 `reasoning_efforts`。
  - `codex_reasoning.py`：把按角色+模型保存的档位逻辑从 Codex 扩展到 Codex/CodeBuddy，新增 `supported_codebuddy_efforts` / `supported_cli_efforts`，调用时通过上下文读取当前角色档位。
  - `memory.py`：哨兵调用分派到 `call_codebuddy_sentinel`，传入模型、档位、超时和可选图片。
  - `main.py` / `schedule.py` / `camera.py` / `qq_social/context.py`：退出时关闭常驻进程；后台任务 meta 带较短超时；摄像头状态标签；QQ 可选线路列表。
  - 前端：`static/settings.html` 让内置线路支持 CodeBuddy 刷新、模型行保留 `thought_levels`/`credits`，哨兵下拉包含 `codebuddy_cli` 并提示默认低档，系数徽章白天模式黑字；`static/characters.js` 与 `characters.html` 让思考强度控件对 `codebuddy_cli` 且存在可选档位时显示；`static/model-picker.js` 显示干净的 CodeBuddy 模型简称与花费系数，哨兵主/备援列表也显示系数；刷新相关页面静态资源版本号。
  - 既有测试里凡是调用 `/api/models` 或模型列表、且会触发模型目录后台刷新的用例，需要隔离新线路的 `catalog_due`，避免测试启动真实探测子进程。

## 交付前请实际试

- 跑新增单测和模型列表、线路测试、角色页、模型选择器、哨兵设置页相关测试。
- 用真实 CodeBuddy 登录态至少验证：ACP 目录探测、两轮对话复用进程、原生图片识别、取消后恢复、回复中包含 token 用量。
- 用带文件副作用的指令诱导调用 Bash／Read 等工具，确认被拦截且不产生文件；确认提示词里没有大段工具说明。
- 在隔离实例（不同端口、复制数据快照、关闭后台服务）里检查设置页线路、模型选择、角色思考强度保存及一次真实聊天，再考虑并入日用。
- 告诉我实测了哪些入口、用了哪个模型（免费／付费）、还有哪些要上手机或付费模型确认。
