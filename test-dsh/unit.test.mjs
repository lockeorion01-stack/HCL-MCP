import assert from 'node:assert/strict'
import { access, mkdtemp, mkdir, readFile, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import test from 'node:test'
import { setTimeout as delay } from 'node:timers/promises'
import { normalizeOptions, PACKAGE_ROOT, within } from '../dsh/options.mjs'
import { parseArguments } from '../dsh/launcher.mjs'
import { assertUvVersion, ensureManagedRuntime, fingerprint, packageInfo, verifyArchive } from '../dsh/runtime.mjs'
import { run } from '../dsh/process.mjs'
import { withMutex } from '../dsh/lock.mjs'

const CURRENT_VERSION = (await packageInfo()).version

test('native package exposes a real version, module and bundle', async () => {
  const pkg = JSON.parse(await readFile(join(PACKAGE_ROOT, 'package.json'), 'utf8'))
  assert.equal(pkg.name, 'dsh-hcl-mcp')
  assert.equal(pkg.version, (await packageInfo()).version)
  assert.equal(pkg.dsh.bundle.patch, './cordis.patch.yml')
  assert.equal(pkg.engines.dsh, '0.2.2-rc.5')
  assert.equal(pkg.scripts.postinstall, undefined)
  assert.equal(pkg.scripts.install, undefined)
  assert.equal(pkg.peerDependenciesMeta['@deepseek-ai/dsh-mcp-client'].optional, true)
  assert.equal(pkg.bin['hcl-mcp-dsh'], './dsh/launcher.mjs')
})

test('default persistent directories are outside the installed package', () => {
  const options = normalizeOptions({})
  assert.equal(within(PACKAGE_ROOT, options.stateDir), false)
  assert.equal(within(PACKAGE_ROOT, options.runtimeDir), false)
  assert.equal(options.autoSetup, true)
  assert.equal(options.seedDemo, true)
  assert.deepEqual(options.projectRoots, [])
})

test('invalid paths and unexpected options are rejected', () => {
  for (const input of [{stateDir: '.'}, {runtimeDir: PACKAGE_ROOT}, {stateDir: join(PACKAGE_ROOT, 'state')},
    {pythonExecutable: 'python'}, {projectRoots: ['relative']}, {autoSetup: 'true'}, {seedDemo: 1},
    {downloadUrl: 'https://unexpected.invalid'}, {pythonExecutable: 'a\ncommand'}]) {
    assert.throws(() => normalizeOptions(input))
  }
})

test('CLI parses trusted operator mode without forwarding it from MCP options', () => {
  const state = join(tmpdir(), 'hcl-options-test')
  const parsed = parseArguments(['--state-dir', state, '--no-seed-demo', '--cli', 'grant', 'plan-id'], {})
  assert.equal(parsed.mode, 'cli')
  assert.equal(parsed.options.stateDir, resolve(state))
  assert.equal(parsed.options.seedDemo, false)
  assert.deepEqual(parsed.forwarded, ['grant', 'plan-id'])
  assert.throws(() => parseArguments(['--state-dir'], {}), /MISSING_OPTION_VALUE/)
  assert.throws(() => parseArguments(['--unrecognized'], {}), /UNKNOWN_OPTION/)
  assert.throws(() => parseArguments([], {HCL_MCP_DSH_OPTIONS: '{broken'}))
})

test('runtime key is independent of install path and includes the command catalog', async () => {
  const roots = await Promise.all([0, 1].map(() => mkdtemp(join(tmpdir(), 'hcl-fingerprint-'))))
  for (const root of roots) {
    await mkdir(join(root, 'src', 'hcl_mcp'), {recursive: true})
    for (const [name, text] of [['pyproject.toml', 'project'], ['uv.lock', 'lock'],
      ['src/hcl_mcp/a.py', 'source'], ['src/hcl_mcp/command_reference.yaml', 'commands']]) {
      await writeFile(join(root, name), text)
    }
  }
  const original = await fingerprint(roots[0])
  assert.equal(original, await fingerprint(roots[1]))
  await writeFile(join(roots[1], 'src/hcl_mcp/a.py'), 'changed')
  assert.notEqual(original, await fingerprint(roots[1]))
  await writeFile(join(roots[0], 'uv.lock'), 'new-lock')
  assert.notEqual(original, await fingerprint(roots[0]))
  await writeFile(join(roots[0], 'uv.lock'), 'lock')
  await writeFile(join(roots[0], 'src/hcl_mcp/command_reference.yaml'), 'new-commands')
  assert.notEqual(original, await fingerprint(roots[0]))
})

test('wrong runtime archive is never accepted', async () => {
  const root = await mkdtemp(join(tmpdir(), 'hcl-bad-archive-'))
  const file = join(root, 'uv.zip')
  await writeFile(file, 'not the official pinned archive')
  await assert.rejects(verifyArchive(file), /UV_CHECKSUM_MISMATCH/)
})

test('official uv build metadata is accepted but another semver is rejected', () => {
  for (const value of ['uv 0.13.12', 'uv 0.13.12 (093e301bd 2026-12-01 x86_64-pc-windows-msvc)\r\n']) {
    assert.doesNotThrow(() => assertUvVersion(value))
  }
  for (const value of ['uv 0.13.120', 'uv 0.13.13 (build)', 'uv 0.13.12\nunexpected', 'different 0.13.12']) {
    assert.throws(() => assertUvVersion(value), /UV_VERSION_MISMATCH/)
  }
})

test('runtime fingerprint treats Windows Git CRLF and package LF as identical', async () => {
  const roots = await Promise.all([0, 1].map(() => mkdtemp(join(tmpdir(), 'hcl-eol-'))))
  for (const [index, root] of roots.entries()) {
    await mkdir(join(root, 'src', 'hcl_mcp'), {recursive: true})
    const newline = index ? '\r\n' : '\n'
    for (const file of ['pyproject.toml', 'uv.lock', 'src/hcl_mcp/a.py']) {
      await writeFile(join(root, file), ['first', 'second', ''].join(newline))
    }
  }
  assert.equal(await fingerprint(roots[0]), await fingerprint(roots[1]))
})

test('subprocess arguments are literal; unicode stdout is preserved', async () => {
  const argument = '中文 path;$(not-a-command)'
  const result = await run(process.execPath, ['-e', 'process.stdout.write(process.argv[1])', argument])
  assert.equal(result.stdout, argument)
})

test('failed and timed-out subprocesses reject instead of reporting readiness', async () => {
  await assert.rejects(run(process.execPath, ['-e', 'process.stderr.write("expected");process.exit(7)']), /PROCESS_FAILED \(7\)/)
  await assert.rejects(run(process.execPath, ['-e', 'setInterval(()=>{},1000)'], {timeout: 100}), /PROCESS_TIMEOUT/)
})

test('launcher help does not bootstrap; invalid options produce no protocol stdout', async () => {
  const launcher = join(PACKAGE_ROOT, 'dsh', 'launcher.mjs')
  const help = await run(process.execPath, [launcher, '--help'])
  assert.match(help.stdout, /--prepare/)
  assert.equal(help.stderr, '')
  await assert.rejects(run(process.execPath, [launcher, '--unexpected']), /UNKNOWN_OPTION/)
})

test('Windows bootstrap mutex serializes concurrent setup and releases after failure', {skip: process.platform !== 'win32'}, async () => {
  const key = 'hcl-unit-' + crypto.randomUUID()
  let active = 0, maximum = 0
  await Promise.all([0, 1].map(() => withMutex(key, async () => {
    active++; maximum = Math.max(maximum, active)
    await delay(70)
    active--
  })))
  assert.equal(maximum, 1)
  await assert.rejects(withMutex(key, async () => {throw Error('setup failed')}), /setup failed/)
  assert.equal(await withMutex(key, async () => 'recovered'), 'recovered')
})

test('pre-cancelled lock does not execute setup', async () => {
  let called = false
  await assert.rejects(withMutex('hcl-cancel-' + crypto.randomUUID(), async () => {called = true},
    {signal: AbortSignal.abort()}), /CANCELLED/)
  assert.equal(called, false)
})

async function managedFixture(markerValue) {
  const root = await mkdtemp(join(tmpdir(), 'hcl-upgrade-'))
  const key = 'b'.repeat(64)
  const environment = join(root, 'python-envs', key.slice(0, 24))
  await mkdir(environment, {recursive: true})
  const marker = join(environment, 'hcl-runtime-ready.json')
  if (markerValue !== undefined) await writeFile(marker,
    typeof markerValue === 'string' ? markerValue : JSON.stringify(markerValue))
  return {root, marker, environment, key, version: CURRENT_VERSION, autoSetup: true}
}

test('valid managed runtime is inspected and reused without reinstalling', async () => {
  const state = await managedFixture({version: CURRENT_VERSION, fingerprint: 'b'.repeat(64)})
  let inspected = 0
  const result = await ensureManagedRuntime(state, {
    inspect: async () => {inspected++},
    install: async () => {throw Error('Unexpected installation')},
  })
  assert.equal(inspected, 1)
  assert.equal(result.fingerprint, state.key)
})

test('old runtime is preserved while the new fingerprint is prepared', async () => {
  const state = await managedFixture()
  const oldEnvironment = join(state.root, 'python-envs', 'a'.repeat(24))
  await mkdir(oldEnvironment)
  const oldMarker = join(oldEnvironment, 'hcl-runtime-ready.json')
  const oldText = JSON.stringify({version: '0.1.2', fingerprint: 'a'.repeat(64)})
  await writeFile(oldMarker, oldText)
  let installed = false
  const result = await ensureManagedRuntime(state, {
    install: async () => {installed = true},
    inspect: async python => {assert.equal(installed, true); assert.ok(python.startsWith(state.environment))},
  })
  assert.equal(result.version, CURRENT_VERSION)
  assert.equal(await readFile(oldMarker, 'utf8'), oldText)
  assert.equal(JSON.parse(await readFile(state.marker, 'utf8')).fingerprint, state.key)
})

test('invalid current marker is repaired only after install and inspection', async () => {
  for (const marker of ['{broken', 'null', {version: '0.1.2', fingerprint: 'a'.repeat(64)}]) {
    const state = await managedFixture(marker)
    const steps = []
    await ensureManagedRuntime(state, {
      install: async () => {steps.push('install')},
      inspect: async () => {steps.push('inspect')},
    })
    assert.deepEqual(steps, ['install', 'inspect'])
    const ready = JSON.parse(await readFile(state.marker, 'utf8'))
    assert.equal(ready.version, state.version)
    assert.equal(ready.fingerprint, state.key)
  }
})

test('disabled setup preserves invalid markers and does not repair', async () => {
  const state = await managedFixture('{broken')
  await assert.rejects(ensureManagedRuntime({...state, autoSetup: false}, {
    install: async () => {throw Error('Unexpected installation')},
    inspect: async () => {throw Error('Unexpected inspection')},
  }), /RUNTIME_MARKER_MISMATCH/)
  assert.equal(await readFile(state.marker, 'utf8'), '{broken')
})

test('a ready marker cannot hide a missing command reference', async () => {
  const state = await managedFixture({version: CURRENT_VERSION, fingerprint: 'b'.repeat(64)})
  let installs = 0, inspections = 0
  await ensureManagedRuntime(state, {
    install: async () => {installs++},
    inspect: async () => {
      inspections++
      if (!installs) throw Error('COMMAND_REFERENCE_UNAVAILABLE')
    },
  })
  assert.equal(installs, 1)
  assert.equal(inspections, 2)
})

test('a failed repair never publishes a replacement ready marker', async () => {
  const state = await managedFixture('{broken')
  await assert.rejects(ensureManagedRuntime(state, {
    install: async () => {},
    inspect: async () => {throw Error('COMMAND_REFERENCE_UNAVAILABLE')},
  }), /COMMAND_REFERENCE_UNAVAILABLE/)
  assert.equal(await readFile(state.marker, 'utf8'), '{broken')
})

test('stop and diagnose do not initialize state or download a runtime', async () => {
  const root = await mkdtemp(join(tmpdir(), 'hcl-read-only-'))
  const state = join(root, 'absent-state'), runtime = join(root, 'absent-runtime')
  const launcher = join(PACKAGE_ROOT, 'dsh', 'launcher.mjs')
  const options = ['--state-dir', state, '--runtime-dir', runtime]
  const stopped = JSON.parse((await run(process.execPath, [launcher, ...options, '--cli', 'stop'])).stdout)
  assert.equal(stopped.status, 'not_running')
  const diagnostic = JSON.parse((await run(process.execPath, [launcher, ...options, '--diagnose'])).stdout)
  assert.equal(diagnostic.alignment, 'needs_attention')
  assert.equal(diagnostic.worker.status, 'not_running')
  assert.equal(diagnostic.mcpToolRegistry, 'verify_in_DSH')
  await assert.rejects(access(state), {code: 'ENOENT'})
  await assert.rejects(access(runtime), {code: 'ENOENT'})
})
