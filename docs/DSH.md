# 在 DeepSeek Harness 中安装 HCL-MCP

适用 **HCL-MCP 0.1.3**。验证宿主为 **DeepSeek Harness 0.2.2-rc.5，Windows x64**。

本版本随包提供离线命令知识库，可从 DSH 的 GitHub 插件入口安装。

真实 HCL/Comware 镜像仍需单独联调。本页的“已验证”指 DSH 安装包、实际宿主工具注册、配置模拟任务和生命周期，不表示真实网络实验已经通过。

## 1. 安装或更新

在 DSH 的插件安装入口使用这个固定版本地址：

```text
https://github.com/lockeorion01-stack/HCL-MCP.git#v0.1.3
```

也可使用主分支地址，但安装器可能将它锁定到某个提交，后续需要显式更新：

```text
https://github.com/lockeorion01-stack/HCL-MCP.git
```

如果之前的日志显示 `HCL-MCP.git 0.0.0`，该条目来自没有 DSH 包入口的旧提交。请在实际使用的 profile 中移除或更新旧条目，再安装上面的新版本；不要删除整个 profile 或本地实验数据。

安装包为 **`dsh-hcl-mcp 0.1.3`**，宿主版本要求为 `0.2.2-rc.5`。

如果你之前手动配置过 `serverName: hcl` 的 MCP 客户端，请先停用旧实例，或者给新插件设置不同的 `serverName`，避免重复注册同一工具命名空间。

## 2. 第一次启用会发生什么

插件默认执行以下准备工作：

1. 复用 DSH 官方 MCP 桥接器，启动本包的 Node 启动器。
2. 检查托管 Python 环境是否已经准备好。
3. 首次需要时下载固定版本 uv，校验 SHA-256，再安装 Python 3.12 和 `uv.lock` 中的 Python 依赖。
4. 在用户数据目录初始化独立状态，将演示清单和意图复制到其中；已有同名文件不会被覆盖。
5. 全新的默认状态会登记配置模拟实验 `example-lab`，不执行配置任务。
6. 启动 Python MCP 服务，完成握手并将 17 个工具注册到 DSH。

不会自动创建/启动 HCL 虚拟机、连接真实设备、生成写操作授权或执行设备配置。安装脚本不依赖 npm `postinstall`，Python 准备发生在插件启用时。

默认位置：

| 内容 | 位置 |
|---|---|
| 实验状态、任务与证据 | `%LOCALAPPDATA%\HclMcp\dsh` |
| 默认演示/清单目录 | `%LOCALAPPDATA%\HclMcp\dsh\labs` |
| uv、Python 与托管环境缓存 | `%LOCALAPPDATA%\HclMcp\runtimes` |

运行时和状态均在已安装 npm 包目录之外。pnpm 包缓存即使只读，也不需要在其中创建 `.venv`。再次启用会核对并复用环境。Python 代码、锁文件或命令知识库变化时会准备新的环境。

首次下载需要网络，耗时取决于 GitHub 与 Python 包源。准备进度写到 stderr 日志，stdout 保持 MCP 协议格式。默认启动预算为 15 分钟，可以在配置中调整。

## 3. 怎样判断安装真的完成

| 看到的结果 | 说明 |
|---|---|
| pnpm 显示 `dsh-hcl-mcp 0.1.3` | npm 包已安装 |
| `[hcl-mcp] Python runtime ready` | 本次已准备并验证托管 Python 环境；缓存命中时不必再次出现此行 |
| `[hcl-mcp] Starting MCP stdio; core 0.1.3` | 开始启动协议服务 |
| DSH 工具列表出现 `mcp__hcl__hcl_...` | 该命名空间的工具已注册；仍需调用检查结果 |
| 调用 `mcp__hcl__hcl_inspect_environment` 成功 | Python 服务与 DSH 工具调用链可用 |

默认命名空间下应有 17 个工具，其中包括以下入口。

- `mcp__hcl__hcl_search_commands`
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
| `pythonExecutable` | 可选，已安装本项目 **0.1.3** 的解释器绝对路径，需自行准备该解释器的依赖 |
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

| 问题 | 处理方式 |
|---|---|
| 仍显示 `0.0.0` 或看不到知识库工具 | 核对安装来源是否锁定旧版本，更新到 `v0.1.3` 后重新启用 |
| pnpm 已完成但没有工具 | 核对包版本、bundle 是否在当前 profile 启用，再检查 Python 准备与握手日志 |
| pnpm 升级完成后提示 `Issues with peer dependencies found` | 在安装插件的 profile 目录运行 `pnpm peers check`，查看警告对应的包。若日志显示 `+ dsh-hcl-mcp 0.1.3` 和 `Done`，可以继续启用插件并验证离线查询。 |
| 下载慢或超时 | 安装包下载与 Python 准备是两个阶段；按具体失败阶段排查网络，避免误判为工具已注册 |
| `UV_CHECKSUM_MISMATCH` | 归档未通过完整性检查，不会执行；检查网络/代理并重新准备 |
| `RUNTIME_NOT_READY` | `autoSetup` 被关闭且无可用托管环境，启用自动准备或指定已有解释器 |
| `CORE_VERSION_MISMATCH` | 自定义解释器中的项目版本不匹配，升级该环境或改用自动托管 |
| `WORKER_VERSION_MISMATCH` | 旧 Worker 仍在运行；先处理它的任务，再停止并重启插件 |
| `serverName ... already in use` | 存在另一个 `hcl` MCP 实例，停用旧实例或修改命名空间 |
| `STATE_ROOTS_MISMATCH` | 配置目录与已有授权范围不同，核对后选择准确状态或新目录 |
| 缺少计划授权 | 在本地为准确计划创建 grant，不由 AI 自动批准 |

启用后，查看日志是否出现 `[hcl-mcp] Starting MCP stdio; core 0.1.3`，再让 Agent 调用 `mcp__hcl__hcl_search_commands` 查询“Trunk 放行 VLAN 20 和 30”。工具返回 `port trunk permit vlan <vlan-id-list>` 的语法和对应视图，即可确认离线知识库已加载。

停止当前状态对应的 Worker：

```powershell
pnpm exec hcl-mcp-dsh --cli stop
```

该命令也可用于停止版本不匹配的旧 Worker，并会等待已接受的任务结束。停止前关闭相应 MCP 连接，避免客户端再次查询而启动 Worker。

卸载 npm 插件不会自动清理用户状态、备份或托管环境。先确认需要保留的数据，再自行管理这些目录；不要删除密钥后仍期望恢复加密证据。

## 7. 本版本验证范围

- 54 项 Python 测试。
- 13 项 Node 适配器测试，包括互斥、校验、参数与失败处理。
- npm 打包、pnpm 隔离安装、托管 Python 启动和 DSH 桌面版 17 个工具入口检查。
- DSH 实际调用本地命令查询，验证中文检索结果和 Agent 收到的查询指引。
- 无授权拒绝、可信本地授权后的配置模拟任务、报告、卸载清理和重新加载。

验证在测试 profile 和配置模拟器中完成。更多记录见 [DSH 适配验证](DSH_VALIDATION.md)。
