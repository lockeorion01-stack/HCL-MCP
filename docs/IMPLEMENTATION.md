# 设计落地说明

核心设计始于版本 0.1.0；原生工程能力更新至 1.0.0，2026-12-03。本文区分源代码实现、模拟/契约测试和真实设备验收。

## 状态矩阵

| 设计能力 | 代码状态 | 验证范围 |
|---|---|---|
| MCP/CLI/独立 Worker | 已实现 | Windows stdio、命名管道、双客户端测试 |
| Lab/Plan/Job/Check/Evidence | 已实现 | schema、持久化、状态与分页测试 |
| HCL 工程只读识别 | 已实现观察格式子集 | 合成工程解析、对称链路与原文不变测试 |
| 受限 Comware 编译器 | 已实现 | 独立 CLI 输出样例、配置模拟器 |
| 真实设备适配器 | 已实现、默认需本地授权 | 驱动契约、身份/端口检查；未实际连接 HCL |
| 计划、锁、幂等与防漂移 | 已实现 | 并发提交、篡改、人工改配置回归测试 |
| OSPF/Ping/启动配置检查 | 已实现有限解析器 | 输出回放、模拟器 unknown 与保存失败测试 |
| 语义恢复 | 已实现受支持目标 | 正常、未知写入与人工冲突测试 |
| 原生 `.net` 工程生成 | 已实现离线导入文件 | 3.0.1、5.10.4 版本目录，布局、双向连线、指定文件的独立校验与 DSH 调用；GUI 打开未验证 |
| 在线画布、VM 启停 | 未开放 | 等待实际 HCL 环境完成 P0/P2 |
| 真实 HCL 完整验收 | 未完成 | 不将任何模拟测试计为通过 |
| 远程/多用户 HTTP | 未实现 | 首版本地同用户 stdio |

## 进程与持久化

MCP 入口只调用白名单 RPC，不直接执行设备命令。本地 Worker 为同一状态目录的单实例，Windows 使用带挑战认证的 AF_PIPE；IPC 密钥、数据库和证据目录限制当前用户及 SYSTEM。
管道地址由状态目录派生，多个客户端复用同一 Worker。非 Windows 有 AF_UNIX 实现分支，但本次主要验证环境为 Windows。

每个真实设备动作使用独立、可终止的 Python 子进程。父进程先写 PID/create_time 记录，再发送命令请求；超时后 kill 并 wait，再将写操作标为 unknown。
Worker 重启先核对并结束之前登记的设备子进程，随后将未结束任务标为 needs_attention，绝不自动重放。

SQLite 使用 WAL、FULL 同步和事务。提交时把 grant 消耗、幂等记录和 queued job 一次提交；同实验串行，不同实验最多 4 个任务执行。首版单实验内设备步骤按计划依赖顺序执行，尚未优化为设备级并行。

## 执行契约

1. 模型只能提交结构化意图；物理接口必须来自登记与真实回读，不猜测接口。
2. 计划哈希覆盖编译器版本、Lab 修订、基线、命令、断言、保存与检查策略。
3. 本地 CLI 创建精确计划授权，MCP/RPC 不提供授权或实验登记方法。
4. 获得实验文件锁后重验基线并加密备份，然后才发送配置。
5. 每个步骤写 sent 日志，成功回执后改为 confirmed；写入不明则 unknown/needs_attention。
6. 配置、协议、业务和保存分别检查；任何必选项非 passed 都不能给完整成功结论。
7. 恢复反向补偿已确认或不明步骤；目标既非变更前也非变更后时拒绝覆盖。

同一 OS 用户拥有任意 shell/文件写权限时，能够修改本地程序和授权库；本地 grant 机制约束的是 MCP 入口，不是对 OS 用户的隔离。
实验锁只协调本平台，无法锁住用户在其他终端的人工配置；真实联调应避免并发人工操作。执行前漂移会阻断，执行过程中外部修改仍需要通过回读和冲突处理发现。

## 模板与解析限制

- IPv4 仅支持单主地址，静态路由仅支持单个直接下一跳和 preference。
- OSPF 仅创建新进程或验证完全相同的目标，不修改已有进程的未知参数。
- 邻居解析针对带 Process/Area/Router ID/Address/State 的 verbose 输出。未知格式返回 unknown。
- 不修改管理凭据、管理协议、设备名称或整份配置，不提供公共 raw CLI / shell 工具。
- 模拟器维护运行与启动配置状态，不实现数据面或路由协议；不能产生真实邻接或 Ping 成功。
- `live_acceptance_passed` 保持 false，直至有明确的真实 HCL 完整验收流程，不能因单次设备读回自动置 true。

## 错误码

| 错误码 | 含义/下一步 |
|---|---|
| NOT_INITIALIZED | 先在本地初始化状态与授权工程根目录 |
| PATH_DENIED | 文件不在本地授权目录；不要扩大到整个磁盘 |
| PROJECT_FORMAT | 工程不属于已支持格式或引用不一致 |
| PROJECT_STALE | 工程文件改变；重新登记并生成计划 |
| DEVICE_UNBOUND | 尚未登记可靠的 Console/SSH 绑定 |
| CONSOLE_OWNER_MISMATCH | 监听 PID 改变；核对真实设备归属 |
| IDENTITY_MISMATCH | 系统名或版本不符合登记 |
| INTERFACE_MAPPING_UNVERIFIED | 实际配置未发现登记接口 |
| UNSUPPORTED_STATE / UNSUPPORTED_MUTATION | 当前解析/修改子集不覆盖该状态 |
| LAB_BUSY | 等待当前任务或查询结束 |
| PLAN_STALE / PLAN_CORRUPT | 基线变化或计划被修改；重建计划 |
| GRANT_REQUIRED / GRANT_SCOPE / GRANT_EXPIRED / GRANT_USED | 在本地为准确计划建立新授权 |
| IDEMPOTENCY_CONFLICT | 键已对应另一计划；不要复用 |
| WRITE_UNKNOWN | 命令可能生效；先回读与恢复，禁止直接重试 |
| VERIFICATION_FAILED | 运行、协议或业务必选检查未通过 |
| RECOVERY_CONFLICT | 目标有第三种状态；需核对人工变更 |

## 真实 HCL 验收清单

- 记录 Windows、HCL、Comware 镜像、设备型号、SDK 与依赖锁版本。
- 确认真实工程 `.net` / metadata 与已观察格式一致，保留未支持字段样本。
- 核对 Console PID、提示符、设备名称、版本和实际接口。
- 实测分页、登录向导、模式切换、命令失败和保存交互。
- 在隔离实验中测试 VLAN/trunk、IPv4、静态路由、新 OSPF、邻接与指定源 Ping。
- 分别验证运行、启动配置，获授权时再进行重启复验。
- 测试断线、子进程超时、Worker 崩溃与恢复，不以重新下发代替状态确认。
- 完成连续实验并保留独立证据后，再更新公开兼容矩阵。

## 参考来源与依赖

工程格式研究参考 yzd098776/dsh-HCL-mcp 的 `5ba6bb1bd1e71bba6e44860382f243e03e0466da` 提交，其公开许可证为 MIT。
本仓库按设计独立实现核心，不整体复制或合并上游服务。格式观察不意味着获得 HCL 官方格式保证。

MCP 接口使用 modelcontextprotocol/python-sdk v2.3.0 的 MCPServer；不混用 v1 FastMCP 教程或第三方同名包。
所有实际解析的依赖、版本及包哈希记录于 `uv.lock`，第三方包保留其原始许可证。
