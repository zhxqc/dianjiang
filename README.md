# 点将台 · dianjiang

用一张飞书多维表格协调多台电脑上的 GUI IDE。每个项目、工具和节点由本机 YAML 定义，每条任务单独指定执行者和审核者。审核者留空时，你可以在 IDE 内置浏览器中验收，再回到控制台通过或打回。

Dianjiang is a local, configuration-driven scheduler for GUI IDEs on Windows and macOS. It connects a shared Feishu Bitable to one Streamable HTTP MCP endpoint, isolated Git worktrees and a build-free dashboard.

```mermaid
flowchart LR
  F[飞书多维表格] <-->|本机 CLI 或 OpenAPI| B
  subgraph N[本机 127.0.0.1 · 单进程 Uvicorn]
    B[飞书适配器] <--> H[Hub]
    O[调度轮询] --> H
    H --> P[统一派发与流转规则]
    H --> L[本机认领校验与重试计数]
    H --> G[Git 工作树与端口]
    H --> W[唤醒适配器]
    H <--> M["/mcp"]
    H <--> A["/api/*"]
    U["/ 本地控制台"] <--> A
  end
  W -->|仅 DJ_SYNC| I[本机 GUI IDE]
  I <-->|结构化数据| M
  F <--> R[其他节点的本地中台]
```

[架构、状态流转与故障恢复](docs/architecture.md) · [维护规则](AGENTS.md) · [助手使用说明](skills/dianjiang/SKILL.md)

## 一键启动

准备 Git 和 Python 3.11+，也可用 uv 管理 Python。首次安装依赖需要联网。同一份配置一次只运行一个实例，换端口也不能重复启动。

- Windows 双击 [start_windows.bat](scripts/start_windows.bat)。没有 uv 时需能在终端执行 `python`。
- macOS 双击 [start_macos.command](scripts/start_macos.command)。如果解压导致执行权限丢失，先在仓库根目录执行 `chmod +x scripts/start_macos.command`。没有 uv 时需可用的 `python3`。
- 脚本在仓库根目录创建 `.venv` 并安装核心包。浏览器自动打开 [本地控制台](http://127.0.0.1:8765/)。按 Ctrl+C 退出。首次运行会从 [示例](dianjiang.example.yaml) 生成 `dianjiang.yaml`，调度暂停，所有工位默认 Dry-Run。

也可以在仓库根目录手动安装。Windows PowerShell 用 uv 的命令如下。

```powershell
uv venv --python 3.11
uv pip install -e ".[dev,cdp,windows]"
.\.venv\Scripts\dianjiang.exe
```

不用 uv 时，在干净的仓库内执行以下命令。macOS 将 `python` 换成 `python3`，将 `.venv\Scripts\` 换成 `.venv/bin/`，去掉 `windows` 可选项。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,cdp,windows]"
.\.venv\Scripts\dianjiang.exe --port 8765 --config dianjiang.yaml
```

`--no-browser` 可关闭自动打开浏览器。只有 CDP 需要 `cdp`，Windows 原生唤醒需要 `windows`，macOS 原生唤醒使用系统的 osascript。开发工具在 `dev` 中。已安装核心包后可单独补装这些 extras。

## 首次接入

打开控制台，只需两步。默认保持暂停和模拟模式。

1. **飞书看板**。向导验证本机飞书 CLI 的用户身份。点击「一键创建中文任务表」自动配置 15 列和两个视图，地址和映射自动保存。已有英文表可以继续使用，或点「新建中文精简表」切换到独立的新表，旧表内容不迁移、不删除。也可在连接设置中粘贴已有表的链接，自动识别布局或指定中文、英文。未安装官方 CLI 时可使用应用凭证，或先安装 `npm install -g @larksuite/cli`，运行 `lark-cli config init --new` 完成应用配置后重新启动控制台。
2. **本机工具与项目**。默认勾选已发现的 IDE，多路径按配置是否有效、是否已接入、文件存在和修改时间推荐，同条件优先官方路径。可改选路径或取消勾选。点击「一键接入已选 IDE」备份并写入 MCP 和全局技能。重载 IDE 后生效。扫描默认工作区下 3 层，可更换目录或改为 1–3 层。扫描跳过依赖目录、隐藏目录、fork-repo 和目录链接。勾选需要的仓库，点「一键导入选中项目」，将识别出的路径、主分支和工作树根目录保存，并为中文看板追加项目和工具选项。

也可以先勾选仓库，直接点「接入 IDE 并导入项目」合并完成第二步。配置完成后直接进入日常总览。右上角的 **Dry-Run 试跑** 可随时检查真实读表、Git、MCP 六个工具与模拟派发。试跑不会新建任务或操作窗口。接入向导可从「配置与体检」重新打开，项目也能从该页扫描。重新扫描不会导入任何项目。

### 权限与应用凭证

|操作|用户身份所需权限|
|---|---|
|日常|base:field:read、base:record:read、base:record:create、base:record:update|
|新建|日常加 base:app:create、base:table:read、base:table:create、base:table:update、base:table:delete、base:view:read、base:view:write_only、base:field:update|
|绑定并补列|日常加 base:block:read、base:field:create。知识库链接再加 wiki:node:retrieve|
|已绑定表补列|日常加 base:field:create，补状态或同步选项需 base:field:update，重设视图需 base:view:read、base:view:write_only|

上表按官方 lark-cli 1.0.82 的快捷命令整理。[+base-create](https://github.com/larksuite/cli/blob/v1.0.82/shortcuts/base/base_create.go) 在新 Base 中建好自定义表后移除自带的空白表。绑定或补齐已有表不会删除表或列。应用开通范围、用户授权和目标表的编辑权限须同时满足。

没有 CLI 时选择 `app_credentials`，在配置文件同目录的 [.env](.env.example) 只填 FEISHU_APP_ID 和 FEISHU_APP_SECRET，再点重新检测。给[自建应用](https://open.feishu.cn/app)开通相应的建多维表格、建数据表、读写记录及读取和创建字段权限，绑定已有表时授予应用编辑权限，粘贴含 table 参数的 /base/ 链接。HTTP 模式保留自带空表。旧版四项环境变量配置继续可用，系统环境优先。不要提交密钥、个人配置或 IDE 备份。

### 字段与高级设置

[字段映射](src/dianjiang/boards/schema.py)由 `feishu.field_mapping` 保存，空映射沿用旧版 18 列及 `feishu.fields` 别名。创建中文表时首列为任务标题，默认打开「日常任务（精简）」。该视图仅显示前 8 列，「全部字段（运维）」展示全部 15 列。飞书自带的视图保持原样。视图配置中断后，从连接设置点「补齐字段与视图」重试。

- 日常列依次为任务标题、状态、所属项目、执行工具、验收人、需求与验收、执行汇报、审核意见。验收人留空表示人工验收。
- 系统列依次为任务编号、工作流会话、独占桌面、前置依赖、工作分支、执行机器、重试次数。
- 七种状态为待开始（TODO）、待执行（READY）、执行中（IN_PROGRESS）、待验收（IN_REVIEW）、已打回（REJECTED）、已完成（DONE）、已阻塞（BLOCKED）。待开始不派发，MCP 登记直接进入待执行。兼容旧六状态英文表，在连接设置可主动补充 TODO。
- 需求与验收使用多行文本，MCP 分开传入时以「【验收标准】」分隔。工作流会话留空时创建独立工作树，填写会话名则复用并续接，前缀 `新建:` 可在同组新开对话。执行机器派发前可指定，认领后回读状态和实际节点校验。多机认领为乐观校验，无法保证数据库级互斥。
- 手工录入任务无需填写隐藏的编号，默认取记录 ID 并在认领时回填。视图或下拉选项暂时无法同步时，本地配置保留，可在连接设置重试。

## IDE 配置位置

向导扫描命令、应用和已有配置。同时同步 [SKILL.md](skills/dianjiang/SKILL.md) 到 Codex 的 `$CODEX_HOME/skills/dianjiang/`、Grok Build (原 Cursor) 的 `~/.cursor/skills/dianjiang/` 与 `~/.grok/skills/dianjiang/`、DeepSeek Harness 的 `~/.dsh/skills/dianjiang/` 与 `~/.agents/skills/dianjiang/` 和 [Antigravity](https://antigravity.google/docs/skills/) 的 `~/.gemini/config/skills/dianjiang/`。仅写入已选路径的 dianjiang 服务，首次写入已有文件时保留唯一的 `.bak`，内容一致时跳过写盘。后续确有变更且原文不同，会额外保存按内容摘要命名的 `.rollback-…` 供撤销。没有文件时新建。JSON 合并时重新排版，预览只展示新增条目，避免展示其他服务的私有信息。发现配置损坏、同名冲突、链接路径或预览后变化会停止。「一键回滚」还原最近一批改动，新建文件仅在内容未变时移除。备份和用户改过的文件不会被覆盖。回滚不删除项目、飞书记录或选项。以下内容供手工核对。

- DeepSeek Harness 优先使用 `~/.dsh/profiles/desktop/cordis.patch.yml`，兼容 `~/.dsh/cordis.patch.yml`。在顶层补丁数组追加 `@deepseek-ai/dsh-mcp-client` 的 streamable-http 服务，不改 cordis.yml。支持 `DSH_HOME` 和 `DSH_AGENTS_HOME`。
- Grok Build 兼容已有 `~/.grok/mcp.json` 和旧的 `cursor`、`Cursor`、`grok_build` 工具名。接入 IDE 或导入项目时，中文任务表追加新的展示名和项目选项，保留旧选项。旧表已有的静态单选列也会同步，文本列保持原样。原 [Cursor](https://cursor.com/guides/coding-agent-mcp) 的 `~/.cursor/mcp.json` 使用 `{"mcpServers":{"dianjiang":{"url":"http://127.0.0.1:8765/mcp"}}}`。
- [Antigravity](https://antigravity.google/docs/mcp/) 优先检测 `~/.gemini/config/mcp_config.json`，也列出 `~/.gemini/antigravity-ide/` 和 `~/.gemini/antigravity/` 下已有的同名配置，多份并存时请通过客户端 MCP 管理页面核对当前文件，使用 `{"mcpServers":{"dianjiang":{"serverUrl":"http://127.0.0.1:8765/mcp"}}}`。
- [Codex](https://developers.openai.com/resources/docs-mcp) 在 `$CODEX_HOME/config.toml`（默认 `~/.codex/config.toml`） 加入以下两行。

```toml
[mcp_servers.dianjiang]
url = "http://127.0.0.1:8765/mcp"
```

重新加载客户端，确认出现六个工具。批量接入已安装技能。手动配置时可自行加载 [SKILL.md](skills/dianjiang/SKILL.md)。先调用 `get_roster` 核对身份。`DJ_SYNC` 是通知信号，任务文本、历史、反馈都经 MCP 返回。测试通知没有待认领编号，无需执行任何任务。

|工具|职责|
|---|---|
|get_roster|查看本节点能力、禁区、用量、当前会话和 pending 任务|
|register_task|由用户指定执行者和可选审核者，登记 READY 任务|
|list_tasks|同步后按工具、项目筛选|
|claim_task|执行者认领 READY，或指定审核者认领 IN_REVIEW，取得路径、端口和交接资料|
|submit_result|执行者提交摘要，检查工作树，进入 IN_REVIEW|
|review_task|已认领审核的工具通过或打回。人工验收请在任务速览操作|

通过 `list_tasks` 获取 `decisions[task_id]` 的 `code`、`why` 和 `revision`。认领时带上这个版本，提交或审核时改用 `claim_task` 返回的新版本。旧客户端仍能调用原来的六个工具，服务端始终检查本机认领。人工验收按钮会携带用户看到的版本，避免误批刷新前的结果。

## 调度与运行边界

- 流程为 `TODO → READY → IN_PROGRESS → IN_REVIEW → DONE`。打回后 `REJECTED → READY`，打回次数大于 `max_retries` 即 `BLOCKED`，等待人工排查。人工审核可以在任务速览通过或打回。暂停使旧扫描失效，正在执行的单次外部操作可能完成。手动同步和 MCP 仍可用。**工位模拟模式只跳过 IDE 操作**，启动调度仍会处理打回、阻塞及配置的工作树清理。只想验证连通性时，请用「Dry-Run 试跑」。
- 工位每日配额按本机日期统计成功认领的执行和审核次数。同一任务版本及唤醒模式的重复通知默认冷却 180 秒。真实通知会至少预留 30 秒供认领。已忙工具、同一工作树及本节点第二个独占任务会等待。待验收期间，同一工作树暂停接新任务，其他工作树可以继续并行。任务速览和 MCP 共用同一套决策原因，支持识别循环依赖。
- 工作树和端口按项目及会话键复用。新会话默认从项目主分支建 `dj/<session_key>`。端口仅检测和分配，开发服务器由 IDE 在该工作树内启动。`continue` 优先复用活跃会话，切走后尝试按 CDP 标签恢复，否则新开。认领总会附带同会话摘要、上次反馈、Git 日志及变更列表，不会恢复未记录的聊天内容。
- 默认保留工作树。提交前检测脏状态，`require_clean_commit` 可要求先提交。跨机交接需配好 origin，执行端启用 `auto_push_on_submit`，审核端启用 `auto_fetch_on_review`，建议同时要求干净提交。仅允许快进，不强推。`cleanup_worktree` 或手工清理仅移除无未完成任务的干净托管副本，保留分支，检查到忽略文件、隐藏索引标记、工作树来源变化时会保留副本。换表后不能接管旧表的同名工作树。
- 只有模拟模式不会操作窗口。总览工位下拉框切换后立即生效并保存。切换前请暂停调度，避免真实派发。真实唤醒前核对本机窗口、输入框、快捷键和新建对话动作。CDP 限本机 IDE 调试端口，选择器为示例，需按实际版本调整。Windows UIA 和 macOS 辅助功能会切换前台，先在空白测试窗口核实。不要向公网开放 IDE 调试端口。
- 飞书是任务来源。认领、提交、验收和重排使用写前比对及写后回读，遇到冲突或超时请先同步核实。`.dianjiang/` 保存接入回滚清单、试跑报告、端口绑定、配额、审核占用与本机重试等本机状态。控制台与 MCP 仅绑定回环地址，面向可信本机用户，工具名是协作标识，不能代替身份认证。不要反向代理到公网。配置编辑器读取原始 YAML，建议始终保留环境变量引用。保存高级设置仅更新本地配置，需同步飞书下拉选项时，在接入向导的「绑定已有表 · 连接设置」中操作。

飞书接口参考 [自建应用鉴权](https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal)、[列出字段](https://open.feishu.cn/document/server-docs/docs/bitable-v1/app-table-field/list)、[列出记录](https://open.feishu.cn/document/server-docs/docs/bitable-v1/app-table-record/list)、[更新记录](https://open.feishu.cn/document/server-docs/docs/bitable-v1/app-table-record/update)。

## 开发与验证

安装 `.[dev]` 后在虚拟环境中执行 `python -m pytest`、`ruff check .` 和 `ruff format --check .`。测试使用 HTTP 模拟响应、内存看板、临时 Git 仓库与本地裸远端，无需飞书凭据，也不操作真实 IDE。静态文件在 `src/dianjiang/web/`，修改后刷新即可。有 Node.js 时可运行 `node --test tests/cdp_control.test.cjs`，单独验证 CDP 的聊天框识别、草稿和焦点保护。启动点将台无需 Node.js。项目采用 [MIT 许可](LICENSE)。

发布前用 `uv build` 构建源码包与 wheel，在独立虚拟环境安装 wheel 后，用该环境的解释器运行 `python -I scripts/smoke_installed.py`。脚本只使用临时配置和回环端口，检查静态文件、MCP 握手、实例互斥及正常关停。

### 打开工作树和切换任务表

「工作树隔间」按项目折叠，默认展开有改动或执行、验收中的项目。全部空闲时展开第一个。选择本机应用后点「用 IDE 打开」，或点「打开文件夹」。服务会重新核对 Git 登记目录。真实派发默认先创建或复用工作树，再通过探测到的启动程序打开目录，最后发送暗号。Dry-Run 仅记录计划。可在工具配置写入 `launch_command` 绝对路径（Windows 用 .exe，macOS 支持 .app），或设 `open_worktree_on_wake: false` 关闭。Codex CLI 使用 `codex app <目录>`。DeepSeek Harness 桌面端的目录参数尚未验证，默认只接入 MCP 和技能，确认支持后可手动指定启动路径。

「配置与体检」可重新进入向导，新建中文表或绑定另一张表。确认「重置本地飞书绑定」会暂停调度、清空本地表地址和旧表的任务缓存，保留授权配置、工具、项目、工作树和接入备份。重置不调用飞书接口，不删除云端表格。

### Windows 测试唤醒

在总览选择 Windows 窗口唤醒，打开一个空白聊天，保持「本次测试自动回车」未勾选，再点「测试唤醒（仅填入不回车）」。测试不依赖飞书或创建工作树。确认输入框出现 `DJ_SYNC` 后手动清除。日常调度是否回车由工位设置的 `auto_submit` 控制，默认开启。Windows 窗口模式会切换前台。聊天框名称由 UIA 可访问性属性识别，可在工位设置指定名称片段。识别结果不唯一、已有草稿或焦点变化时会停止操作。CDP 模式也会检查空白输入框和回车前的暗号。

工位设置中的聚焦和新建快捷键按 pywinauto 语法填写，例如 `^l` 表示 Ctrl+L。Codex 桌面端使用 Ctrl+N。[Antigravity 官方快捷键表](https://antigravity.google/docs/cheatsheet/)列出 Ctrl+L 聚焦、Ctrl+N 新建。Grok Build 默认 Ctrl+I 打开聊天，Ctrl+Shift+L 新建。请核对自定义按键。未指定新建快捷键时，Windows 会查找唯一的新聊天按钮。纯文本剪贴板会在粘贴后还原，遇图片、文件或富文本则直接键入 Unicode，保留原剪贴板。诊断仅在本机展示可见窗口标题，请留意截图隐私。

使用 CDP 时，请按工位折叠区说明给桌面快捷方式副本追加本机端口参数。完全退出后从副本启动，核对页面标题、输入框选择器和端口。部分客户端可能不接受该参数，此时可使用 Windows 窗口唤醒。
