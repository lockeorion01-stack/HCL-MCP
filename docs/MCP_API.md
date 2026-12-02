# MCP 接口

所有工具输入均为 `{"params": {...}}`。返回结构化 JSON；业务错误使用 MCP is_error=true 和稳定错误码。
协议使用 SDK 的标准字段与协商机制。17 个工具均有注解与输出 schema。

| 工具 | params |
|---|---|
| hcl_search_commands | `query="", limit=4, offset=0` |
| hcl_inspect_environment | `{}` |
| hcl_list_projects | `limit=25, offset=0` |
| hcl_get_topology | `lab_id` |
| hcl_get_capabilities | `lab_id` |
| hcl_inspect_device | `lab_id, device_id` |
| hcl_create_plan | `lab_id, devices, save=true, probes=[], protocol_checks=[]` |
| hcl_get_plan | `plan_id` |
| hcl_validate_plan | `plan_id` |
| hcl_execute_plan | `plan_id, plan_digest, grant_id, idempotency_key` |
| hcl_list_jobs | `lab_id=null, limit=25, offset=0` |
| hcl_get_job | `job_id, limit=25, offset=0` |
| hcl_cancel_job | `job_id` |
| hcl_create_recovery_plan | `job_id` |
| hcl_run_checks | `plan_id` |
| hcl_get_evidence | `evidence_id, offset=0, limit=12000` |
| hcl_export_report | `job_id` |

设备意图字段见 `examples/intent.yaml`；schema 拒绝额外参数。不会接受 `approved=true`、任意 shell 或用户提供的命令列表。

## 常规调用顺序

1. `hcl_list_projects` 找到已登记实验；未登记时由本地 CLI 处理。
2. `hcl_get_topology` 与 `hcl_get_capabilities` 确认实验、设备 ID 和支持范围。
3. `hcl_inspect_device` 核对设备身份与接口，获得脱敏可读证据引用。
4. `hcl_create_plan` 编译配置意图并查看命令和验收断言。
5. `hcl_validate_plan` 检查漂移；本地 CLI 为该计划创建 grant。
6. `hcl_execute_plan` 提交并获得 job_id。该返回仅证明提交完成。
7. `hcl_get_job` 查询到终态，逐页读取检查和 journal。
8. 对 unknown 先读取证据，再考虑 `hcl_create_recovery_plan`；不重复发送原始命令。
9. `hcl_export_report` 导出实际检查结果，不提升验证范围。

## 离线命令查询

在解释 HCL 命令或创建配置计划前，先用 `hcl_search_commands` 查询随包安装的 Comware 7 资料。工具可独立于实验和 Worker 查询，完全通过本地文件返回结果。

```json
{"name":"hcl_search_commands","arguments":{"params":{"query":"交换机互联要放行 VLAN 20 和 30","limit":1}}}
```

`query` 接受中英文功能名和 CLI 片段，最长 160 个字符。留空会分页列出主题，`limit` 接受 1–10，`offset` 从 0 开始。结果包含 `items`、`total` 和 `next_offset`。没有匹配条目时返回 `match_status: "not_covered"`。

条目中的 `commands` 提供语法和视图，`prerequisites`、`example`、`verification` 和 `notes` 提供操作上下文。`sources` 标明依据的厂商手册、适用型号和版本。`hcl_image_compatibility` 为 `unverified`，需要核对目标镜像。

| `automation` 值 | 用法 |
|---|---|
| `plan_template` | 按 `intent_fields` 和登记实验的能力构造 `hcl_create_plan` 的结构化意图 |
| `workflow` | 对应现有查询、验收或配置保存流程 |
| `reference_only` | 查阅命令语法、视图和注意事项 |

`COMMAND_REFERENCE_UNAVAILABLE` 表示安装包里的资料文件缺失或损坏，应重新安装对应版本。

## 分页与状态

普通列表返回 `items,total,next_offset`。`hcl_get_job` 将 journal、checks、evidence_refs 分别分页，三者使用同一输入 offset/limit，并分别返回 next_offset。
Evidence 的 offset/limit 是脱敏文本字符，不是原始密文字节。原始证据加密保存，不通过 MCP 返回明文凭据。

任务终态：succeeded、failed、partial、cancelled、needs_attention。
检查状态：passed、failed、unknown；未运行的检查不产生通过记录，任务 journal/saves 与 error 说明停止位置。
恢复计划带 recovery_of；执行前需要独立授权。幂等只防止同一提交重复创建任务，不承诺设备命令 exactly-once。

## 资源与 Prompt

- `hcl://labs/{lab_id}/topology`：登记或工程文件拓扑，不代表实时链路。
- `hcl://plans/{plan_id}`：只读不可变计划。
- `hcl_experiment_workflow(lab_id)`：组织上述流程，不授予任何权限。

## 客户端与服务边界

本版本只开放本地 stdio，不开放 HTTP、远程注册、凭据写入或授权工具。
具有 OS shell 权限的客户端仍受宿主的权限控制，本服务不能限制宿主原本具有的文件和命令权限。
