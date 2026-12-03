# HCL 原生拓扑工程生成

自 0.1.7 起，可以把结构化的设备、端口、连线和坐标写成 **HCL 3.0.1 风格的 `.net` 导入文件**，同时生成 SVG 拓扑预览和回执。生成过程不需要 lab-runtime profile，也不需要启动 HCL。

0.1.8 的 SVG 会对长设备名和中英文长注释换行，并将同一设备对之间的多条连线画成独立曲线；原生 `.net` 仍保留原始名称和单行注释。未创建的输出父目录返回 `OUTPUT_PARENT_INVALID`，需先在授权根下创建该目录。工程发现会跳过损坏的元数据；读取已登记工程时使用本次校验的源文件，因此旧版本登记和 manifest 登记均可获得原生坐标与连线。

这补上了原来只有工程读取、配置计划和软件实验编排的缺口。文件结构校验与 HCL 客户端验收分别记录：`structure_verified=true` 表示设备、坐标和双向连线已精确读回；`gui_open_verified=false`、`hcl_runtime_verified=false` 表示尚未在 HCL 窗口打开或验证镜像运行。自动打开工程、创建 VM 和启动设备仍未启用。

## 让 Agent 画一张新拓扑

在启用了 HCL-MCP 的 DSH 对话中可以直接说：

> 帮我画一张小办公室网络拓扑。两台电脑接到同一台交换机，通过一台出口路由器上联，把 HCL 工程和预览图给我。

Agent 可从项目根目录和目标版本型号目录开始，按用户描述组织设备和逻辑连线，调用 preview、create、validate。对上述例子，Agent 可以选择 MSR36-20、S5820V2-54QS-GE 和两台 PC。每个连线端点只需提供设备 ID；预览会解析遗漏的端口和坐标。显式指定的端口优先保留。无约束链路从两端共同支持的 GE、XGE、FGE 数据端口中选择。按原始请求加预览摘要创建工程，复核后返回 .net 和 SVG 路径。其他支持 MCP stdio 的客户端可复用同一工作流。

## HCL 5.10.4

在目录查询和生成请求中指定 `target_version: "5.10.4"`，省略时沿用 3.0.1。25 台设备、34 条链路的请求参考 [园区拓扑样例](../examples/campus-5.10.4.json)，运行前把 `output_parent` 改成已存在的授权目录。

5.10.4 的文件头和工作目录字段依据该版本保存的空工程。设备直接放在 `[vbox 127.0.0.1:16600]` 中，随后写入 `[Non-vBox-DATA]` 和 `workdir = working`。输出包含 DeviceConfig、ConfigDisk、SerialFile 三个目录。板卡端口来自安装目录的 deviceInfo.ini，型号目录新增 MSR36-20 和 Server。slot 内存使用生成器默认值，Server 的 250 尚待目标安装实测。画布端口和设备 CLI 端口需分别核实。

在模块三本地样例中，保留原设备名、型号和布线关系，坐标按两倍缩放以满足排版间距。交换机使用 GE_0/n，PC 和 Server 使用 GE_0/1，R1–BM 使用 R1 的第四个可用以太网口 GE_0/7。其 Comware 接口映射尚待实测。分发样例使用中性设备名。

## 独立校验指定文件

传入授权根目录下的绝对 .net 路径即可，文件可单独存在。校验器只读该文件，返回规范路径、原始字节的 SHA-256、实际设备、双向端点、数量和错误位置。传入生成前的拓扑摘要，可识别设备数量相同但型号、原生 ID、坐标、slot0 或端点不同的情况。只改注释或换行会改变字节哈希，可以单独核对拓扑摘要。

```powershell
node dsh/launcher.mjs --cli project catalog --target-version 5.10.4
node dsh/launcher.mjs --cli project validate "C:/HCL-Labs/campus-lab/campus-lab.net" --expected-version 5.10.4
# 复核已生成工程时，使用先前预览和生成回执中的摘要
node dsh/launcher.mjs --cli project validate $created.project_file --expected-version 5.10.4 --expected-topology-digest $preview.topology_digest --expected-sha256 $created.file_sha256
```

CLI 校验失败会输出 JSON 并以非零状态退出。MCP 调用 `hcl_validate_project_file` 并检查 `valid`、`errors` 和 `warnings`。设备位于错误父节时返回 `DEVICE_PARENT_INVALID`。未知型号或扩展板卡可能仅有结构验证，详见 `catalog_verified`。HCL 保存或重开后可以用同一预览拓扑摘要再校验保存的文件，字节哈希则应针对该次保存单独记录。

## 生成入口

四个 MCP 工具都使用 `{"params": {...}}`：

| 工具 | 用途 |
|---|---|
| `hcl_get_project_catalog` | 查询已观察的型号、slot 默认值及原生端口子集 |
| `hcl_preview_project` | 校验拓扑，计算坐标和精确 `request_digest`，不写文件 |
| `hcl_create_project` | 使用相同请求和摘要生成新目录，返回文件路径、哈希及验收范围 |
| `hcl_validate_project_file` | 按绝对路径独立读取 .net，核对版本、文件哈希和精确拓扑 |

DSH 默认名称分别带 `mcp__hcl__` 前缀。先查询目录，再预览，再生成；改变任何请求字段后需重新预览。写入范围是本地已授权的项目根目录，文件生成不会授予设备配置或实验生命周期权限。

请求样例见 [native-topology.json](../examples/native-topology.json)。`output_parent` 必须是已存在、已授权的绝对目录；`directory_name` 是新目录和 `.net` 文件的 basename，不接受路径片段、Windows 保留名或覆盖。

`devices` 支持 1–64 台，设备 ID 和设备名分别唯一，名称只接受 ASCII 字母开头的字母、数字、下划线与横线。`name` 为工程显示标题，可使用中文。每台设备可指定 `x/y`，两者须同时提供；省略时按 `layout="grid"` 或 `"circle"` 自动布局，并避开已指定的设备位置。`notes` 支持最多 100 条单行文字及坐标。

`links` 最多 256 条，端点必填 `device`，可选 `port`。这里的 `GE_0/1`、`XGE_0/49` 是 HCL 画布端口，**不能直接当作 Comware CLI 接口名**。拒绝不存在的设备、重复占用的端口、自环和目录未覆盖的端口。

## 本地 CLI 示例

以下示例在项目源码目录执行；已有状态可使用其原有 home 和 roots。示例单独初始化一个 home，不更改活动 DSH profile：

```powershell
$labs = Join-Path $env:USERPROFILE 'HCL-Labs'
New-Item -ItemType Directory -Force $labs | Out-Null
$homePath = Join-Path $labs '.workbench'
.\.venv\Scripts\python.exe -m hcl_mcp --home $homePath init --root $labs

$request = Get-Content examples/native-topology.json -Raw | ConvertFrom-Json
$request.output_parent = $labs
$requestPath = Join-Path $labs 'native-request.json'
$request | ConvertTo-Json -Depth 20 | Set-Content $requestPath -Encoding utf8

.\.venv\Scripts\python.exe -m hcl_mcp --home $homePath project catalog
$preview = .\.venv\Scripts\python.exe -m hcl_mcp --home $homePath project preview $requestPath | ConvertFrom-Json
$created = .\.venv\Scripts\python.exe -m hcl_mcp --home $homePath project create $requestPath --digest $preview.request_digest | ConvertFrom-Json
$created.project_file
$created.svg_path
.\.venv\Scripts\python.exe -m hcl_mcp --home $homePath stop
```

DSH 用户可通过安装目录中的 `node dsh/launcher.mjs --cli project ...` 使用相同命令；请求文件和输出目录必须在该实例的授权根目录中，根目录可通过 `hcl_inspect_environment.project_roots` 查询。

生成的目录内容：

```text
campus-demo/
  campus-demo.net            # 导入 HCL 的目标文件
  project.json               # 工作台读取所需的伴随元数据
  deviceversion.txt          # 真实样例中的历史版本提示
  topology.svg               # 离线拓扑预览，不是 HCL 截图
  generation-receipt.json    # 请求摘要、文件哈希、精确拓扑及验证范围
```

`project.json` 仅保存 `projectInfo.name` 和 `deviceInfoList[].resourceName`，不声称覆盖厂商所有工程元数据。`deviceversion.txt` 是样例的历史提示，不表示本机安装了对应镜像。没有打包设备镜像或保存配置。请在 HCL 中选择导入生成的 `.net`，核对型号、端口及布局，按本机安装的镜像处理兼容性提示。首次 GUI 验收前不应标记为 HCL 已验证。

如需工作台继续读取，可在本地使用 `register <生成目录>`；`get_topology` 返回 `native_devices` 中的原生 ID、型号和坐标，以及 `native_links`。CLI 接口和设备端点仍需通过本地 manifest 显式登记。

## 型号与格式证据

3.0.1 目录为已观察子集，包含 `S6850`、`S5820V2-54QS-GE`、`VSR-88`、`PC`、`F1060`；不推断完整的硬件端口范围，也没有把 VSR-88 自动换名为 MSR36-20。未覆盖型号返回 `UNSUPPORTED_MODEL`；未覆盖端口返回 `UNSUPPORTED_NATIVE_PORT`。扩展目录时应先取得目标 HCL 保存的样例并补充独立格式断言。

格式观察来自 [furoute/H3C-Networking-Virtual 固定提交 12dd6676](https://github.com/furoute/H3C-Networking-Virtual/tree/12dd667692a4b98fbab8eea0f112c9b9b53467bc)：`DRNI/Project/drni.net`、`IRF3.1/Project/irf3_new.net` 及 `Project/` 下的校园网、数据中心工程。原仓库说明可用 HCL 导入 `.net`；本实现独立编写，提取设备字段、坐标、slot、端口及双向连线等格式事实，不随包分发其配置磁盘或业务配置。

3.0.1 文件采用 `autostart=False`、`[vbox 127.0.0.1:16600]`、唯一设备 ID、局部管理单播 MAC、双向端口引用和 `[GNS3-DATA]` 坐标/注释。生成器先写同一父目录的临时目录，精确读回设备、坐标和连线后再发布；失败清理临时目录。共享目标锁防止工作台并发覆盖，已存在的目录、文件或链接一律拒绝，用户原工程不作为编辑目标。

本轮代码和 DSH 宿主验证不等于厂商兼容性认证。不同 HCL 版本的工程导入、图标、镜像、Console 和设备运行状态仍需在目标安装上实际验收。
