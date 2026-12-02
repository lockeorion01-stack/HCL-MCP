# DSH 原生适配验证记录

版本：0.1.2。日期：2026-12-02。

## 已验证

| 层级 | 结果 |
|---|---|
| Python 核心 | 53 项回归测试通过；编译器版本保持 0.1.0，未改变既有配置模板 |
| Node 适配器 | 11 项测试通过 |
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
