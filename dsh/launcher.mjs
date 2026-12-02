#!/usr/bin/env node
import { spawn } from 'node:child_process'
import { realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { normalizeOptions } from './options.mjs'
import { diagnose, prepare } from './runtime.mjs'
import { maintainWorker } from './maintenance.mjs'

export function parseArguments(args, environment = process.env) {
  const raw = environment.HCL_MCP_DSH_OPTIONS ? JSON.parse(environment.HCL_MCP_DSH_OPTIONS) : {}
  let mode = 'server', forwarded = []
  for (let i = 0; i < args.length; i++) {
    const arg = args[i]
    if (arg === '--help') return {mode: 'help'}
    if (arg === '--prepare') {mode = 'prepare'; continue}
    if (arg === '--diagnose') {mode = 'diagnose'; continue}
    if (arg === '--cli') {mode = 'cli'; forwarded = args.slice(i + 1); break}
    if (arg === '--no-auto-setup') {raw.autoSetup = false; continue}
    if (arg === '--no-seed-demo') {raw.seedDemo = false; continue}
    const keys = {'--python': 'pythonExecutable', '--state-dir': 'stateDir', '--runtime-dir': 'runtimeDir'}
    if (keys[arg]) {
      if (!args[i + 1] || args[i + 1].startsWith('--')) throw Error(`MISSING_OPTION_VALUE: ${arg}`)
      raw[keys[arg]] = args[++i]
    } else if (arg === '--project-root') {
      if (!args[i + 1] || args[i + 1].startsWith('--')) throw Error('MISSING_OPTION_VALUE: --project-root')
      raw.projectRoots = [...(raw.projectRoots || []), args[++i]]
    } else throw Error(`UNKNOWN_OPTION: ${arg}`)
  }
  return {mode, forwarded, options: normalizeOptions(raw, environment)}
}

async function main() {
  const parsed = parseArguments(process.argv.slice(2))
  if (parsed.mode === 'help') {
    process.stdout.write('hcl-mcp-dsh [--python ABSOLUTE_PATH] [--state-dir DIR] [--runtime-dir DIR] [--project-root DIR]\n' +
      '  --prepare              Prepare runtime/state and print a JSON receipt\n' +
      '  --diagnose             Read package, Python and worker status without setup\n' +
      '  --cli <command>         Run the trusted local Python CLI, e.g. grant PLAN_ID\n' +
      '  --cli stop              Stop and wait using cached Python; never bootstrap\n' +
      '  --no-auto-setup         Require an existing runtime/state\n' +
      '  --no-seed-demo          Do not copy/register the demonstration manifest\n' +
      'Default: stdio MCP server; no model, HCL VM or device is started automatically.\n')
    return
  }
  const controller = new AbortController()
  const log = text => process.stderr.write('[hcl-mcp] ' + String(text).trimEnd() + '\n')
  let child, pending = [], pendingBytes = 0, inputClosed = false
  const stop = () => {controller.abort(); child?.kill()}
  process.once('SIGINT', stop)
  process.once('SIGTERM', stop)
  if (parsed.mode === 'server') {
    process.stdin.on('data', chunk => {
      if (child) {
        if (!child.stdin.write(chunk)) process.stdin.pause()
      } else {
        pendingBytes += chunk.length
        if (pendingBytes > 1048576) {log('MCP_INPUT_TOO_LARGE'); stop()}
        else pending.push(chunk)
      }
    })
    process.stdin.on('end', () => {
      inputClosed = true
      if (child) child.stdin.end()
      else controller.abort()
    })
  }
  try {
    const hooks = {signal: controller.signal, log}
    if (parsed.mode === 'diagnose') {
      process.stdout.write(JSON.stringify(await diagnose(parsed.options, hooks)) + '\n')
      return
    }
    if (parsed.mode === 'cli' && parsed.forwarded[0] === 'stop') {
      if (parsed.forwarded.length !== 1) throw Error('INVALID_STOP_ARGUMENTS: put launcher options before --cli stop')
      process.stdout.write(JSON.stringify(await maintainWorker(parsed.options, 'stop', hooks)) + '\n')
      return
    }
    const receipt = await prepare(parsed.options, hooks)
    if (parsed.mode === 'prepare') {process.stdout.write(JSON.stringify(receipt) + '\n'); return}
    if (controller.signal.aborted) throw Error('CANCELLED')
    log(`Starting ${parsed.mode === 'server' ? 'MCP stdio' : 'local CLI'}; core ${receipt.version}.`)
    const args = ['-I', '-X', 'utf8', '-m', 'hcl_mcp', '--home', receipt.stateDir,
      ...(parsed.mode === 'cli' ? parsed.forwarded : ['server'])]
    child = spawn(receipt.pythonExecutable, args, {windowsHide: true, shell: false,
      env: {...process.env, PYTHONUTF8: '1'}, stdio: parsed.mode === 'cli' ? 'inherit' : ['pipe', 'pipe', 'pipe']})
    if (parsed.mode === 'server') {
      child.stdin.on('error', () => {})
      child.stdin.on('drain', () => process.stdin.resume())
      child.stdout.pipe(process.stdout)
      child.stderr.pipe(process.stderr)
      for (const chunk of pending) child.stdin.write(chunk)
      pending = []
      if (inputClosed) child.stdin.end()
    }
    const code = await new Promise((resolve, reject) => {child.once('error', reject); child.once('close', resolve)})
    process.exitCode = typeof code === 'number' ? code : 1
  } finally {
    process.removeListener('SIGINT', stop)
    process.removeListener('SIGTERM', stop)
    if (parsed.mode === 'server') process.stdin.pause()
  }
}

let isEntry = false
try {isEntry = Boolean(process.argv[1]) && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)} catch {}
if (isEntry) {
  main().catch(error => {process.stderr.write('[hcl-mcp] ' + error.message + '\n'); process.exitCode = 1; process.stdin.pause()})
}
