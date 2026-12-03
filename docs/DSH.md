# 在 DeepSeek Harness 中安装 HCL-MCP

> 1.1.0 支持让 AI Agent 依据中文组网需求选择设备和连线，自动分配画布端口与坐标，并交付 HCL 5.10.4 工程和 SVG。操作示例见 [原生工程生成与校验](NATIVE_PROJECTS.md)。

适用 **HCL-MCP 1.1.0**。验证宿主为 **DeepSeek Harness 0.2.2-rc.5，Windows x64**。

本版本随包提供离线命令知识库，可从 DSH 的 GitHub 插件入口安装。

真实 HCL/Comware 镜像仍需单独联调。本页的“已验证”指 DSH 安装包、实际宿主工具注册、配置模拟任务和生命周期，不表示真实网络实验已经通过。

## 1. 安装或更新

在 DSH 的插件安装入口使用这个固定版本地址：

```text
https://github.com/lockeorion01-stack/HCL-MCP.git#v1.1.0
```

也可使用主分支地址，但安装器可能将它锁定到某个提交，后续需要显式更新：

```text
https://github.com/lockeorion01-stack/HCL-MCP.git
```

如果之前的日志显示 `HCL-MCP.git 0.0.0`，该条目来自没有 DSH 包入口的旧提交。请在实际使用的 profile 中移除或更新旧条目，再安装上面的新版本；不要删除整个 profile 或本地实验数据。

安装包为 **`dsh-hcl-mcp 1.1.0`**，宿主版本要求为 `0.2.2-rc.5`。

如果你之前手动配置过 `serverName: hcl` 的 MCP 客户端，请先停用旧实例，或者给新插件设置不同的 `serverName`，避免重复注册同一工具命名空间。

## 2. 第一次启用会发生什么

插件默认执行以下准备工作：

1. 复用 DSH 官方 MCP 桥接器，启动本包的 Node 启动器。
2. 检查托管 Python 环境是否已经准备好。
3. 首次需要时下载固定版本 uv，校验 SHA-256，再安装 Python 3.12 和 `uv.lock` 中的 Python 依赖。
4. 在用户数据目录初始化独立状态，将演示清单和意图复制到其中；已有同名文件不会被覆盖。
5. 全新的默认状态会登记配置模拟实验 `example-lab`，不执行配置任务。
6. 启动 Python MCP 服务，完成握手并将 25 个工具注册到 DSH。软件实验 profile 和策略仍需单独在本地登记与授权。

不会自动创建/启动 HCL 虚拟机、连接真实设备、生成写操作授权或执行设备配置。安装脚本不依赖 npm `postinstall`，Python 准备发生在插件启用时。

默认位置：

| 内容 | 位置 |
|---|---|
| 实验状态、任务与证据 | `%LOCALAPPDATA%\HclMcp\dsh` |
| 默认演示/清单目录 | `%LOCALAPPDATA%\HclMcp\dsh\labs` |
| uv、Python 与托管环境缓存 | `%LOCALAPPDATA%\HclMcp\runtimes` |

运行时和状态均在已安装 npm 包目录之外。pnpm 包缓存即使只读，也不需要在其中创建 `.venv`。再次启用会核对并复用环境。Python 代码、锁文件或命令知识库变化时会准备新的环境。

首次下载需要网络，耗时取决于 GitHub 与 Python 包源。准备进度写到 stderr 日志，stdout 保持 MCP 协议格式。默认启动预算为 15 分钟，可以在配置中调整。

初次握手或工具发现失败时，插件保持启动中，由官方桥接器最多重试 5 次，退避从 1 秒增加到最多 30 秒。整个启动过程受同一个 `startupTimeoutMs` 预算限制；只有连接成功并完成工具同步才算启用完成。重试耗尽返回 `MCP_STARTUP_FAILED`，总预算耗尽返回 `MCP_STARTUP_TIMEOUT`。卸载插件会取消尚未完成的启动与重连。

## 3. 怎样判断安装真的完成

| 看到的结果 | 说明 |
|---|---|
| pnpm 显示 `dsh-hcl-mcp 1.1.0` | npm 包已安装 |
| `[hcl-mcp] Python runtime ready` | 本次已准备并验证托管 Python 环境；缓存命中时不必再次出现此行 |
| `[hcl-mcp] Starting MCP stdio; core 1.1.0` | 开始启动协议服务 |
| DSH 工具列表出现 `mcp__hcl__hcl_...` | 该命名空间的工具已注册；仍需调用检查结果 |
| 调用 `mcp__hcl__hcl_inspect_environment` 成功 | Python 服务与 DSH 工具调用链可用 |

默认命名空间下应有 25 个工具，其中包括以下入口。

- `mcp__hcl__hcl_search_commands`
- `mcp__hcl__hcl_validate_project_file`
- `mcp__hcl__hcl_list_projects`
- `mcp__hcl__hcl_get_topology`
- `mcp__hcl__hcl_create_plan`
- `mcp__hcl__hcl_execute_plan`
- `mcp__hcl__hcl_get_job`

DSH 资源和 Prompt 的展示还取决于宿主相应服务；本适配器验证的主要入口是上述工具。

确认离线知识库可用时，可以请 Agent 查询“Trunk 放行 VLAN 20 和 30”并返回命令及所在视图。查询步骤见 [使用者指南](../README_USER.md#67-查阅离线命令知识库)。

可以先对 AI 说：

> 请调用 HCL 的环境检查并列出已登记实验，只做查询。区分配置模拟器和真实 HCL，不要执行配置。

再让它查看 `example-lab` 的拓扑和能力并生成配置计划。`example-lab` 是配置模拟器，不能证明真实 OSPF 或数据面已连通。

## 4. 插件配置

普通首次体验可以使用空配置。需要自定义时，修改当前插件实例的配置，而不是整份 DSH profile：

```yaml
serverName: hcl
pythonExecutable: ''
stateDir: ''
runtimeDir: ''
projectRoots: []
autoSetup: true
seedDemo: true
startupTimeoutMs: 900000
toolCallTimeoutMs: 180000
```

| 字段 | 说明 |
|---|---|
| `serverName` | 1–32 位字母、数字、下划线或连字符，默认 `hcl` |
| `pythonExecutable` | 可选，已安装本项目 **1.1.0** 的解释器绝对路径，需自行准备该解释器的依赖 |
| `stateDir` | 状态目录绝对路径，空值使用默认目录 |
| `runtimeDir` | 托管环境缓存绝对路径，空值使用默认目录 |
| `projectRoots` | 新状态的工程授权目录绝对路径列表；启用演示时另包含本地演示目录 |
| `autoSetup` | 是否允许自动准备托管环境与初始化状态 |
| `seedDemo` | 是否复制并登记演示清单；不自动执行演示配置 |
| `startupTimeoutMs` | 首次准备、协议握手和工具发现的预算，1 秒至 30 分钟 |
| `toolCallTimeoutMs` | 单次工具请求的预算；配置提交后仍以 job 状态为准 |

空 `projectRoots` 遇到已有状态时保留原授权范围。有显式目录但与旧状态范围不一致时，会返回 `STATE_ROOTS_MISMATCH`，不会静默扩大权限。请核对设置或选择新的状态目录。

路径不要放进插件安装目录或 pnpm 内容缓存。自定义解释器还需安装真实设备功能所需的 live 依赖；已有源码用户可以先运行原来的 `scripts/bootstrap.ps1`。

## 5. 本地授权与 CLI

插件不会给 AI 增加自我授权工具。真实设备登记、凭据和计划授权继续使用本地 CLI。

在安装该插件的 profile 目录中，可通过包提供的命令调用同一套 CLI：

```powershell
pnpm exec hcl-mcp-dsh --prepare
```

这条命令输出 `pythonExecutable`、`stateDir`、版本和授权根目录，便于定位实际使用的数据。没有全局 Node/pnpm 的用户，也可以用配置准备后对应的 Python 解释器运行原 CLI。

根据 AI 返回的实际计划 ID，先审阅计划，再在本地授权：

```powershell
$planId = 'plan-替换为实际ID'
pnpm exec hcl-mcp-dsh --cli grant $planId
```

真实设备计划需要显式增加 `--allow-live`。得到 grant ID 后，再让 AI 使用该准确计划、授权和固定幂等键提交。结果不明时先查 job，不能直接更换幂等键重发。

若插件设置了自定义 `stateDir` 或 `pythonExecutable`，CLI 要使用相同设置。例如：

```powershell
pnpm exec hcl-mcp-dsh --state-dir 'D:\HclMcpData' --cli grant $planId
```

其他例子：

```powershell
pnpm exec hcl-mcp-dsh --cli projects
pnpm exec hcl-mcp-dsh --cli jobs --lab-id example-lab
pnpm exec hcl-mcp-dsh --cli register 'D:\HCL-Labs\campus.lab.yaml'
```

文件仍须位于该状态初始化时授权的工程目录中。真实设备清单和操作顺序见 [使用者指南](../README_USER.md#7-接入自己的-hcl-实验)。

## 6. 更新与常见问题

0.1.4 新增 `--diagnose`、独立停止入口和 marker 修复，原 `v0.1.3` 标签不包含这些改进。仓库版本、profile 中的 Node 包、实际 Python MCP 入口和 Worker 必须分别核对，不能仅凭 pnpm 安装完成认定升级通过。

| 问题 | 处理方式 |
|---|---|
| 仍显示 `0.0.0` 或看不到知识库工具 | 核对安装来源是否锁定旧版本，更新到 `v1.1.0` 后按下述顺序停止旧实例、准备新版并重新连接 |
| pnpm 已完成但没有工具 | 核对包版本、bundle 是否在当前 profile 启用，再检查 Python 准备与握手日志 |
| `Connection closed` / 初次握手失败 | 1.1.0 会在启动预算内进行有限重连；持续失败时查看其前面的启动器 stderr 日志，不能仅凭这条连接错误推断版本冲突 |
| `MCP_STARTUP_FAILED` / `MCP_STARTUP_TIMEOUT` | 重试耗尽或总启动预算已耗尽；检查启动日志中的具体原因。缺失依赖、执行权限或旧 Worker 冲突需要分别处理，不能靠重试掩盖 |
| pnpm 升级完成后提示 `Issues with peer dependencies found` | 在安装插件的 profile 目录运行 `pnpm peers check`，查看警告对应的包。若日志显示 `+ dsh-hcl-mcp 1.1.0` 和 `Done`，继续核对宿主兼容性、运行时与 Worker 版本，再验证离线查询。 |
| 下载慢或超时 | 安装包下载与 Python 准备是两个阶段；按具体失败阶段排查网络，避免误判为工具已注册 |
| `UV_CHECKSUM_MISMATCH` | 归档未通过完整性检查，不会执行；检查网络/代理并重新准备 |
| `RUNTIME_NOT_READY` | `autoSetup` 被关闭且无可用托管环境，启用自动准备或指定已有解释器 |
| `RUNTIME_MARKER_MISMATCH` | 当前指纹对应目录中的 marker 损坏或不一致；开启自动准备后重新安装并验证。其他历史目录里的旧 marker 不是异常 |
| `CORE_VERSION_MISMATCH` | 自定义解释器中的项目版本不匹配，升级该环境或改用自动托管 |
| `WORKER_VERSION_MISMATCH` | 旧 Worker 仍在运行；先处理它的任务，再停止并重启插件 |
| `WORKER_DETACH_UNAVAILABLE` | 宿主可能禁止后台进程脱离 Windows Job Object；检查执行权限，在独立终端先运行 `--prepare`，再连接客户端 |
| `MAINTENANCE_PYTHON_UNAVAILABLE` | 没有可用的缓存解释器；在 `--cli stop` 前用 `--python` 显式指定现有 Python 3.12+，不要求安装 hcl_mcp |
| `WORKER_STOP_TIMEOUT` | 已请求退出，仍在等待任务和锁释放；保留现场并稍后诊断，不要直接删除环境或杀进程 |
| `serverName ... already in use` | 存在另一个 `hcl` MCP 实例，停用旧实例或修改命名空间 |
| `STATE_ROOTS_MISMATCH` | 配置目录与已有授权范围不同，核对后选择准确状态或新目录 |
| 缺少计划授权 | 在本地为准确计划创建 grant，不由 AI 自动批准 |

启用后，查看日志是否出现 `[hcl-mcp] Starting MCP stdio; core 1.1.0`，再让 Agent 调用 `mcp__hcl__hcl_search_commands` 查询“Trunk 放行 VLAN 20 和 30”。工具返回 `port trunk permit vlan <vlan-id-list>` 的语法和对应视图，即可确认离线知识库已加载。

先读取实际 profile 中的状态；有自定义路径时，下面每条命令均应使用相同的 `--state-dir`、`--runtime-dir` 和 `--python` 设置。启动器的路径参数须放在 `--cli` 前面：

```powershell
pnpm exec hcl-mcp-dsh --diagnose
```

诊断分别提供 `packageVersion`、`python.version`、`python.package_path`、`python.command_reference`、`worker.version` 和 `worker.worker_pid`。托管模式额外显示**当前包计算出的**指纹和 marker 是否匹配。诊断不会下载、修复或启动任何 Worker；`mcpToolRegistry=verify_in_DSH` 表示仍需在实际 DSH 连接中重新发现工具并调用，不能用磁盘检查替代。

更新时，先查看已有任务，关闭相应旧 MCP 连接，避免它再次启动旧 Worker。停止当前状态对应的 Worker：

```powershell
pnpm exec hcl-mcp-dsh --cli stop
```

该命令使用现有解释器和随包提供的纯标准库维护脚本，不检查 hcl_mcp 版本或 marker，不运行环境准备、实验登记或 Worker 自动启动。它可以使用只安装了旧版本甚至未安装 hcl_mcp 的 Python。只有收到退出响应且单实例锁已释放后才返回 `status=stopped`；未运行时返回 `not_running`。多个 Python PID 不能直接证明存在多个独立 Worker，应结合服务返回的 PID、进程父子关系及锁核对。

然后从独立的本地终端准备新版，成功后再重新连接 DSH：

```powershell
pnpm exec hcl-mcp-dsh --prepare
pnpm exec hcl-mcp-dsh --diagnose
```

默认托管模式会计算新指纹并创建或复用相应环境；无须删除旧环境。当前指纹目录中的 marker 损坏且允许自动准备时，会强制重装锁定的应用，核对包版本和实际离线查询后再写入 marker。自定义 `pythonExecutable` 不会被自动升级，需要操作者更新该环境或清除此覆盖设置。旧 Worker 版本不匹配时不会自动停止或重放其任务。

某些 MCP 宿主使用关闭即清理进程树的 Windows Job Object。Worker 启动会请求独立进程；如果宿主禁止脱离，返回 `WORKER_DETACH_UNAVAILABLE`，不降级为可能随客户端退出而被杀的 Worker。从独立终端先准备后，客户端只连接已有 Worker。

升级验收需同时满足：实际 MCP 入口与 Worker 均为目标版本、当前托管 marker 匹配、DSH 重新发现 25 个工具，以及实际调用 `mcp__hcl__hcl_search_commands` 返回命令资料。旧缓存目录并存不影响该判据，暂不提供自动清理。

卸载 npm 插件不会自动清理用户状态、备份或托管环境。先确认需要保留的数据，再自行管理这些目录；不要删除密钥后仍期望恢复加密证据。

## 7. 本版本验证范围

1.1.0 的回归、软件实验和托管宿主结果见 [适配验证记录](DSH_VALIDATION.md)。历史版本的记录独立保留。

- 133 项 Python 测试。
- 27 项 Node 适配器测试，包括互斥、校验、参数、初次连接重试与失败处理。
- npm 打包、实际归档载入、托管 Python 启动和 DSH 桌面版 25 个工具入口检查。
- DSH 实际调用本地命令查询，验证中文检索结果和 Agent 收到的查询指引。
- 无授权拒绝、可信本地授权后的配置模拟任务、报告、卸载清理和重新加载。
- 旧版本响应迁移、独立停止、中文路径，以及客户端退出和重载前后同一 Worker PID 核对。
- 有限场景授权、软件实验的 36 项初次/重开检查、资源保留与释放，以及 Worker 崩溃后的任务隔离。

验证在测试 profile 和配置模拟器中完成。更多记录见 [DSH 适配验证](DSH_VALIDATION.md)。
