import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { access, mkdir, mkdtemp, readFile, rm, symlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'
import { run } from '../dsh/process.mjs'

const project = fileURLToPath(new URL('../', import.meta.url))
const argv = process.argv.slice(2)
function option(flag) {
  const index = argv.indexOf(flag)
  if (index < 0) return undefined
  if (!argv[index + 1] || argv[index + 1].startsWith('--')) throw Error('Missing value: ' + flag)
  return argv[index + 1]
}

async function verify() {
  const modules = option('--inside')
  const pluginRoot = resolve(option('--plugin-root') || project)
  const manifest = JSON.parse(await readFile(join(pluginRoot, 'package.json'), 'utf8'))
  const fromHost = name => import(pathToFileURL(join(modules, '@deepseek-ai', name, 'lib/index.js')).href)
  const [{Context}, boot, {ToolsService}, {default: SystemPrompt}, {NativeToolExecutor}] = await Promise.all([
    fromHost('cordis'), fromHost('dsh-app-boot'), fromHost('dsh-tools'),
    fromHost('dsh-system-prompt'), fromHost('dsh-tool-executor-native'),
  ])
  const runtime = boot.getDshRuntimeVersion()
  assert.equal(boot.evaluatePluginCompatibility(manifest, {}, runtime), undefined)
  assert.ok(boot.evaluatePluginCompatibility(manifest, {}, '0.2.1'))
  const context = new Context()
  const owned = await mkdtemp(join(tmpdir(), 'hcl-native-check-'))
  const stateDir = join(owned, 'state')
  const python = argv.includes('--managed') ? undefined : resolve(option('--python') || join(project, '.venv', 'Scripts', 'python.exe'))
  const launcher = join(pluginRoot, 'dsh', 'launcher.mjs')
  const launchArgs = ['--state-dir', stateDir, ...(python ? ['--python', python] : [])]
  const cli = async args => JSON.parse((await run(process.execPath, [launcher, ...launchArgs, '--cli', ...args],
    {timeout: 180000, env: {...process.env, ELECTRON_RUN_AS_NODE: '1', PYTHONUTF8: '1'}})).stdout)
  const fibers = []
  let mounted, disposeExecutor
  try {
    const anchor = join(modules, '..', 'package.json')
    const profileDir = join(owned, 'profile')
    await mkdir(join(profileDir, 'node_modules'), {recursive: true})
    await symlink(pluginRoot, join(profileDir, 'node_modules', manifest.name), process.platform === 'win32' ? 'junction' : 'dir')
    await writeFile(join(profileDir, 'package.json'), JSON.stringify({private: true,
      dependencies: {[manifest.name]: 'file:' + pluginRoot}, dsh: {profile: {bundles: [manifest.name]}}}))
    const profile = boot.loadProfileDirectory('dsh', profileDir, anchor, {userLayer: false})
    assert.deepEqual(profile.skippedBundles, [])
    assert.equal(profile.layers.length, 1)
    const resolution = await boot.createRuntimeResolution({installAnchor: anchor, profile, home: owned})
    fibers.push(await context.plugin(boot.PluginPackages, {resolution}))
    fibers.push(await context.plugin(SystemPrompt, {}))
    fibers.push(await context.plugin(ToolsService))
    const plugin = await import(pathToFileURL(join(pluginRoot, 'index.js')).href)
    const config = plugin.Config({stateDir, ...(python ? {pythonExecutable: python} : {}), startupTimeoutMs: 900000})
    mounted = await context.plugin(plugin, config)
    disposeExecutor = context.tools.setExecutor(new NativeToolExecutor(context))
    const names = context.tools.definitions().map(item => item.name).sort()
    assert.equal(names.length, 21)
    for (const name of ['preview_lab_run', 'submit_lab_run', 'get_lab_run', 'cancel_lab_run']) {
      assert.ok(names.includes('mcp__hcl__hcl_' + name))
    }
    assert.ok(names.includes('mcp__hcl__hcl_inspect_environment'))
    assert.ok(names.includes('mcp__hcl__hcl_search_commands'))
    assert.ok(!names.some(name => name.includes('grant')))
    const invoke = async (rawName, params) => (await context.tools.execute({
      calls: [{type: 'tool_call', id: crypto.randomUUID(), name: 'mcp__hcl__' + rawName,
        arguments: JSON.stringify({params})}], signal: new AbortController().signal,
      agent: {session: {header: {cwd: owned}}},
    })).results[0].result
    const unwrap = result => {assert.equal(result.isError, false, JSON.stringify(result)); return result.value.structuredContent}
    const prompt = await context.systemPrompt.assemble()
    const serverSection = prompt.sections.find(section => section.name === 'mcp:hcl')
    assert.match(serverSection?.text || '', /first use hcl_search_commands/)
    const lookup = unwrap(await invoke('hcl_search_commands', {query: '交换机互联要放行 VLAN 20 和 30', limit: 1}))
    assert.equal(lookup.items[0].id, 'trunk')
    assert.equal(lookup.items[0].automation, 'plan_template')
    assert.ok(lookup.items[0].commands.some(item => item.syntax.startsWith('port trunk permit vlan ')))
    const referenceOnly = unwrap(await invoke('hcl_search_commands', {query: 'dhcp', limit: 1}))
    assert.equal(referenceOnly.items[0].automation, 'reference_only')
    const initialEnvironment = unwrap(await invoke('hcl_inspect_environment', {}))
    assert.equal(initialEnvironment.version, manifest.version)
    assert.ok(Number.isSafeInteger(initialEnvironment.worker_pid))
    const topology = unwrap(await invoke('hcl_get_topology', {lab_id: 'example-lab'}))
    assert.equal(topology.lab.backend, 'demo')
    const plan = unwrap(await invoke('hcl_create_plan', {lab_id: 'example-lab', devices: [{
      device_id: 'sw1', vlans: [{id: 10, name: 'users'}],
      ports: [{interface: 'GigabitEthernet1/0/1', mode: 'access', vlan: 10}],
    }]}))
    const params = {plan_id: plan.id, plan_digest: plan.digest, idempotency_key: crypto.randomUUID()}
    const denied = await invoke('hcl_execute_plan', {...params, grant_id: 'grant-' + '0'.repeat(32)})
    assert.equal(denied.isError, true)
    assert.match(JSON.stringify(denied), /GRANT_REQUIRED/)
    const grant = await cli(['grant', plan.id])
    const submitted = unwrap(await invoke('hcl_execute_plan', {...params, grant_id: grant.id}))
    let job
    for (let attempt = 0; attempt < 100; attempt++) {
      job = unwrap(await invoke('hcl_get_job', {job_id: submitted.job_id}))
      if (job.status === 'succeeded') break
      assert.ok(['queued', 'running'].includes(job.status), JSON.stringify(job))
      await delay(50)
    }
    assert.equal(job.status, 'succeeded')
    assert.equal(job.execution_scope, 'demo')
    assert.equal(job.live_acceptance_passed, false)
    const report = unwrap(await invoke('hcl_export_report', {job_id: submitted.job_id}))
    await access(report.markdown_path)
    const runRoot = join(stateDir, 'labs', 'software-runs')
    await mkdir(runRoot, {recursive: true})
    const profilePath = join(stateDir, 'labs', 'test-runtime.json')
    await writeFile(profilePath, JSON.stringify({id: 'host-test', driver: 'test', run_root: runRoot}))
    await cli(['lab-runtime', 'register', profilePath])
    const runPreview = unwrap(await invoke('hcl_preview_lab_run', {profile_id: 'host-test'}))
    assert.equal(runPreview.execution_scope, 'test')
    const runPolicy = await cli(['lab-run', 'authorize', '--profile', 'host-test', '--allow-test-driver'])
    const labSubmitted = unwrap(await invoke('hcl_submit_lab_run', {profile_id: 'host-test',
      request_digest: runPreview.request_digest, policy_id: runPolicy.id, idempotency_key: crypto.randomUUID()}))
    let labRun
    for (let attempt = 0; attempt < 200; attempt++) {
      labRun = unwrap(await invoke('hcl_get_lab_run', {run_id: labSubmitted.run_id, limit: 100}))
      if (labRun.status === 'succeeded') break
      assert.ok(['queued', 'running'].includes(labRun.status), JSON.stringify(labRun))
      await delay(50)
    }
    assert.equal(labRun.status, 'succeeded')
    assert.equal(labRun.execution_scope, 'test')
    assert.equal(labRun.hcl_runtime_verified, false)
    assert.equal(labRun.checks_total, 36)
    assert.equal(unwrap(await invoke('hcl_cancel_lab_run', {run_id: labRun.id})).status, 'succeeded')
    await access(labRun.report.json_path)
    await mounted.dispose()
    mounted = undefined
    assert.equal(context.tools.definitions().length, 0)
    mounted = await context.plugin(plugin, config)
    assert.deepEqual(context.tools.definitions().map(item => item.name).sort(), names)
    assert.equal(unwrap(await invoke('hcl_inspect_environment', {})).worker_pid, initialEnvironment.worker_pid)
    return {ok: true, version: manifest.version, dsh_runtime: runtime, tools: names.length,
      managed_python: !python, native_registry_verified: true, local_grant_enforced: true,
      offline_command_reference_verified: true, command_guidance_in_system_prompt: true,
      demo_job: job.status, report_created: true, unload_and_reload_verified: true,
      worker_survives_reload_verified: true,
      lab_run_test_verified: true, lab_run_checks: labRun.checks_total,
      active_profile_modified: false, model_called: false, hcl_runtime_verified: false}
  } finally {
    if (mounted) await mounted.dispose()
    disposeExecutor?.()
    for (const fiber of fibers.reverse()) await fiber.dispose()
    try {await cli(['stop'])} catch (error) {process.stderr.write('Test-worker cleanup: ' + error.message + '\n')}
    assert.equal(dirname(owned), tmpdir())
    assert.ok(owned.startsWith(join(tmpdir(), 'hcl-native-check-')))
    await rm(owned, {recursive: true, force: true, maxRetries: 10, retryDelay: 100})
  }
}

async function main() {
  if (argv.includes('--inside')) {
    let report
    try {report = await verify()} catch (error) {report = {ok: false, error: error.stack}; process.exitCode = 1}
    await writeFile(option('--report'), JSON.stringify(report, null, 2) + '\n')
    return
  }
  const app = join(process.env.LOCALAPPDATA || '', 'Programs', 'DeepSeek Harness', 'DeepSeek Harness.exe')
  await access(app)
  let modules = join(dirname(app), 'resources', 'app', 'dsh', 'node_modules')
  try {await access(modules)} catch {modules = join(dirname(app), 'resources', 'app.asar', 'dsh', 'node_modules')}
  const output = resolve(option('--report') || join(project, '.hcl-mcp', 'dsh-host-check.json'))
  await mkdir(dirname(output), {recursive: true})
  const result = spawnSync(app, ['--expose-internals', fileURLToPath(import.meta.url), '--inside', modules,
    '--report', output, ...(option('--plugin-root') ? ['--plugin-root', resolve(option('--plugin-root'))] : []),
    ...(option('--python') ? ['--python', resolve(option('--python'))] : []), ...(argv.includes('--managed') ? ['--managed'] : [])],
  {env: {...process.env, ELECTRON_RUN_AS_NODE: '1', __COMPAT_LAYER: 'RunAsInvoker'},
    windowsHide: true, encoding: 'utf8', timeout: 1000000})
  if (result.error) throw result.error
  process.stderr.write(result.stderr || '')
  const report = JSON.parse(await readFile(output, 'utf8'))
  console.log(JSON.stringify({...report, report_path: output}, null, 2))
  if (result.status !== 0 || !report.ok) process.exitCode = 1
}

main().catch(error => {console.error(error.stack); process.exitCode = 1})
