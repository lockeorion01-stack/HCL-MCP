import Schema from '@deepseek-ai/schemastery'
import * as bridge from '@deepseek-ai/dsh-mcp-client'
import { fileURLToPath } from 'node:url'
import { normalizeOptions } from './dsh/options.mjs'
import { connectBridge } from './dsh/connection.mjs'

export const name = 'hcl-mcp'
export const inject = ['tools']

export const Config = Schema.object({
  serverName: Schema.string().pattern(/^[A-Za-z0-9_-]{1,32}$/).default('hcl'),
  pythonExecutable: Schema.string().default(''),
  stateDir: Schema.string().default(''),
  runtimeDir: Schema.string().default(''),
  projectRoots: Schema.array(String).default([]),
  autoSetup: Schema.boolean().default(true),
  seedDemo: Schema.boolean().default(true),
  startupTimeoutMs: Schema.number().min(1000).max(1800000).default(900000),
  toolCallTimeoutMs: Schema.number().min(1000).max(1800000).default(180000),
}).description('HCL-MCP：首次启用准备 Python；真实设备需单独登记与授权。')

// async is intentional: Cordis must await discovery instead of treating apply as a constructor.
export async function apply(ctx, raw = {}) {
  const config = Config(raw)
  const options = normalizeOptions(config)
  await connectBridge(ctx, bridge, bridge.Config({
    serverName: config.serverName,
    transport: 'stdio',
    command: process.execPath,
    args: [fileURLToPath(new URL('./dsh/launcher.mjs', import.meta.url))],
    env: {
      ELECTRON_RUN_AS_NODE: '1',
      PYTHONUTF8: '1',
      HCL_MCP_DSH_OPTIONS: JSON.stringify(options),
    },
    startupTimeoutMs: config.startupTimeoutMs,
    toolCallTimeoutMs: config.toolCallTimeoutMs,
    closeTimeoutMs: 10000,
    failOnStartupError: false,
    expandTemplates: false,
    reconnect: {enabled: true, initialDelayMs: 1000, maxDelayMs: 30000, maxAttempts: 5},
  }))
}
