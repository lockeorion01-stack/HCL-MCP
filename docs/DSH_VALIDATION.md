# DSH 原生适配验证记录

## 1.1.0 Agent 绘图验收 — 2026-12-03

DSH 0.2.2-rc.5 分别加载源码和 npm 归档，均能发现 25 个工具，系统提示中包含中文绘图指引。办公网请求仅提供设备和逻辑连线，端口和坐标由插件自动分配；预览、生成和独立校验均通过。25 台设备和 34 条显式链路的回归也通过。

本次 Agent 另通过标准 MCP stdio 选择设备并提交连线，在生成的 .net 中逐端口核对了 4 台设备、3 条链路，并检查了 SVG。宿主自动测试直接调用工具，DSH 对话模型对自由文本的选工具效果仍待端到端检验。HCL 5.10.4 桌面打开、保存、重开仍待目标机实测。Python 156 项和 Node 27 项回归通过。

## 1.0.0 工程生成和按路径校验 — 2026-12-03

- Windows x64 的 DSH 0.2.2-rc.5 分别加载源码与 npm 打包产物。两次都发现 25 个工具，并通过 MCP 预览、生成、独立校验了 5.10.4 的 25 台设备和 34 条双向链路。源码与归档使用不同的托管 Python 目录，沿用软件实验的 36 项检查。
- 使用日志中的模块三设备名与布线关系，通过本地 CLI 对实际交付的 .net 逐设备、逐端口比对。错误父节返回 DEVICE_PARENT_INVALID，在维持设备与链路数量时交换端口返回 TOPOLOGY_MISMATCH。单独的 .net 也可校验。
- Python 全量 153 项、Node 全量 27 项通过。Ruff、锁文件和 npm 打包清单检查通过。本轮完成离线文件和插件宿主验收，HCL 5.10.4 桌面打开、保存、关闭并重开仍待目标机实测。

本机回执位于 `.hcl-mcp/acceptance-1.0.0/` 下的 `validation.json`、`dsh-source.json` 和 `dsh-packed.json`。按路径复核的用法见 [原生工程生成与校验](NATIVE_PROJECTS.md)。

## 0.1.8 工程健壮性修复 — 2026-12-03

- Python 全量回归 **133 passed**，新增 11 项工程回归；Node **27 passed**；Ruff 静态与格式检查通过。
- 确认并修复损坏 `project.json` 顶层和 `projectInfo` 导致工程列表失败、旧登记缓存缺少坐标、manifest 登记缺少原生连线、替换登记残留旧拓扑，以及缺失输出父目录返回内部错误的问题。
- 修复 SVG 长文本裁切及并行连线重叠。Chrome 实际渲染 64 字符设备名、300 字符中英文注释和横纵双链路，41 个文本元素与 4 条曲线的浏览器边界检查均在视口内；原生注释回读保持原文。
- Windows x64 / DSH **0.2.2-rc.5** 的源码与实际 npm 归档均通过托管 Python 验证：24 个工具、原生工程生成/回读、损坏工程隔离、明确的输出目录错误、拒绝覆盖、离线查询、本地授权、配置模拟、软件实验 **36 项检查**、启动重试和同一 Worker 卸载重载。
- 归档验证使用全新运行目录，实际 Python 模块来自归档安装出的 site-packages；源码与归档的运行时指纹均为 `2bb02f7a4eb6ffdbf173bf82`。
- npm 文档改用明确清单，Python 源码包显式排除本地规划稿；在保留该未跟踪文件的工作区直接打包时也确认排除。此前正式 0.1.7 归档来自干净 Git 快照，未包含该稿件。
- 实际 npm 包为 56 个文件，wheel 与源码分发包均包含工程生成模块和离线命令库；本地状态、密钥及规划稿不进入归档。

本机回执为 `.hcl-mcp/dsh-v018-host-check.json`、`.hcl-mcp/dsh-v018-packed-host-check.json`，SVG 检查为 `.hcl-mcp/v018-svg-audit/metrics.json`。HCL GUI 导入、镜像运行与 VM 启停仍缺少真实宿主证据，不能由本轮软件测试推断通过。

## 0.1.7 原生工程生成 — 2026-12-03

- Python 全量回归 **122 passed**，包括新增 20 项工程测试；Node **27 passed**；Ruff 静态和格式检查通过。
- 工程测试覆盖固定真实样例中的 `.net` 格式事实、双向连线、唯一 ID/MAC、坐标和注释序列化、64 台设备布局、摘要失效、拒绝覆盖、并发单赢家、越权根/目录链接、失败清理和序列化结果不符时拒绝发布。
- CLI 与 MCP 均完成型号目录、拓扑预览、精确摘要生成及回读；本地登记后能读取原生设备坐标，CLI 接口映射仍保持显式登记。
- Windows x64 / DSH 0.2.2-rc.5 托管环境发现 **24 个工具**，通过原生工程生成和重复覆盖拒绝；原有离线查询、配置模拟、软件实验 36 项检查、初次连接重试以及同一 Worker 卸载重载均通过。
- 实际 npm 归档解压后，在全新托管运行目录重新安装 Python 和依赖，确认新工具及上述流程同样通过；新模块来自归档安装到该目录的 site-packages。Python wheel 和源码分发包也包含新模块与命令知识库，未包含本地未跟踪规划稿。
- 格式观察固定到公开真实 HCL `.net` 工程；目录限定为 5 个已观察型号和端口子集，未分发设备镜像或第三方业务配置。生成 `structure_verified=true` 不会提升 `gui_open_verified` 或 `hcl_runtime_verified`，后二者保持 false。

源码与归档宿主回执分别为 `.hcl-mcp/dsh-v017-host-check.json`、`.hcl-mcp/dsh-v017-packed-host-check.json`，均不进入发布包。生成指南与输入样例见 [原生工程生成](NATIVE_PROJECTS.md)。本机未找到可运行的 HCL 安装，尚未完成厂商 GUI 导入或镜像运行验收；独立软件实验驱动仍为 test。

## 0.1.6 初次连接重试修复 — 2026-12-03

- Python 全量回归 **102 passed**；Node **27 passed**，其中新增 7 项覆盖初次失败后的等待、工具同步完成、永久失败、总启动预算和卸载取消。
- Windows x64 / DSH 0.2.2-rc.5 的实际桥接器已复现旧策略缺陷：SDK 的两种协议握手均提前断开后，`failOnStartupError=true` 使 Fiber 回滚，已安排的 supervisor 重连被取消。
- 使用同一故障注入服务验证新版连接适配器：初次连接失败后自动恢复，且只有测试工具注册完成才结束插件启用；持续退出的服务在有限次数后返回 `MCP_STARTUP_FAILED`，没有假成功或残留测试工具。
- 源码与实际打包后解压的插件均通过托管 Python 宿主验证：21 个工具、离线查询、本地授权、模拟任务、软件实验 36 项检查，以及卸载重载后同一 Worker 继续服务。
- 安装包必须包含 `dsh/connection.mjs`；本地状态、密钥、数据库、字节码及未跟踪的无人值守规划稿未进入发布归档。

本机源码与归档回执分别为 `.hcl-mcp/dsh-v016-host-check.json` 和 `.hcl-mcp/dsh-v016-packed-host-check.json`。测试使用隔离 profile，未修改活动 profile、未调用在线模型或真实 HCL。此修复解决初次失败后重连被取消的路径，不替代对导致进程持续退出的依赖、权限或 Worker 版本冲突的诊断。真实 HCL 生命周期仍未启用。

## 0.1.5 软件实验编排 — 2026-12-03

0.1.5 已完成只读运行环境预检、类型化 profile/场景/任务、模板副本与漂移检查、有限场景授权、事务提交与资源占用、后台执行、取消、阶段加密回执、软件冷重开复验、报告和重启隔离。新增四个 MCP 工具，合计 21 个；v0.1.4 的 17 个工具保持兼容。

- Python 全量回归：**102 passed**；Node 适配器：**20 passed**。
- 包含旧计划固定摘要、旧授权执行、路由解析与必选检查、并发幂等/次数消费、策略失效、准备阶段取消、报告阶段取消、冷重开失败和报告写入失败测试。
- 真实 CLI 与 MCP stdio 已验证 profile 登记、本地授权、提交、分页，以及客户端退出后同一 Worker 完成实验。
- 跨进程崩溃测试确认：在合成启动动作发出后结束测试 Worker，新 Worker 将动作标为 unknown、任务标为 needs_attention，没有自动重放。
- Windows x64 / DSH 0.2.2-rc.5 托管宿主已验证 21 个工具、离线查询、原配置流程、软件实验 36 条初次/重开检查与同一 Worker 的卸载重载。
- 从当前代码快照实际打包、解压后，归档插件在托管 DSH 宿主中也通过上述验证；维护脚本、新模块、示例和文档均在包内，本地无人值守规划稿未进入归档。

软件实验始终标记 test / test_observations_only / hcl_runtime_verified=false。原生 HCL profile 即使存在可执行文件，也不能授权或提交生命周期操作。实验结果来自合成观测回放；本轮没有连接真实 HCL、调用在线模型或更改活动 DSH profile。

本机源码与归档回执分别为 `.hcl-mcp/dsh-v015-host-check.json` 和 `.hcl-mcp/dsh-v015-packed-host-check.json`，均不进入安装包。运行示例与剩余边界见 [软件实验任务](LAB_RUNS.md)。

## 0.1.4 运行时升级修复 — 2026-12-02

以下结果针对 0.1.4 的运行时升级修复；`v0.1.3` 标签不包含这些改进，其他机器上的已安装插件需要单独更新。

| 检查 | 实际结果 |
|---|---|
| 软件回归 | 62 项 Python 测试、20 项 Node 测试通过；Ruff 静态与 36 个 Python 文件格式检查通过 |
| 旧服务迁移 | 受控 Worker 返回 0.1.2 时新版准备被拒绝；独立停止确认退出后准备新版，真实 MCP stdio 发现 17 个工具并完成中文 Trunk 查询 |
| 维护不依赖应用 | 使用仅有 0.1.2 版本桩、未安装应用依赖的独立 Python，以及损坏 marker 的缓存目录，均可停止测试 Worker；保留原根目录授权、IPC 密钥和 marker |
| 就绪与修复契约 | 当前目录 marker 损坏可触发修复；关闭自动准备时拒绝修改；知识库缺失触发重装，验证失败不发布新就绪标记。历史目录保持原样 |
| 停止与认证 | 错误 IPC 密钥不会停止 Worker；单实例锁未释放时不能返回停止成功 |
| 客户端生命周期 | 官方 MCP 客户端关闭后核对同一服务 PID 仍在；受限 Windows Job Object 启动失败时不降级到客户端所属 Worker |
| DSH 实际宿主 | Windows x64、DSH 0.2.2-rc.5、托管 Python：17 个工具、离线查询、本地授权、模拟任务、报告和卸载/重载均通过；重载前后 Worker PID 相同 |
| 安装包预检查 | 维护脚本在包中；排除运行状态、密钥、数据库和维护测试生成的 Python 字节码 |
| 实际归档入口 | npm 实际打包并解压后，以归档中的插件和托管 Python 重跑 DSH 宿主验证；17 个工具、离线查询、模拟任务及同一 Worker 重载均通过 |

升级测试中的 0.1.2 响应与极简 Python 安装用于验证旧 IPC 契约和无依赖维护路径，不代表已连接用户报告中的机器。DSH 宿主测试使用专用临时 profile，未修改活动 profile、未调用模型或真实 HCL。

实际宿主回执位于本机 `.hcl-mcp/dsh-v014-host-check.json` 和 `.hcl-mcp/dsh-v014-packed-host-check.json`。这些文件不进入安装包；安装与诊断顺序见 [更新与常见问题](DSH.md#6-更新与常见问题)。

## 0.1.3 离线命令知识库

2026-12-02 在 Windows x64 和 DeepSeek Harness 0.2.2-rc.5 验证。

| 检查 | 实际结果 |
|---|---|
| Python 与 Node 回归 | 54 项 Python 测试、13 项 Node 测试通过 |
| 安装包 | npm 归档、Python wheel 和源码分发包均包含命令资料 |
| DSH 调用 | 隔离 profile 安装 npm 归档后，托管 Python 注册 17 个工具，可用中文查询 Trunk，并将 DHCP 标为仅供查阅 |
| Agent 指引 | DSH 组装的系统提示包含优先查本地命令库的说明 |
| 配置流程 | 配置模拟任务、授权检查、报告及卸载与重新加载均通过 |

检索验证通过 MCP 客户端和 DSH 工具服务完成。模型自主选择工具与真实 HCL 镜像仍待验证。

## 0.1.2 原生适配

验证日期为 2026-12-02。

| 层级 | 结果 |
|---|---|
| Python 核心 | 53 项回归测试通过；编译器版本保持 0.1.0，未改变既有配置模板 |
| Node 适配器 | 13 项测试通过 |
| npm 元数据 | 包名 dsh-hcl-mcp、版本 0.1.2、ESM 入口、bin 和 dsh.bundle.patch 完整 |
| 包内容 | 必需 Python 源码与 uv.lock 齐全；排除缓存、字节码、密钥、数据库与运行状态 |
| 托管环境 | 实际校验 uv 归档、安装 Python 3.12.16 和锁定依赖；非 editable 安装 |
| DSH 版本门槛 | 0.2.2-rc.5 通过，不匹配版本会被阻止 |
| 源码入口 | 在隔离 profile 中通过实际 DSH 工具服务与 NativeToolExecutor 调用 |
| 安装包入口 | npm 打包后用 pnpm 安装，托管 Python 下通过同一宿主验证 |
| 工具注册 | 16 个 mcp__hcl__hcl_* 工具；无 grant 自我授权工具 |
| 授权边界 | 无 grant 的执行返回 GRANT_REQUIRED；本地授权后配置模拟任务成功 |
| 报告 | 从 DSH 工具调用导出实际模拟任务报告 |
| 生命周期 | 卸载后工具数为 0；重新加载后恢复相同 16 个工具名称 |
| 旧 Worker | 0.1.0 Worker 会被版本检查阻止正常接入；可信 CLI stop 可停止旧实例 |

原始测试结果保存在本地 `.hcl-mcp/dsh-host-check.json`、`.hcl-mcp/dsh-packed-host-check.json` 和托管准备回执中。这些文件含本机路径，不放入公开安装包。

## 设计边界

DSH 适配层复用官方 MCP 桥接器。实验登记、凭据、计划授权、幂等、未知写入和恢复仍由现有 Python 核心负责，不重复实现或跳过这些规则。

托管解释器、缓存和状态不写入 npm 包目录；已有实验文件不覆盖，已有状态授权范围不静默扩大。准备失败不会输出 MCP 就绪的成功结论。

验证使用桌面版所带 Electron/Node、Cordis、ToolsService 和 NativeToolExecutor，但 profile、任务和数据为测试专用。未修改现有 profile，未调用模型，未操作真实 HCL 设备。

## 重现

在源码目录执行：

```powershell
node --test test-dsh/*.test.mjs
node scripts/check-dsh-package.mjs
node scripts/check-dsh-host.mjs
```

使用已安装 npm 包和托管环境重现宿主验证：

```powershell
node scripts/check-dsh-host.mjs --plugin-root '安装后的 dsh-hcl-mcp 绝对目录' --managed --report '.hcl-mcp/dsh-packed-host-check.json'
```

宿主脚本使用 Windows 上默认安装的 DeepSeek Harness 路径，测试结束会停止其专用 Worker 并清理自行创建的临时 profile；不会替换真实 profile。
