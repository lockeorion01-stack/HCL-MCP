# 软件实验任务指南

适用于 **HCL-MCP 1.0.0**，2026-12-03。源码与 DSH 托管环境均可运行软件实验任务，下方示例使用源码专用解释器。当前提供软件任务编排和真实 HCL 环境的只读预检；原生工程启停、真实冷重开和无人值守宿主接管仍未启用。独立的离线工程生成功能见 [原生工程生成](NATIVE_PROJECTS.md)。

## 代码范围

- `hcl_runtime.py`：类型化运行环境档案、只读文件/版本预检、明确标记的软件测试驱动。
- `lab_project.py`：授权目录中的独立模板副本、内容摘要、漂移与路径检查。
- `lab_scenarios.py`：版本化 `ospf-pair/1`，包括拓扑、配置意图与合成观测。
- `lab_models.py`：请求、动作和持久化任务模型，限制测试任务的验证范围标记。
- `lab_runs.py`：事务提交、有限授权、幂等、资源占用、后台执行、取消、报告与中断隔离。

Worker 为实验任务使用独立线程池，配置子任务继续执行现有备份、计划、授权、基线与验收逻辑；不持有同一把实验锁再排队等待子任务。整个软件流程不访问真实设备，不启动 HCL 或虚拟机。

## 从 CLI 跑通软件流程

在项目根目录打开独立的本地 PowerShell。下面初始化一个单独的测试状态，不使用 DSH 活动 profile。`init` 仅首次执行，已有状态无需重新初始化。

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$labRoot = Join-Path $env:LOCALAPPDATA 'HclMcp\software-labs'
$runRoot = Join-Path $labRoot 'runs'
$state = Join-Path $env:LOCALAPPDATA 'HclMcp\software-state'
New-Item -ItemType Directory -Force -Path $labRoot, $runRoot | Out-Null
& $python -m hcl_mcp --home $state init --root $labRoot

$profilePath = Join-Path $labRoot 'runtime.json'
@{id='software-test'; driver='test'; run_root=$runRoot} |
  ConvertTo-Json | Set-Content -Encoding UTF8 $profilePath
& $python -m hcl_mcp --home $state lab-runtime register $profilePath
& $python -m hcl_mcp --home $state lab-runtime inspect software-test

$preview = & $python -m hcl_mcp --home $state lab-run preview --profile software-test | ConvertFrom-Json
$preview | ConvertTo-Json -Depth 20
$policy = & $python -m hcl_mcp --home $state lab-run authorize `
  --profile software-test --allow-test-driver | ConvertFrom-Json
$requestKey = [guid]::NewGuid().ToString('N')
$run = & $python -m hcl_mcp --home $state lab-run submit `
  --profile software-test --digest $preview.request_digest `
  --policy $policy.id --key $requestKey --wait | ConvertFrom-Json
$run | ConvertTo-Json -Depth 20
& $python -m hcl_mcp --home $state lab-run status $run.id --limit 100
```

预期软件结果为 `status=succeeded`，36 条初次与重开后检查，以及 JSON/Markdown 报告路径。`--wait` 的初始结果默认只返回 25 条检查，使用 `status --limit 100` 或分页读取全部内容。结果必须同时保留 `execution_scope=test`、`test_observations_only=true`、`hcl_runtime_verified=false`，不能当作真实 HCL 验收。

测试场景固定为两台合成路由器、一条互联链路和两个逻辑测试地址。OSPF、路由和 Ping 来自明确标记的合成观测回放；普通 `demo` 后端依旧不模拟协议和流量，默认返回 unknown。

## 授权、保留和异常

`authorize` 默认 30 分钟、一次提交尝试。可以设置 `--minutes`（1–1440）和 `--max-runs`（1–100）。策略摘要绑定场景内容、profile、模板及 `--retention`；保留策略改变后需重新预览与授权。相同幂等键与相同请求返回原 run_id，不再次消耗次数；同键不同请求返回冲突。

```powershell
& $python -m hcl_mcp --home $state lab-run cancel $run.id
& $python -m hcl_mcp --home $state lab-run revoke $policy.id
& $python -m hcl_mcp --home $state lab-run release $run.id
```

成功任务默认停止测试资源并释放 profile；`--retention retain` 会保留资源及占用，必须经本地 release 确认停止后才能再次使用。失败、取消或结果不明时，已启动资源保留供复核。release 仅处理指定 run_id 的软件测试资源，不提升原任务的成功状态。

每个动作持久化 prepared/sent/confirmed/unknown 回执。退出请求在动作边界生效；子配置任务会收到取消请求。Worker 重启将未完成任务设为 needs_attention，保留资源归属，不自动重试写入。检查点自动续跑、开机自启动和真实宿主恢复仍待实现与实测。

软件任务预算为 300 秒。配置或必选协议/路由/流量检查未通过时不保存；重开检查和报告写入失败也不能产生成功终态。资源状态和最终完成结果以任务 API/CLI 为准。

## 模板与真实环境预检

profile JSON 示例见 `examples/test-runtime.json.example` 和 `examples/hcl-runtime.json.example`。路径必须改成实际绝对路径，运行根目录及模板必须已在本地 Settings 授权范围内且存在。模板与运行目录不能互相包含；模板中的链接、junction、超过 2048 个文件或总计 512 MiB 的资产会被拒绝。注册后模板变化需先重新核对并登记。

软件驱动可以复制模板并验证原文不变，产物明确标为 `test-bundle`。这不是原生 HCL 工程生成器，也不声明支持完整设备磁盘的复制与注册。

`lab-runtime inspect` 可以只读列出 OS、候选 HCL 路径、显式配置的可执行文件版本和镜像文件存在性。文件存在和读到版本不代表镜像或启停接口兼容。`driver=hcl` 始终返回原生生命周期 unverified / ready=false，授权和提交会返回 `LIFECYCLE_UNVERIFIED`，不会执行文件或启停设备。原有手工登记设备的 live 配置入口仍遵循逐计划授权，与本软件编排入口分开。

## MCP

0.1.5 在 v0.1.4 的 17 个工具基础上增加 preview、submit、get、cancel 四个实验入口；0.1.7 再增加三个离线工程入口，1.0.0 增加一个独立文件校验入口，合计 25 个。所有参数仍嵌套在 `params` 中。profile 登记、authorize、revoke、release 均无 MCP/RPC 写入口。完整字段见 [MCP_API](MCP_API.md)。
