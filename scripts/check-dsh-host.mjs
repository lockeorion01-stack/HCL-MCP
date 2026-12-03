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
  const [{Context}, boot, {ToolsService}, {default: SystemPrompt}, {NativeToolExecutor}, mcpClient] = await Promise.all([
    fromHost('cordis'), fromHost('dsh-app-boot'), fromHost('dsh-tools'),
    fromHost('dsh-system-prompt'), fromHost('dsh-tool-executor-native'), fromHost('dsh-mcp-client'),
  ])
  const runtime = boot.getDshRuntimeVersion()
  assert.equal(boot.evaluatePluginCompatibility(manifest, {}, runtime), undefined)
  assert.ok(boot.evaluatePluginCompatibility(manifest, {}, '0.2.1'))
  const context = new Context()
  const owned = await mkdtemp(join(tmpdir(), 'hcl-native-check-'))
  const stateDir = join(owned, 'state')
  const python = argv.includes('--managed') ? undefined : resolve(option('--python') || join(project, '.venv', 'Scripts', 'python.exe'))
  const runtimeDir = option('--runtime-dir') ? resolve(option('--runtime-dir')) : undefined
  const launcher = join(pluginRoot, 'dsh', 'launcher.mjs')
  const launchArgs = ['--state-dir', stateDir, ...(python ? ['--python', python] : []),
    ...(runtimeDir ? ['--runtime-dir', runtimeDir] : [])]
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
    const {connectBridge} = await import(pathToFileURL(join(pluginRoot, 'dsh/connection.mjs')).href)
    const startupRetry = await verifyInitialConnectionRetry(context, mcpClient, connectBridge, owned)
    const plugin = await import(pathToFileURL(join(pluginRoot, 'index.js')).href)
    const config = plugin.Config({stateDir, ...(python ? {pythonExecutable: python} : {}),
      ...(runtimeDir ? {runtimeDir} : {}), startupTimeoutMs: 900000})
    mounted = await context.plugin(plugin, config)
    disposeExecutor = context.tools.setExecutor(new NativeToolExecutor(context))
    const names = context.tools.definitions().map(item => item.name).sort()
    assert.equal(names.length, 25)
    for (const name of ['preview_lab_run', 'submit_lab_run', 'get_lab_run', 'cancel_lab_run',
      'get_project_catalog', 'preview_project', 'create_project', 'validate_project_file']) {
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
    assert.match(serverSection.text, /画拓扑/)
    const lookup = unwrap(await invoke('hcl_search_commands', {query: '交换机互联要放行 VLAN 20 和 30', limit: 1}))
    assert.equal(lookup.items[0].id, 'trunk')
    assert.equal(lookup.items[0].automation, 'plan_template')
    assert.ok(lookup.items[0].commands.some(item => item.syntax.startsWith('port trunk permit vlan ')))
    const referenceOnly = unwrap(await invoke('hcl_search_commands', {query: 'dhcp', limit: 1}))
    assert.equal(referenceOnly.items[0].automation, 'reference_only')
    const initialEnvironment = unwrap(await invoke('hcl_inspect_environment', {}))
    assert.equal(initialEnvironment.version, manifest.version)
    assert.ok(Number.isSafeInteger(initialEnvironment.worker_pid))
    const projectCatalog = unwrap(await invoke('hcl_get_project_catalog', {}))
    assert.equal(projectCatalog.format, 'hcl-net-3.0.1')
    const agentRequest = {name: 'Office network', directory_name: 'office-network',
      target_version: '5.10.4', output_parent: initialEnvironment.project_roots[0],
      devices: [['R1', 'MSR36-20'], ['SW1', 'S5820V2-54QS-GE'], ['PC1', 'PC'], ['PC2', 'PC']]
        .map(([name, model]) => ({id: name, name, model})),
      links: [['R1', 'SW1'], ['SW1', 'PC1'], ['SW1', 'PC2']]
        .map(([a, b]) => ({a: {device: a}, b: {device: b}}))}
    const agentPreview = unwrap(await invoke('hcl_preview_project', agentRequest))
    const agentProject = unwrap(await invoke('hcl_create_project', {...agentRequest, request_digest: agentPreview.request_digest}))
    const agentCheck = unwrap(await invoke('hcl_validate_project_file', {project_file: agentProject.project_file,
      expected_version: '5.10.4', expected_topology_digest: agentPreview.topology_digest, expected_sha256: agentProject.file_sha256}))
    assert.equal(agentCheck.valid, true)
    assert.deepEqual([agentCheck.device_count, agentCheck.link_count], [4, 3])
    assert.deepEqual(agentPreview.links, agentProject.links)
    await access(agentProject.svg_path)
    const projectRequest = JSON.parse(await readFile(join(pluginRoot, 'examples', 'campus-5.10.4.json'), 'utf8'))
    projectRequest.output_parent = join(stateDir, 'labs')
    const projectPreview = unwrap(await invoke('hcl_preview_project', projectRequest))
    const nativeProject = unwrap(await invoke('hcl_create_project', {...projectRequest,
      request_digest: projectPreview.request_digest}))
    const verified = unwrap(await invoke('hcl_validate_project_file', {
      project_file: nativeProject.project_file, expected_version: '5.10.4',
      expected_topology_digest: projectPreview.topology_digest, expected_sha256: nativeProject.file_sha256}))
    assert.equal(verified.valid, true)
    assert.equal(verified.gui_open_verified, false)
    assert.equal(verified.device_count, 25)
    assert.equal(verified.link_count, 34)
    await access(nativeProject.svg_path)
    const registeredNative = await cli(['register', nativeProject.project_directory])
    const nativeTopology = unwrap(await invoke('hcl_get_topology', {lab_id: registeredNative.id}))
    assert.equal(nativeTopology.native_devices.length, 25)
    assert.equal(nativeTopology.native_links.length, 34)
    assert.ok(nativeTopology.native_devices.every(device => Number.isFinite(device.x)))
    const missingParent = await invoke('hcl_preview_project', {...projectRequest,
      output_parent: join(stateDir, 'labs', 'missing-parent')})
    assert.equal(missingParent.isError, true)
    assert.match(JSON.stringify(missingParent), /OUTPUT_PARENT_INVALID/)
    const damagedProject = join(stateDir, 'labs', 'damaged-metadata')
    await mkdir(damagedProject)
    await writeFile(join(damagedProject, 'bad.net'), await readFile(nativeProject.project_file))
    await writeFile(join(damagedProject, 'project.json'), 'null')
    const listing = unwrap(await invoke('hcl_list_projects', {}))
    assert.ok(listing.discovered.some(project => project.path === nativeProject.project_file))
    const overwritten = await invoke('hcl_create_project', {...projectRequest,
      request_digest: projectPreview.request_digest})
    assert.equal(overwritten.isError, true)
    assert.match(JSON.stringify(overwritten), /PROJECT_EXISTS/)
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
      python_package_path: initialEnvironment.package_path,
      python_executable: initialEnvironment.python_executable,
      offline_command_reference_verified: true, command_guidance_in_system_prompt: true,
      drawing_guidance_in_system_prompt: true, drawing_with_automatic_ports_verified: true,
      native_project_generation_verified: true, native_project_overwrite_rejected: true,
      native_project_file_validation: {version: verified.version, devices: verified.device_count, links: verified.link_count,
        catalog_verified: verified.catalog_verified, topology_digest: verified.topology_digest},
      native_topology_readback_verified: true, damaged_project_isolated: true,
      missing_parent_error_verified: true,
      hcl_gui_open_verified: false,
      demo_job: job.status, report_created: true, unload_and_reload_verified: true,
      worker_survives_reload_verified: true,
      lab_run_test_verified: true, lab_run_checks: labRun.checks_total,
      transient_startup_retry_verified: startupRetry.recovered,
      fail_fast_retry_cancellation_reproduced: startupRetry.original_failure_reproduced,
      permanent_startup_failure_rejected: startupRetry.permanent_failure_rejected,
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

async function verifyInitialConnectionRetry(context, mcpClient, connectBridge, root) {
  const server = join(root, 'transient-mcp-server.mjs')
  const attempts = join(root, 'transient-mcp-attempts.txt')
  await writeFile(server, `
import {existsSync, readFileSync, writeFileSync} from 'node:fs'
const attemptsPath = process.argv[2]
const attempts = existsSync(attemptsPath) ? Number(readFileSync(attemptsPath, 'utf8')) : 0
writeFileSync(attemptsPath, String(attempts + 1))
// DSH first tries two protocol versions. Fail both so recovery must use
// the connection supervisor rather than the SDK's version fallback.
if (attempts < 2 || process.argv[3] === 'always-fail') {
  process.stderr.write('intentional startup failure for retry verification\\n')
  process.exit(17)
}
function reply(id, result) {
  process.stdout.write(JSON.stringify({jsonrpc: '2.0', id, result}) + '\\n')
}
let buffer = ''
process.stdin.setEncoding('utf8')
process.stdin.on('data', chunk => {
  buffer += chunk
  let end
  while ((end = buffer.indexOf('\\n')) >= 0) {
    const line = buffer.slice(0, end)
    buffer = buffer.slice(end + 1)
    if (!line.trim()) continue
    const request = JSON.parse(line)
    if (request.id === undefined) continue
    if (request.method === 'initialize') {
      reply(request.id, {protocolVersion: request.params.protocolVersion, capabilities: {tools: {}},
        serverInfo: {name: 'transient-startup-retry-test', version: '1.0.0'}})
    } else if (request.method === 'tools/list') {
      reply(request.id, {tools: [{name: 'retry_probe', description: 'Startup retry probe',
        inputSchema: {type: 'object', properties: {}, additionalProperties: false}}]})
    } else reply(request.id, {})
  }
})
`)
  const fibers = []
  const settings = mcpClient.Config({
    transport: 'stdio',
    serverName: 'hcl-startup-retry-check',
    command: process.execPath,
    args: [server, attempts],
    env: {ELECTRON_RUN_AS_NODE: '1'},
    startupTimeoutMs: 15000,
    closeTimeoutMs: 1000,
    failOnStartupError: true,
    expandTemplates: false,
    reconnect: {enabled: true, initialDelayMs: 25, maxDelayMs: 100, maxAttempts: 3},
  })
  const expected = 'mcp__hcl-startup-retry-check__retry_probe'
  const adapter = {name: 'hcl-retry-check', inject: ['tools'], async apply(ctx, config) {
    await connectBridge(ctx, mcpClient, config)
  }}
  try {
    const original = context.plugin(mcpClient, settings)
    fibers.push(original)
    await assert.rejects(Promise.resolve(original), /initial connection or tool synchronization failed/)
    await original.dispose()
    await delay(100)
    assert.equal(Number(await readFile(attempts, 'utf8')), 2,
      'fail-fast activation should cancel the supervisor after both protocol attempts fail')
    assert.ok(!context.tools.definitions().some(tool => tool.name === expected))

    await writeFile(attempts, '0')
    const recovered = context.plugin(adapter, settings)
    fibers.push(recovered)
    await recovered
    assert.ok(context.tools.definitions().some(tool => tool.name === expected),
      'activation returned before the retried connection synchronized its tool')
    const recoveredAttempts = Number(await readFile(attempts, 'utf8'))
    assert.ok(recoveredAttempts > 2 && recoveredAttempts <= 8,
      'expected bounded retries after the failed initial connection')
    await recovered.dispose()
    assert.ok(!context.tools.definitions().some(tool => tool.name === expected))

    const persistentAttempts = join(root, 'persistent-mcp-attempts.txt')
    const failed = context.plugin(adapter, {...settings, args: [server, persistentAttempts, 'always-fail']})
    fibers.push(failed)
    await assert.rejects(Promise.resolve(failed), /MCP_STARTUP_FAILED: gave-up/)
    const failedAttempts = Number(await readFile(persistentAttempts, 'utf8'))
    assert.ok(failedAttempts > recoveredAttempts && failedAttempts <= 8,
      'a permanent failure must exhaust the bounded retry budget instead of activating')
    assert.ok(!context.tools.definitions().some(tool => tool.name === expected))
    return {recovered: true, original_failure_reproduced: true, permanent_failure_rejected: true}
  } finally {
    for (const fiber of fibers.reverse()) await fiber.dispose()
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
    ...(option('--python') ? ['--python', resolve(option('--python'))] : []),
    ...(option('--runtime-dir') ? ['--runtime-dir', resolve(option('--runtime-dir'))] : []),
    ...(argv.includes('--managed') ? ['--managed'] : [])],
  {env: {...process.env, ELECTRON_RUN_AS_NODE: '1', __COMPAT_LAYER: 'RunAsInvoker'},
    windowsHide: true, encoding: 'utf8', timeout: 1000000})
  if (result.error) throw result.error
  process.stderr.write(result.stderr || '')
  const report = JSON.parse(await readFile(output, 'utf8'))
  console.log(JSON.stringify({...report, report_path: output}, null, 2))
  if (result.status !== 0 || !report.ok) process.exitCode = 1
}

main().catch(error => {console.error(error.stack); process.exitCode = 1})
