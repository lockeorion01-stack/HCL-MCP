# HCL-MCP

> 0.1.8 修复工程发现、旧登记拓扑读取和 SVG 预览问题，合计 24 个 MCP 工具。设备、坐标、连线和 SVG 预览的用法见 [原生工程生成](docs/NATIVE_PROJECTS.md)；HCL GUI 打开及真实生命周期尚未验证。

**HCL MCP Workbench** 是面向 H3C HCL 网络实验的本地自动化工作台，将工程读取、Comware 配置规划、受控执行和实验验收接入 MCP 客户端。

项目采用独立核心与平台适配器结构，提供 CLI 和 MCP 两种入口。既支持离线拓扑工程生成，也支持对已有工程中已启动设备的配置管理。

**第一次使用请先阅读 [使用者指南](README_USER.md)**：按实际操作顺序介绍安装、演示、计划执行、MCP 接入、真实设备联调和常见问题。

**0.1.8 完善原生工程生成和读取。** 损坏元数据按工程隔离，旧登记和 manifest 登记能读取已校验的原生拓扑；缺失输出目录返回明确错误。SVG 支持长名称、长注释换行和并行链路分离，安装包排除本地规划稿。原生工程生成自 0.1.7 引入，支持已观察的 5 个型号、原生端口、自动或指定布局、双向连线、SVG 及哈希回执，生成新目录并拒绝覆盖。DSH 安装及升级步骤见 [原生插件安装指南](docs/DSH.md)。

| 项目 | 当前版本/范围 |
|---|---|
| 项目版本 | `0.1.8` |
| 运行环境 | Python `3.12+`；主要验证环境为 Windows x64 |
| MCP SDK | 官方 Python SDK `mcp==2.3.0` |
| 接入方式 | DSH 原生插件 / 通用 MCP stdio + 单实例 Worker |
| 软件测试 | Python 133 项、Node 27 项 · [DSH 适配验证](docs/DSH_VALIDATION.md) |
| 真实 HCL 验收 | 尚未完成，兼容性保持 `unverified` |

**演示后端只模拟配置状态。真实 HCL、协议与业务连通性必须有独立观测，不能由演示通过推断。**

[快速开始](#快速开始) · [离线命令知识库](#离线命令知识库) · [架构](#架构) · [MCP 接入](#接入-mcp-客户端) · [真实设备联调](#真实-hcl-联调) · [开发与验证](#开发与验证)

## 已实现

- 24 个 MCP 工具、2 个资源模板、1 个实验工作流 Prompt，结构化输入/输出。
- 结构化拓扑生成 HCL 3.0.1 风格 `.net` 导入文件：5 个已观察型号、原生端口子集、最多 64 台设备、网格/环形/指定坐标、双向连线、单行注释与 SVG 预览；摘要绑定、精确回读和拒绝覆盖。
- 软件实验的版本化场景、本地有限授权、持久化任务、模拟冷重开、36 项检查、报告和中断隔离；真实 HCL 生命周期未启用。
- 随包提供 24 个 Comware 7 命令主题，支持中文、英文和 CLI 片段检索。
- stdio 入口与单实例后台 Worker 分离。多个客户端通过带认证的本地命名管道共享 Worker。
- 独立停止旧 Worker、运行时与知识库就绪验证、只读 `--diagnose`；历史环境和实验数据保留。
- 读取已观察到的 ConfigObj 风格 HCL `.net` / `project.json` 工程子集；不修改原文件。
- 本地 YAML/JSON 实验清单登记，显式映射设备、CLI 接口、端点和预期身份。
- VLAN、access/trunk、单主 IPv4、静态路由、新建 OSPF 进程的确定性配置模板。
- 不可变计划、SHA-256、防漂移、单次本地授权、幂等提交、同实验排他与命令日志。
- 运行配置、OSPF Full 邻接、限定实验地址内的 Ping、启动配置分别验收。
- 超时不明写入不重试；支持安全边界取消、进程清理、崩溃后标记与语义恢复计划。
- SQLite 持久化；备份和原始证据加密，返回时脱敏，Markdown/JSON 报告。
- `demo` 配置模拟器与 Netmiko 真实设备适配器严格分开。

## 当前边界

本仓库已完成可运行核心与自动化测试，**尚未通过本机真实 HCL 联调**。设备驱动的单元契约测试不等于某个 HCL/Comware 版本的兼容认证。

HCL 原生 `.net` 导入文件生成为 `offline_native_net`；文件结构已校验，HCL GUI 打开、画布在线操作、VM 创建和启停仍为 `unverified`。当前生成器不覆盖所有厂商工程格式，也不分发镜像；详见 [原生工程生成](docs/NATIVE_PROJECTS.md)。
HCL 画布端口不会被猜测为 CLI 接口。先人工打开工程、启动设备，再登记实际映射即可进行设备层联调。

首版模板不处理 hybrid、IPv6、secondary IP、多路径静态路由、已有 OSPF 进程修改、ACL/NAT 或全量配置替换；遇到已识别的不支持状态会拒绝。
恢复针对本次管理目标生成补偿计划，并按恢复计划决定是否保存；不承诺精确恢复整份原始启动文件。

## 架构

```mermaid
flowchart TD
    A[AI / MCP 客户端] -->|stdio| B[MCP 工具入口]
    C[本地 CLI] --> D[单实例 Worker]
    B -->|带认证的本地 IPC| D
    D --> E[配置意图与不可变计划]
    D --> F[HCL 工程读取与离线生成]
    D --> G[任务 / 锁 / 幂等 / 恢复]
    G --> H[配置模拟器]
    G --> I[独立设备执行进程]
    I --> J[Netmiko / Comware]
    J --> K[SSH / 本地 Console Telnet]
    D --> L[独立验收与加密证据]
    L --> M[Markdown / JSON 报告]
```

配置操作经过“读取基线 → 编译差异 → 本地授权 → 锁定与重验 → 备份 → 执行 → 运行回读 → 协议/业务检查 → 保存回读”。
命令发送后失去确认时，任务进入 `needs_attention`，先核对实际状态，再决定恢复或重新规划。

## 快速开始

### DSH 原生插件安装

在 DSH 的 GitHub 插件安装入口使用：

```text
https://github.com/lockeorion01-stack/HCL-MCP.git#v0.1.8
```

包名应为 `dsh-hcl-mcp`，版本为 `0.1.8`。首次启用时自动准备托管 Python、登记配置模拟实验并注册 24 个工具。软件实验 profile 和策略需另由本地操作者登记与授权。
旧的 `HCL-MCP.git 0.0.0` 条目应更新到新版本。详情、配置和本地授权方式见 [DSH 安装指南](docs/DSH.md)。

### 源码与通用 MCP 客户端

在 Windows PowerShell 中获取代码并安装：

```powershell
git clone https://github.com/lockeorion01-stack/HCL-MCP.git
Set-Location HCL-MCP
.\scripts\bootstrap.ps1
```

脚本将校验 SHA-256 后的固定 uv 发行版放在 `.tools`，安装项目专用 Python，并按 `uv.lock` 安装所有依赖到 `.venv`。不要求全局 Python，不修改 PATH。
已有 uv 和 Python 时也可使用 `uv sync --locked --all-extras`。

初始化一个本地状态目录；`--root` 可重复指定，只允许读取这些目录下的实验文件：

```powershell
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local init --root examples
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local doctor
```

### 运行配置模拟演示

```powershell
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local demo
```

该命令只使用配置模拟器，完成计划、可信本地授权、执行、运行/保存回读和报告。输出包含 `execution_scope=demo` 和 `live_acceptance_passed=false`。
重复演示会保留状态，再次规划同一目标应没有额外配置步骤。报告路径在命令结果中。

成功结果的关键字段如下；具体任务 ID 和报告路径由每次运行生成：

```json
{
  "status": "succeeded",
  "execution_scope": "demo",
  "live_acceptance_passed": false
}
```

上述字段位于输出的 `job` 对象中。协议和流量检查需要显式加入验收意图；模拟器不能产生真实数据面的通过证据。

## 离线命令知识库

`hcl_search_commands` 从安装包内读取资料。可以按功能名、中文描述或 CLI 片段检索，无需启动 HCL 或联网搜索。DSH 默认把该工具显示为 `mcp__hcl__hcl_search_commands`，并在 MCP 服务说明中提示 Agent 优先查询本地资料。

> 两台交换机的互联口要放行 VLAN 20 和 30。请查 HCL 本地知识库，告诉我用什么命令、在哪个视图下操作、需要先检查什么。

查询会返回命令、视图、适用条件以及 H3C 手册对应的设备和版本。VLAN、Access/Trunk、单主 IPv4、静态路由、新建 OSPF 可转成结构化计划。DHCP、STP、LACP、RIP、VRRP、LLDP、ACL、NAT 等主题供查阅。资料按所引用的 Comware 7 手册整理，目标 HCL 镜像的语法以设备本地 CLI 与实际验证为准。

知识库没有相关条目时会返回 `not_covered`，可用目标设备 CLI 的 `?` 核对。调用字段见 [MCP 接口说明](docs/MCP_API.md#离线命令查询)。资料见 [command_reference.yaml](src/hcl_mcp/command_reference.yaml)。

## 使用实验清单

```powershell
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local register examples\demo.lab.yaml
$plan = .\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local plan examples\intent.yaml | ConvertFrom-Json
$plan | ConvertTo-Json -Depth 20
```

检查返回的 `steps`、`assertions`、`save`、`digest`。准备执行该计划时，使用本地 CLI 为准确计划创建一次授权：

```powershell
$planId = $plan.id
$grant = .\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local grant $planId | ConvertFrom-Json
$requestKey = [guid]::NewGuid().ToString('N')
$result = .\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local apply $planId --grant $grant.id --key $requestKey --wait | ConvertFrom-Json
$result | ConvertTo-Json -Depth 20
$jobId = $result.id
```

`grant` 输出实际 grant ID；它只授权一个精确计划，默认 30 分钟有效、最多 120 分钟、一次使用。
同一幂等键重复提交同一计划会返回原 job ID；不会重新执行。
重试同一次提交时保留原 `$requestKey`；提交新的计划时再生成新键。任务是否成功以返回的 `status` 和必选检查结果为准。

查询任务、重新验收和导出报告：

```powershell
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local job $jobId
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local checks $planId
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local report $jobId
```

需要取消尚未结束的任务，或为已结束任务创建恢复计划时：

```powershell
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local cancel $jobId
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local recover $jobId
```

恢复命令只创建新计划，不自动写入。再次检查新计划，然后通过本地 `grant` / `apply` 执行。
`cancel` 在命令边界停止，不撤销已生效配置。`stop` 会等待已接受任务结束再退出 Worker；若需取消，应先取消任务。

## 接入 MCP 客户端

Python 核心是独立的 MCP Server，DSH 原生插件只是其中一种接入入口。其他 AI Agent 可以按自身的 MCP 能力选择接入方式：

| Agent 的能力 | 接入方式 | 当前状态 |
|---|---|---|
| 支持启动本地 MCP stdio 子进程 | 配置本项目的 `command`、`args`、`env` | 已提供标准 stdio 入口；各客户端仍需实际验证 |
| 自研 Agent，能够集成 MCP Client | 通过 MCP Client 发现工具、转发调用并处理结果 | 可复用现有 Server，见下文调用约定 |
| 只接受 HTTP URL，或运行在远端且不能启动本机进程 | 需要另行实现带认证和权限控制的 HTTP / Streamable HTTP 网关 | 当前未提供，不能直接填写一个 URL 使用 |

### 从源码环境生成配置

完成上文安装、初始化和实验登记后，在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local mcp-config
```

输出是带 `mcpServers.hcl` 的 JSON 示例。客户端若使用其他 JSON 结构、TOML 或表单，按其要求填入相同的 `command`、`args` 和 `env`，不要直接覆盖已有客户端配置。
配置包含当前 Python 和状态目录的绝对路径，避免依赖 PATH；项目移动或解释器更换后应重新生成。
服务启动命令相当于 `python -m hcl_mcp --home <绝对状态目录> server`。
客户端负责启动这个子进程并通过 stdin/stdout 通信，当前服务没有浏览器访问地址。

Windows 客户端可能限制后台进程脱离其 Job Object。建议先从独立本地终端用同一状态目录执行 `doctor`，准备可持续运行的 Worker，再连接客户端；遇到 `WORKER_DETACH_UNAVAILABLE` 时按此处理。

### 复用 DSH 已安装的运行时

已经通过 DSH 安装 `dsh-hcl-mcp` 的用户，无需再克隆一份源码。在**安装该插件的 profile 目录**中执行：

```powershell
$runtime = pnpm exec hcl-mcp-dsh --prepare | ConvertFrom-Json

& $runtime.pythonExecutable -I -m hcl_mcp `
  --home $runtime.stateDir `
  mcp-config
```

`--prepare` 会准备运行时和状态，返回实际的 `pythonExecutable`、`stateDir` 与版本；将随后生成的配置填入其他支持 stdio 的 Agent。
该命令不会自动读取 DSH 设置界面中的自定义项。如果 DSH 设置了自定义解释器、状态目录、运行时目录或工程根目录，需在 `--prepare` 前分别传入对应的 `--python`、`--state-dir`、`--runtime-dir`、`--project-root`，保持一致。
默认状态目录为 `%LOCALAPPDATA%\HclMcp\dsh`；状态与运行时目录均须位于插件安装目录之外。详细设置见 [DSH 安装指南](docs/DSH.md)。

### 连接验证与自研 Agent

连接后会发现 24 个原始名称以 `hcl_` 开头的工具。客户端可能添加自己的命名空间，调用时以实际发现的名称为准。
可调用 `hcl_search_commands` 验证离线查询，再用 `hcl_inspect_environment` 核对 Worker 版本为 `0.1.8`。
直接使用 Python 配置连接时，不经过 DSH 启动器的 Worker 版本检查；若仍连到旧 Worker，待已有任务结束后，用同一状态目录的本地 CLI 执行 `stop`，再重连。

自研 Agent 的 MCP Client 需要完成初始化、`tools/list` 工具发现、将工具 schema 转成模型支持的工具定义，以及将模型调用桥接到 `tools/call` 并回传结果。保留工具的输入结构、结构化结果和错误状态。

工具均采用嵌套 `params` 对象，例如：

```json
{"name":"hcl_get_topology","arguments":{"params":{"lab_id":"example-lab"}}}
```

创建计划时 `params` 就是 `examples/intent.yaml` 对应的对象，不再嵌套一层 `intent`。
提交执行后按返回的 `job_id` 查询任务，不要把一次工具请求结束理解为设备变更已经完成。工具清单、字段和调用顺序见 [MCP 接口说明](docs/MCP_API.md)。

### 多 Agent 使用同一实验

- 管理同一批设备时，统一使用**相同版本、同一绝对状态目录和同一份实验登记 / `lab_id`**。DSH 的 `stateDir` 对应 Python CLI 的 `--home`；不同状态目录之间不会协调设备锁，同一设备也不应重复登记成多个实验来并发操作。
- 共享目录可以复用 Worker、计划、任务与实验锁，但属于同一本地用户的状态，不能据此提供多用户权限隔离。
- 实验登记、设备凭据和 `grant` 授权仍在可信本地 CLI 完成。Agent 只能使用已审阅计划的授权；切换 Agent 不会增加权限。
- 同一次提交保留原幂等键和 `job_id`。出现超时或 `needs_attention` 时先查回执与实际状态，不要换 Agent、换幂等键或换状态目录重发。

按步骤操作的说明见 [使用者指南：其他 AI Agent 接入](README_USER.md#64-接入其他-ai-agent)。

### 工具清单

| 类别 | 工具 |
|---|---|
| 软件实验任务 | `hcl_preview_lab_run`、`hcl_submit_lab_run`、`hcl_get_lab_run`、`hcl_cancel_lab_run` |
| 离线知识库 | `hcl_search_commands` |
| 环境与工程 | `hcl_inspect_environment`、`hcl_list_projects` |
| 拓扑与设备 | `hcl_get_topology`、`hcl_get_capabilities`、`hcl_inspect_device` |
| 配置规划 | `hcl_create_plan`、`hcl_get_plan`、`hcl_validate_plan` |
| 任务执行 | `hcl_execute_plan`、`hcl_list_jobs`、`hcl_get_job`、`hcl_cancel_job` |
| 验收与恢复 | `hcl_run_checks`、`hcl_create_recovery_plan` |
| 证据与报告 | `hcl_get_evidence`、`hcl_export_report` |

资源模板：`hcl://labs/{lab_id}/topology`、`hcl://plans/{plan_id}`。
流程 Prompt：`hcl_experiment_workflow`。
凭据登记、实验登记和操作授权仅由本地 CLI 提供。

## 真实 HCL 联调

1. 在本地 `init --root` 中授权实际工程目录，打开 HCL 并启动已有实验。
2. 用 `register <工程目录>` 进行只读工程检查。导入结果不包含推测的 Console/CLI 映射。
3. 按 `examples/live.lab.yaml.example` 创建真实 `.lab.yaml` 清单，填入实际接口、端点、身份和 Console 监听 PID。
4. Telnet 仅接受 loopback Console 且核对监听 PID；SSH 核对系统 known_hosts，不自动信任新主机密钥。
5. 如需凭据，运行 `credential <引用名> --username <设备用户名>`，使用隐藏输入写入 OS keyring。
6. 登记清单，通过 `hcl_inspect_device` 验证实际状态。若关联原始工程，在清单中填写 `source_ref`，登记时固化其哈希。
7. 生成并检查计划；真实写入还需本地 `grant <plan-id> --allow-live`。该选项是操作者选择试用未经完整 HCL 联调的驱动，不会自动把兼容性标记升级为已验证。

更新 Console PID 或清单时使用本地 `register <清单> --replace`；活动任务期间禁止替换。原计划因注册内容改变失效。
关联 `.net`/metadata 发生变化时返回 `PROJECT_STALE`，需重新登记和规划。

OSPF 邻接与流量检查可加入意图：

```yaml
protocol_checks:
  - device_id: r1
    router_id: 10.255.255.2
    process: 1
    area: 0
    convergence_timeout: 30
    required: true
probes:
  - device_id: r1
    source: 10.10.10.1
    target: 10.20.20.10
    count: 5
    required: true
```

流量地址必须在清单的 `allowed_test_networks` 中。模拟器会把这些协议/流量检查返回 `unknown`，必选项未通过时不会继续保存。

## 开发与验证

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check src tests scripts
.\.venv\Scripts\ruff.exe format --check src tests scripts
.\.tools\uv\uv.exe build
```

覆盖真实 stdio、共享 Worker、计划篡改、防漂移、并发去重、取消、不明写入、保存回读、OSPF 输出解析、恢复冲突和连续 10 次干净模拟配置实验。
只读 Agent 评估任务见 `evals/questions.xml`，固定夹具与验证方法见 `evals/README.md`。

实现与原设计的对应关系、进程恢复边界、错误码与待联调项见 [实现说明](docs/IMPLEMENTATION.md)。
DSH 适配检查可运行 `node --test test-dsh/*.test.mjs`、`node scripts/check-dsh-package.mjs` 和 `node scripts/check-dsh-host.mjs`。

## 项目结构

```text
src/hcl_mcp/   MCP、CLI、Worker、领域模型、计划、设备适配与证据
examples/      配置模拟器清单、配置意图和真实设备清单示例
tests/         单元、驱动契约、异常恢复、stdio 与多客户端测试
scripts/       环境安装与只读评估夹具工具
evals/         10 个只读 Agent 评估问题与答案
docs/          接口、实现边界与验证记录
uv.lock        锁定的依赖与包哈希
```

运行时的 `.hcl-mcp/`、`.demo-state/`、虚拟环境、工具运行时、日志与构建产物由 `.gitignore` 排除。
本地备份和证据目录含敏感状态，不应作为故障附件整体公开。

## 后续路线

| 方向 | 状态 |
|---|---|
| 软件核心、配置模拟闭环、MCP/CLI | 已实现并完成软件测试 |
| 目标 HCL/Comware 版本兼容矩阵 | 等待真实环境联调 |
| HCL `.net` 工程生成 | 已实现离线导入文件、布局、连线及回执 |
| HCL 原生打开与 VM 启停 | 等待真实安装验收及生命周期适配 |
| 更多配置模板与平台后端 | 后续扩展 |
| 远程 HTTP 与多用户隔离 | 后续独立设计 |

## 设计参考

前期方案调研参考了 [MCP_HCL](https://github.com/cheese-sansan/MCP_HCL)、[dsh-HCL-mcp](https://github.com/yzd098776/dsh-HCL-mcp) 和 [NetPilot MCP](https://github.com/czgreg/netpilot-mcp)。
本项目独立实现核心；参考项目的能力和测试结论不自动成为本项目的兼容性声明。

问题反馈请通过本仓库 Issues，并提供脱敏后的版本、复现步骤与相关错误码。
