# HCL-MCP

**HCL MCP Workbench** 是面向 H3C HCL 网络实验的本地自动化工作台，将工程读取、Comware 配置规划、受控执行和实验验收接入 MCP 客户端。

项目采用独立核心与平台适配器结构，提供 CLI 和 MCP 两种入口。首版优先覆盖“已有工程、设备已启动”的配置管理流程。

**第一次使用请先阅读 [使用者指南](README_USER.md)**：按实际操作顺序介绍安装、演示、计划执行、MCP 接入、真实设备联调和常见问题。

**DSH 用户请使用 [原生插件安装指南](docs/DSH.md)**。0.1.2 已增加 GitHub 插件入口和按需准备 Python 的启动器；已验证 DeepSeek Harness 0.2.2-rc.5。

| 项目 | 当前版本/范围 |
|---|---|
| 项目版本 | `0.1.2` |
| 运行环境 | Python `3.12+`；主要验证环境为 Windows x64 |
| MCP SDK | 官方 Python SDK `mcp==2.3.0` |
| 接入方式 | DSH 原生插件 / 本地 stdio + 单实例 Worker |
| 软件测试 | Python 53 项、Node 11 项；[DSH 适配验证](docs/DSH_VALIDATION.md) |
| 真实 HCL 验收 | 尚未完成，兼容性保持 `unverified` |

**演示后端只模拟配置状态。真实 HCL、协议与业务连通性必须有独立观测，不能由演示通过推断。**

[快速开始](#快速开始) · [架构](#架构) · [MCP 接入](#接入-mcp-客户端) · [真实设备联调](#真实-hcl-联调) · [开发与验证](#开发与验证)

## 已实现

- 16 个 MCP 工具、2 个资源模板、1 个实验工作流 Prompt，结构化输入/输出。
- stdio 入口与单实例后台 Worker 分离。多个客户端通过带认证的本地命名管道共享 Worker。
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

HCL 新工程生成、画布操作、VM 创建和启停仍标为 `unverified`，未注册假成功的写工具。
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
    D --> F[HCL 工程只读适配器]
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
https://github.com/lockeorion01-stack/HCL-MCP.git#v0.1.2
```

包名应为 `dsh-hcl-mcp`，版本为 `0.1.2`。首次启用时自动准备托管 Python、登记配置模拟实验并注册 16 个工具；不会自动授权或执行设备变更。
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

```powershell
.\.venv\Scripts\python.exe -m hcl_mcp --home .hcl-mcp\local mcp-config
```

复制输出到支持 stdio 的客户端。配置包含当前项目 Python 的绝对路径，避免依赖 PATH。
服务启动命令相当于 `python -m hcl_mcp --home <绝对状态目录> server`。

工具均采用嵌套 `params` 对象，例如：

```json
{"name":"hcl_get_topology","arguments":{"params":{"lab_id":"example-lab"}}}
```

创建计划时 `params` 就是 `examples/intent.yaml` 对应的对象，不再嵌套一层 `intent`。
工具清单和调用顺序见 [MCP 接口说明](docs/MCP_API.md)。

### 工具清单

| 类别 | 工具 |
|---|---|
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
| HCL 工程生成、原生打开与 VM 启停 | 原型验证后接入 |
| 更多配置模板与平台后端 | 后续扩展 |
| 远程 HTTP 与多用户隔离 | 后续独立设计 |

## 设计参考

前期方案调研参考了 [MCP_HCL](https://github.com/cheese-sansan/MCP_HCL)、[dsh-HCL-mcp](https://github.com/yzd098776/dsh-HCL-mcp) 和 [NetPilot MCP](https://github.com/czgreg/netpilot-mcp)。
本项目独立实现核心；参考项目的能力和测试结论不自动成为本项目的兼容性声明。

问题反馈请通过本仓库 Issues，并提供脱敏后的版本、复现步骤与相关错误码。
