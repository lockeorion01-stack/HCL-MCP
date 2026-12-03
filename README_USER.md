# HCL-MCP 使用者指南

> 0.1.8 修复工程发现、旧登记拓扑和 SVG 显示，合计 24 个 MCP 工具。请看 [原生工程生成指南](docs/NATIVE_PROJECTS.md)：可指定设备、连线和坐标，生成 SVG 预览；HCL GUI 打开和真实生命周期仍未验证。

这份文档由项目开发者面向实际使用者编写，帮助你从安装、配置模拟演示，逐步走到已有 HCL 实验的设备联调。阅读本指南不需要了解 Python 源码或 MCP 的实现细节。

适用版本为 **0.1.8**，主要软件验证环境为 **Windows x64**。

DSH 插件会在启用时准备 Python。安装步骤见 [DSH 原生插件指南](docs/DSH.md)。

> 建议先完成配置模拟演示，确认本地工具可用，再连接自己的实验设备。当前版本已开放离线 `.net` 工程生成；真实 HCL/Comware 镜像兼容验收、在线画布操作和 VM 启停仍未完成。

## 1. 你能用它做什么

你可以使用终端命令，或让支持本地 stdio 的 MCP 客户端调用工具，完成以下工作：

- 查看已登记的实验、设备和工程文件拓扑。
- 离线查询 H3C Comware 7 命令、操作视图、示例和适用范围。
- 根据结构化目标生成 VLAN、端口模式、IPv4、静态路由和新建 OSPF 进程的配置计划。
- 在本地审阅并授权后执行计划，查看进度和逐步回执。
- 分别检查运行配置、OSPF 邻接、限定实验地址内的 Ping 和启动配置。
- 为已结束的任务生成恢复计划，导出实验报告。

下面几个边界会直接影响使用方式：

| 你想做的事 | 当前处理方式 |
|---|---|
| 先体验，不安装 HCL | 使用 `demo` 配置模拟器 |
| 自动配置已经启动的 HCL 设备 | 登记实际设备与端点，再进行联调 |
| 一句话创建拓扑、拉线、启动所有虚拟机 | 可生成设备和连线的 `.net` 导入文件；虚拟机启动仍需在 HCL 中人工完成 |
| 通过普通局域网 Telnet 管理设备 | 不支持；Telnet 仅限本机 Console，远程设备连接采用受校验的 SSH |
| 修改已有 OSPF 进程或使用 ACL/NAT | 不属于首版模板范围 |

**模拟器中的成功只表示配置状态模拟通过，不能证明真实设备已经连通。**

## 2. 使用前准备

- Windows x64 与 PowerShell。
- Git，以及访问项目和安装依赖所需的网络连接。
- 项目所在目录需要可写权限。
- 如果要联调真实设备，另需自行安装 HCL、准备合法取得的设备镜像，并先打开工程、启动设备。

安装脚本会准备项目专用 Python 和依赖，不要求事先配置全局 Python。先用普通用户权限操作；出现明确的权限错误时，再根据错误定位所需权限。

## 3. 第一次使用：安装并运行演示

### 3.1 获取和安装

在 PowerShell 中执行：

```powershell
git clone https://github.com/lockeorion01-stack/HCL-MCP.git
Set-Location HCL-MCP
.\scripts\bootstrap.ps1
```

首次安装需要下载运行时和依赖。看到 `Ready` 后，继续下面的步骤。

如果 PowerShell 明确提示脚本被执行策略阻止，可以在确认脚本来源后，仅对本次启动使用：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
```

这条命令不修改机器的全局执行策略。

### 3.2 设置当前窗口的命令变量

以下命令都从项目根目录执行：

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$stateDir = Join-Path (Get-Location).Path '.hcl-mcp\local'
```

`$python` 是项目专用解释器，`$stateDir` 是本地任务和证据的存放目录。这些变量只在当前 PowerShell 窗口有效；换窗口后，先回到项目根目录并重新设置。

### 3.3 初始化与检查

第一次使用这个状态目录时执行：

```powershell
& $python -m hcl_mcp --home $stateDir init --root examples
& $python -m hcl_mcp --home $stateDir doctor
```

`init` 只需要执行一次。如果提示 `ALREADY_INITIALIZED`，保留现有目录，跳过初始化即可。不要为了消除提示而删除已有状态。

`doctor` 会显示 Python、操作系统和依赖等信息。即使依赖已安装，也不表示真实 HCL 已通过验证。

### 3.4 运行演示

```powershell
& $python -m hcl_mcp --home $stateDir demo
```

演示会自动在配置模拟器中完成计划、模拟执行、运行/保存回读和报告。输出中应能找到：

| 字段 | 含义 |
|---|---|
| `job.status = succeeded` | 本次模拟任务的必选检查通过 |
| `job.execution_scope = demo` | 没有操作真实网络设备 |
| `job.live_acceptance_passed = false` | 没有据此宣称真实 HCL 验收通过 |
| `report.markdown_path` | 可阅读的实验报告路径 |
| `report.json_path` | 结构化报告路径 |

重复运行演示会保留已有配置；相同目标可能生成零个新增配置步骤，这是预期的幂等行为。

## 4. 先分清三个文件和五类 ID

### 4.1 三个常用文件

| 内容 | 作用 | 本仓库示例 |
|---|---|---|
| 实验清单 | 声明设备、接口、端点、可测试地址范围 | [demo.lab.yaml](examples/demo.lab.yaml) |
| 配置意图 | 声明这次想实现的配置和检查 | [intent.yaml](examples/intent.yaml) |
| 实验报告 | 说明任务实际执行和检查的结果 | 执行后由 `report` 导出 |

清单描述“操作谁”，意图描述“改成什么”，报告记录“实际上发生了什么”。

### 4.2 五类 ID

| 字段 | 用途 | 从哪里获得 |
|---|---|---|
| `lab_id` | 选定实验 | `register` 的结果或 `projects` |
| `device_id` | 选定设备 | 清单中的 `devices[].id` 或拓扑 |
| `plan_id` | 选定不可变计划 | `plan` 返回的 `id` |
| `grant_id` | 授权执行某个准确计划 | 本地 `grant` 返回的 `id` |
| `job_id` | 查询一次提交的执行结果 | `apply --wait` 返回的 `id` |

设备 ID 和显示名称可能不同，例如 `device_id: sw1`、`name: SW1`。引用 ID 时保持大小写一致。
未使用 `--wait` 的 `apply` 返回提交回执，字段是 `job_id`；使用 `--wait` 时返回任务对象，字段是 `id`。

## 5. 使用自带清单完成一次操作

下面的操作仍然只使用配置模拟器，与上一节的固定演示是两个独立实验。

### 5.1 登记清单并预览计划

```powershell
& $python -m hcl_mcp --home $stateDir register examples\demo.lab.yaml
& $python -m hcl_mcp --home $stateDir topology example-lab
$plan = & $python -m hcl_mcp --home $stateDir plan examples\intent.yaml | ConvertFrom-Json
$plan | ConvertTo-Json -Depth 20
```

清单已经登记时，再次登记会提示 `ALREADY_EXISTS`，可以直接使用已有实验。真实清单需要更新时，见第 9 节。

执行前检查这些内容：

- `execution_scope` 是否为你预期的 `demo` 或 `live`。
- `steps` 中的设备、接口和命令是否正确。
- `assertions` 是否覆盖你要验收的目标。
- `save` 是否符合本次是否保存启动配置的要求。
- `probes` 和 `protocol_checks` 是否使用正确的源、目的与邻居。

`steps` 为空不一定是错误：目标可能已经存在。完全没有配置目标或显式检查的空意图会被拒绝。

### 5.2 本地授权并执行

确认计划符合目标后执行：

```powershell
$planId = $plan.id
$grant = & $python -m hcl_mcp --home $stateDir grant $planId | ConvertFrom-Json
$requestKey = [guid]::NewGuid().ToString('N')
$result = & $python -m hcl_mcp --home $stateDir apply $planId --grant $grant.id --key $requestKey --wait | ConvertFrom-Json
$result | ConvertTo-Json -Depth 20
$jobId = $result.id
```

授权默认有效 30 分钟，一次使用，且只对应该计划。需要调整有效期时使用 `grant --minutes`，允许范围是 1–120 分钟。

**重试同一次提交时保留原 `$requestKey`。** 新计划使用新键；不要为了绕过结果不明或验证失败而反复换键提交。

`--wait` 结束后仍要检查任务状态。`partial`、`failed`、`cancelled` 或 `needs_attention` 都不等于成功。CLI 的错误结果可能是 `error` 对象，此时先处理错误，不要把空 ID 传给下一步。

### 5.3 查看结果和报告

```powershell
& $python -m hcl_mcp --home $stateDir job $jobId
& $python -m hcl_mcp --home $stateDir checks $planId
$report = & $python -m hcl_mcp --home $stateDir report $jobId | ConvertFrom-Json
Get-Content -LiteralPath $report.markdown_path -Encoding UTF8
```

`checks` 会重新读取状态，并执行该计划定义的检查，不会重新下发配置。它可能发送计划中已限定的 Ping 等探测流量。

想找回之前的任务 ID：

```powershell
& $python -m hcl_mcp --home $stateDir jobs --lab-id example-lab
```

## 6. 如何让 AI 客户端协助操作

### 6.1 生成接入配置

```powershell
& $python -m hcl_mcp --home $stateDir mcp-config
```

输出包含启动命令、参数和环境变量。将它添加到支持本地 stdio 的 MCP 客户端，或按客户端要求分别填写 `command`、`args` 和 `env`。
其中的 Python 路径和状态目录是绝对路径；项目移动、重装或换了状态目录后，应重新生成配置。

服务连接成功后，应能看到 `hcl_` 开头的工具。没有连接成功时，先确认 `doctor` 可用、路径存在，并且客户端具有访问同一状态目录的权限。

### 6.2 可以直接使用的对话示例

只读检查：

> 请列出已登记实验，查看 example-lab 的拓扑和能力。说明哪些信息来自登记文件，哪些能力尚未验证。本次只做查询。

配置规划：

> 请根据 example-lab 的实际接口，生成 VLAN 10 和 access 端口配置计划。列出目标设备、配置差异、保存策略和验收项，先不要执行。

任务结果解释：

> 请查看我提供的 job_id，逐页读取验收结果，分别说明运行配置、协议、流量和保存状态；缺少证据的项目请明确说明。

发生异常后：

> 这个任务出现 needs_attention。请先读取执行回执和脱敏证据，判断哪些步骤已确认、哪些结果不明，再说明能否创建恢复计划。

实验登记、凭据保存和计划授权由本地 CLI 完成。客户端的工作流 Prompt 只是操作建议，不会自动生成授权。

### 6.3 工具参数形式

本项目工具使用嵌套 `params`。以下是调用参数示意，供需要手动调试工具时参考：

```json
{
  "name": "hcl_get_topology",
  "arguments": {
    "params": {"lab_id": "example-lab"}
  }
}
```

完整字段见 [MCP 接口说明](docs/MCP_API.md)。通常让客户端根据工具 schema 填参即可。

### 6.4 接入其他 AI Agent

HCL-MCP 不依赖特定模型或 DSH。先确认目标 Agent 支持**本地 MCP stdio**：它需要能启动本机程序，并通过该程序的标准输入和输出调用工具。

如果按源码方式安装，直接使用 6.1 生成的配置。若已经通过 DSH 安装插件，可以复用 DSH 准备好的 Python 和实验数据，无需再装一份源码。在**安装该插件的 profile 目录**中运行：

```powershell
$runtime = pnpm exec hcl-mcp-dsh --prepare | ConvertFrom-Json

& $runtime.pythonExecutable -I -m hcl_mcp `
  --home $runtime.stateDir `
  mcp-config
```

`--prepare` 会准备运行时和状态，再输出实际路径及版本。它不会自动读取 DSH 设置界面的自定义项；如果你改过解释器、状态目录、运行时目录或工程根目录，需要在 `--prepare` 前分别传入相同的 `--python`、`--state-dir`、`--runtime-dir`、`--project-root`。具体含义见 [DSH 设置说明](docs/DSH.md#4-插件配置)。

将生成的配置加入目标 Agent 的 MCP 设置：

- 接受 `mcpServers` JSON 的客户端，可合并输出中的 `hcl` 项，保留已有服务。
- 使用其他 JSON 结构、TOML 或表单的客户端，分别填写输出中的 `command`、`args`、`env`；不要把整段 JSON 直接当成通用导入文件。
- `command` 是实际 Python 路径，`args` 中的 `--home` 是实际状态目录；它们不是 HTTP URL。解释器或目录变动后重新生成配置。

连接后先让 Agent 发现工具，再调用 `hcl_search_commands` 和 `hcl_inspect_environment` 做只读检查。应能发现 24 个原始名称以 `hcl_` 开头的工具，Worker 版本应为 `0.1.8`。客户端添加前缀时，以实际工具列表为准。

Windows 上建议先从独立本地终端准备 Worker：源码安装使用同一状态目录运行 `doctor`，DSH 安装使用上面的 `--prepare`。若客户端禁止进程脱离其 Windows Job Object，会返回 `WORKER_DETACH_UNAVAILABLE`；准备完成后再连接客户端。

直接通过 Python 连接不会经过 DSH 启动器的 Worker 版本检查。若发现旧 Worker，先等已有任务结束，再用同一状态目录的本地 CLI 执行 `stop` 后重连。DSH 用户可运行 `pnpm exec hcl-mcp-dsh --cli stop`，自定义目录和解释器仍需传入相同设置。

### 6.5 自研 Agent 或只支持 HTTP 的平台

自研 Agent 需要接入 MCP Client：先初始化连接、读取 `tools/list`，将工具 schema 提供给模型，再把模型选中的工具与参数转发到 `tools/call`，最后把调用结果交回模型。保留 6.3 中的嵌套 `params`、结构化结果和错误状态；执行工具返回 `job_id` 后继续查询任务状态。

如果平台只接受一个 HTTP URL，或者 Agent 运行在无法启动本机程序的远端环境，**当前版本不能直接接入**。仓库尚未提供 HTTP / Streamable HTTP 监听入口，需要另行实现带身份认证和权限控制的网关。当前配置中的 Python 路径只能由能访问该路径的本地进程使用。

### 6.6 多个 Agent 共用实验时

多个客户端可以连接同一个本地 Worker，但请遵循以下约定：

- 同一批设备统一使用相同应用版本、同一绝对状态目录和同一份实验登记 / `lab_id`。DSH 的 `stateDir` 就是 CLI 的 `--home`；目录不同，计划和任务不可共享，设备锁也不会跨目录协调。不要把同一设备重复登记成多个实验并发操作。
- 状态目录属于同一本地用户，不提供多个用户之间的权限隔离。演示与真实实验可以分目录，但同一真实设备应只有一份协调状态。
- 实验登记、凭据保存和授权继续在可信本地 CLI 完成。无论由哪个 Agent 执行，都必须使用已审阅的准确计划和对应 `grant`。
- 一次提交使用稳定的幂等键，并记录返回的 `job_id`。换 Agent 查询任务时，沿用这些标识；超时或 `needs_attention` 时先读取回执和证据，不要换键重新执行。

### 6.7 查阅离线命令知识库

装好 0.1.8 后即可查询。DSH 用户在工具列表中找 `mcp__hcl__hcl_search_commands`，其他 MCP 客户端找 `hcl_search_commands` 或带客户端前缀的同名工具。可以在对话中这样提问。

> 请用 HCL 本地知识库查 Trunk 放行 VLAN 20 和 30 的命令，告诉我从哪个视图进入、要先做什么、执行后怎么核对。只做查询。

工具读取安装包内的资料，不需要联网查询或启动模拟器。通过在线模型对话仍取决于模型服务。如果客户端没有把 MCP 服务说明提供给 Agent，可以在提问时明确指定离线查询工具。

结果会标明能否用插件处理。标为 `plan_template` 的主题可以按返回的意图字段生成计划，执行仍需本地授权。`workflow` 对应已有的查询、验收或保存流程。`reference_only` 供你核对语法和视图。知识库条目以所列厂商手册的型号和版本为依据，遇到未覆盖的操作或版本差异时，在目标设备 CLI 里用 `?` 确认。

## 7. 接入自己的 HCL 实验

建议为真实设备使用单独的状态目录。以下操作是联调步骤，**不是已通过验证的 HCL 版本兼容承诺**。

### 7.1 先准备好实际工程

在 HCL 中人工完成工程打开、设备启动与必要连线。确认你能访问目标设备的 Console，并取得：

- 实际设备名称与系统版本。
- 要管理的实际 CLI 接口名称。
- Console 地址、端口和监听进程 PID，或者设备的实验网 SSH 地址。

画布端口标签不一定就是 CLI 接口名，不能直接凭标签推断。

### 7.2 初始化真实实验状态目录

假设工程和清单存放在 `D:\HCL-Labs`。请将示例路径改为真实存在的目录：

```powershell
$labRoot = 'D:\HCL-Labs'
$liveStateDir = Join-Path (Get-Location).Path '.hcl-mcp\live'
& $python -m hcl_mcp --home $liveStateDir init --root $labRoot
```

`--root` 是允许读取的工程/清单目录，不是 HCL 安装目录，也不是自动扫描整个磁盘的开关。多个目录可在初始化时重复指定 `--root`。

如果需要只读检查原始工程，可在替换实际目录后执行：

```powershell
& $python -m hcl_mcp --home $liveStateDir register 'D:\HCL-Labs\Campus'
```

工程导入不会自动补齐 Console 和 CLI 接口绑定。继续操作设备时，使用下面的显式清单。

### 7.3 核对本机 Console 监听者

将 `2001` 替换成实际 Console 端口：

```powershell
Get-NetTCPConnection -State Listen -LocalPort 2001 |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

再用查到的 PID 查看进程，核对它确实对应预期实验的监听者。需要足够权限才能读取时，按系统实际提示处理。
HCL 或虚拟化进程重启后，PID 可能变化，不能长期照抄旧值。

### 7.4 创建真实设备清单

参考 [真实清单模板](examples/live.lab.yaml.example)，在授权的 `$labRoot` 中创建 UTF-8 文件 `campus.lab.yaml`。
以下值仅说明结构，`model`、接口、端口、PID、系统名和版本都必须替换为实际观测值：

```yaml
schema_version: "1.0"
id: campus-lab
name: Campus HCL lab
backend: live
devices:
  - id: sw1
    name: SW1
    model: S5820V2-54QS-GE
    interfaces:
      - GigabitEthernet1/0/1
    endpoint:
      transport: telnet
      host: 127.0.0.1
      port: 2001
      console_pid: 12345
      expected_sysname: SW1
      expected_version: Version 7.1.064
allowed_test_networks:
  - 10.10.10.0/24
```

Telnet 仅接受本机 loopback 地址，并核对监听 PID。清单中的版本字符串必须能在设备版本输出中找到；当前配置中必须能读到登记接口。

如果需要关联原始 HCL 工程，可以增加 `source_ref`，指向授权目录内实际的 `.net` 文件。登记时会固化工程哈希；工程变更后，旧计划会被阻止。

### 7.5 SSH 与设备凭据

采用 SSH 时，端点使用 `transport: ssh`，填写实验网内实际 IPv4 地址、端口和 `credential_ref`，不需要 `console_pid`。
SSH 需要已核对并信任的系统 known_hosts 记录；本版本不提供自动跳过主机密钥检查的选项。

需要登录凭据时，在本地保存：

```powershell
& $python -m hcl_mcp --home $liveStateDir credential hcl-switch --username lab-operator
```

命令会通过隐藏输入读取密码并写入 OS keyring。将清单中的 `credential_ref` 设置为 `hcl-switch`；不要把密码写入 YAML、聊天或命令行参数。
需要登录的本地 Console 也可以使用凭据引用。

### 7.6 登记、只读核对、再规划

```powershell
& $python -m hcl_mcp --home $liveStateDir register (Join-Path $labRoot 'campus.lab.yaml')
& $python -m hcl_mcp --home $liveStateDir topology campus-lab
& $python -m hcl_mcp --home $liveStateDir mcp-config
```

使用最后输出的配置连接 MCP 客户端，请它调用 `hcl_get_capabilities` 与 `hcl_inspect_device`，核对实际身份和接口。
这里需要的是接入 `$liveStateDir` 的客户端；接入演示状态目录的客户端看不到这个实验。

然后在同一授权目录创建 `campus-intent.yaml`。第一次联调可以只管理一个明确的接口，例如：

```yaml
lab_id: campus-lab
save: true
devices:
  - device_id: sw1
    vlans:
      - id: 10
        name: users
    ports:
      - interface: GigabitEthernet1/0/1
        mode: access
        vlan: 10
```

```powershell
$livePlan = & $python -m hcl_mcp --home $liveStateDir plan (Join-Path $labRoot 'campus-intent.yaml') | ConvertFrom-Json
$livePlan | ConvertTo-Json -Depth 20
```

真实写入需要操作者主动使用 `--allow-live`。它表示选择试用尚未完整 HCL 联调的适配器，不会提升兼容性结论：

```powershell
$liveGrant = & $python -m hcl_mcp --home $liveStateDir grant $livePlan.id --allow-live | ConvertFrom-Json
$liveKey = [guid]::NewGuid().ToString('N')
$liveJob = & $python -m hcl_mcp --home $liveStateDir apply $livePlan.id --grant $liveGrant.id --key $liveKey --wait | ConvertFrom-Json
$liveJob | ConvertTo-Json -Depth 20
```

不同实验使用自己的实际接口与配置目标。计划管理的是列出的资源；没有列出的 VLAN 不会自动被当作删除清单。端口的 trunk 放行列表等已列出目标则可能发生替换，应仔细查看差异。

## 8. 怎样判断是否真的成功

| 你看到的结果 | 能说明什么 |
|---|---|
| 返回 `job_id` | 任务已提交，还需要查询终态 |
| 命令回执 `confirmed` | 收到执行回执，仍需检查配置与业务 |
| `runtime_config: passed` | 对应运行配置断言满足 |
| `protocol: passed` | 明确请求的协议检查满足，例如指定 OSPF 邻居为 Full |
| `traffic: passed` | 指定测试源/目的的探测满足，不代表所有主机都连通 |
| `persistence: passed` | 本计划目标存在于读到的启动配置中 |
| `unknown` | 证据不足或格式/能力不支持，不能当作通过 |

保存验证不等于重启验证。本版本不会因为保存通过就自动重启设备或宣称重启后验收完成。

任务状态的处理方式：

| 状态 | 建议动作 |
|---|---|
| `queued` / `running` | 查询进度，等待终态 |
| `succeeded` | 阅读必选检查和执行范围 |
| `failed` | 阅读错误码，确认是否尚未开始变更 |
| `partial` | 检查已生效部分与失败检查，再决定下一步 |
| `cancelled` | 已在安全边界停止；已经生效的配置仍可能保留 |
| `needs_attention` | 存在中断或不明步骤，先回读核对，禁止直接重试 |

`cancel_requested` 表示取消请求已提交，不是最终取消结果。检查、回执和证据可能分页；让客户端继续读取各自的 `next_offset`。

## 9. 取消、恢复和更新登记

以下以演示状态目录变量为例；真实设备应替换成对应的 `$liveStateDir`。

取消正在进行的任务：

```powershell
& $python -m hcl_mcp --home $stateDir cancel $jobId
& $python -m hcl_mcp --home $stateDir job $jobId
```

等任务结束后创建恢复计划：

```powershell
$recovery = & $python -m hcl_mcp --home $stateDir recover $jobId | ConvertFrom-Json
$recovery | ConvertTo-Json -Depth 20
```

恢复不会立即执行。核对恢复目标、命令和保存策略后，按普通计划重新本地授权并执行；真实恢复仍需要 `--allow-live`。
恢复针对本次管理目标做语义补偿，不承诺精确恢复整份原始启动文件。出现 `RECOVERY_CONFLICT` 时，应先核对人工变更和备份。

设备端点或 Console PID 确实变化时，先核对真实归属，再更新清单：

```powershell
& $python -m hcl_mcp --home $liveStateDir register (Join-Path $labRoot 'campus.lab.yaml') --replace
```

活动任务期间不能替换登记。更新登记会让旧计划失效；如果旧任务恢复因此被拒绝，应根据备份和最新实际状态重新核对目标，不要复用旧授权。

## 10. 常见问题

| 提示或现象 | 处理方法 |
|---|---|
| `NOT_INITIALIZED` | 为正在使用的 `--home` 执行一次初始化 |
| `ALREADY_INITIALIZED` | 使用已有状态，不重复初始化；确需隔离时另选目录 |
| `PATH_DENIED` | 清单、意图或工程不在初始化授权目录内；首次使用真实工程时可建立单独 home 并授权实际目录 |
| `ALREADY_EXISTS` | 登记已经存在；使用已有实验，或在核对后用 `register --replace` 更新 |
| `DEVICE_UNBOUND` | 只有工程信息，没有可靠端点；按第 7 节建立实际设备清单 |
| `CONSOLE_OWNER_MISMATCH` | Console 监听 PID 变化；先核实进程与设备映射 |
| `IDENTITY_MISMATCH` | 实际 sysname/版本与清单不符；不要绕过身份检查 |
| `INTERFACE_MAPPING_UNVERIFIED` | 没有在配置回读中发现登记接口；核对真实 CLI 名称 |
| `PLAN_STALE` / `PROJECT_STALE` | 配置、登记或工程已变化；重新核对、登记和规划 |
| `GRANT_EXPIRED` / `GRANT_USED` | 查看原任务；只有确需新执行时才为准确计划创建新授权 |
| `LAB_BUSY` | 当前实验正在被任务或查询占用，先等待或查询任务 |
| `UNSUPPORTED_MUTATION` | 目标超出首版变更子集，例如修改已有 OSPF 进程 |
| `WRITE_UNKNOWN` | 命令可能已生效；先查回执和实际状态，不重发原命令 |
| `VERIFICATION_FAILED` | 阅读具体失败/unknown 检查；不要把配置存在当作协议或业务成功 |
| `WAIT_TIMEOUT` / `WORKER_TIMEOUT` | 等待超时不代表任务未执行；先按已有 job ID 查询，或用 jobs 找回任务 |

更多错误码见 [实现说明](docs/IMPLEMENTATION.md)。遇到后台启动错误时，可以先在本机查看日志：

```powershell
Get-Content -LiteralPath (Join-Path $stateDir 'worker.log') -Tail 40
```

不要把整个日志或状态目录直接公开。反馈时提供版本、操作步骤、错误码和经过检查的脱敏片段即可。

## 11. 退出、更新和本地数据

CLI 和 MCP 客户端关闭后，后台 Worker 可以继续处理已接受的任务。需要停止时先查看任务；如需取消，先取消并查询终态，再执行：

```powershell
& $python -m hcl_mcp --home $stateDir stop
```

`stop` 会等待已接受任务结束，不是强制撤销配置。连接该状态目录的客户端再次查询时，可能自动启动新的 Worker；维护前应先关闭相关客户端连接。

更新代码时，先完成任务、停止对应 Worker，并备份需要保留的状态，再在项目根目录执行：

```powershell
git pull --ff-only
.\scripts\bootstrap.ps1
```

升级前核对版本说明；跨版本状态迁移以实际发布说明为准。重新生成 MCP 配置，确认解释器和 home 仍指向正确位置。

状态目录包含任务库、授权、加密证据及其密钥，凭据另存于 OS keyring。分享实验成果时优先使用导出的报告和脱敏证据，并检查其中的拓扑、地址等信息。
删除项目或状态目录前先保存所需报告与恢复依据；删除密钥会使对应加密证据无法读取。

## 12. 继续阅读

- [项目首页](README.md)：版本、功能概览与开发入口。
- [MCP 接口说明](docs/MCP_API.md)：工具参数、分页、资源和调用顺序。
- [实现说明](docs/IMPLEMENTATION.md)：支持范围、错误码和真实联调事项。
- [验证记录](docs/VALIDATION.md)：已经完成的软件验证及尚未证明的能力。

需要反馈问题时，先注明执行范围是 `demo` 还是 `live`，以及使用的项目版本、HCL/镜像版本和具体错误码。
