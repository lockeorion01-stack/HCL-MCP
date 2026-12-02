import { createHash } from 'node:crypto'
import { constants } from 'node:fs'
import { access, copyFile, mkdir, readFile, readdir, realpath, rename, stat, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { PACKAGE_ROOT, within } from './options.mjs'
import { run } from './process.mjs'
import { withMutex } from './lock.mjs'
import { maintainWorker } from './maintenance.mjs'

export const UV_VERSION = '0.13.12'
export const UV_URL = `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-pc-windows-msvc.zip`
export const UV_SHA256 = '12c4aa5774d2924cbc8b9b7a6b351951f9dfc5d7f11995742ed558434114bd1d'
const archiveScript = fileURLToPath(new URL('./archive.ps1', import.meta.url))

export async function exists(path) {
  try {await access(path); return true} catch (error) {if (error.code === 'ENOENT') return false; throw error}
}

export async function packageInfo(root = PACKAGE_ROOT) {
  const manifest = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'))
  const project = await readFile(join(root, 'pyproject.toml'), 'utf8')
  const version = /^version\s*=\s*"([^"]+)"/m.exec(project)?.[1]
  if (!version || manifest.version !== version) throw Error('PACKAGE_VERSION_MISMATCH')
  return {version}
}

export async function fingerprint(root = PACKAGE_ROOT) {
  const hash = createHash('sha256').update('hcl-dsh-runtime-v2\n')
  for (const filename of ['pyproject.toml', 'uv.lock']) {
    hash.update(filename).update((await readFile(join(root, filename), 'utf8')).replaceAll('\r\n', '\n'))
  }
  async function walk(directory, prefix) {
    for (const item of (await readdir(directory, {withFileTypes: true})).sort((a, b) => a.name.localeCompare(b.name))) {
      if (item.name === '__pycache__') continue
      if (item.isSymbolicLink()) throw Error('PACKAGE_SYMLINK: Python source must be regular files')
      if (item.isDirectory()) await walk(join(directory, item.name), prefix + item.name + '/')
      else if (item.name.endsWith('.py') || item.name === 'command_reference.yaml') {
        hash.update(prefix + item.name).update((await readFile(join(directory, item.name), 'utf8')).replaceAll('\r\n', '\n'))
      }
    }
  }
  await walk(join(root, 'src', 'hcl_mcp'), 'src/hcl_mcp/')
  return hash.digest('hex')
}

export async function verifyArchive(filename) {
  const actual = createHash('sha256').update(await readFile(filename)).digest('hex')
  if (actual !== UV_SHA256) throw Error('UV_CHECKSUM_MISMATCH: runtime archive rejected')
}

export function assertUvVersion(output) {
  // Official uv builds include commit/date/target metadata after the semver.
  if (!/^uv 0\.13\.12(?:[ \t]+\([^\r\n]*\))?$/.test(output.trim())) throw Error('UV_VERSION_MISMATCH')
}

async function ensureUv(options, {signal, log}) {
  const toolRoot = join(options.runtimeDir, 'tools', `uv-${UV_VERSION}`)
  const binary = join(toolRoot, 'uv.exe')
  if (await exists(binary)) {
    const found = await run(binary, ['--version'], {signal, timeout: 10000})
    assertUvVersion(found.stdout)
    return binary
  }
  await mkdir(toolRoot, {recursive: true})
  const archive = join(toolRoot, 'uv.zip')
  log('Downloading the pinned uv runtime; progress is not MCP stdout.')
  if (await exists(archive)) {
    // A previous interrupted/incorrect download must not be executed or treated as ready.
    try {await verifyArchive(archive)} catch {await download()}
  } else await download()
  await verifyArchive(archive)
  const extracted = join(toolRoot, 'verified-' + Date.now())
  await run('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
    '-File', archiveScript, '-Operation', 'extract', '-Source', archive, '-Destination', extracted], {signal})
  const source = join(extracted, 'uv.exe')
  if (!(await exists(source))) throw Error('UV_ARCHIVE_LAYOUT: uv.exe missing')
  // toolRoot is installer-owned and the per-runtime mutex is held.
  await rename(source, binary)
  return binary

  async function download() {
    await run('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
      '-File', archiveScript, '-Operation', 'download', '-Source', UV_URL, '-Destination', archive], {signal})
  }
}

export async function readPythonInfo(python, {signal} = {}) {
  const script = `import json,sys,hcl_mcp
from pathlib import Path
info = {"version": hcl_mcp.__version__, "python": list(sys.version_info[:3]),
        "executable": sys.executable, "package_path": str(Path(hcl_mcp.__file__).resolve())}
try:
    from hcl_mcp.command_reference import CommandSearch, search_commands
    lookup = search_commands(CommandSearch(query="trunk", limit=1))
    info["command_reference"] = {"available": bool(lookup.items and lookup.items[0].id == "trunk"),
                                 "catalog_version": lookup.catalog_version}
except Exception as error:
    info["command_reference"] = {"available": False, "error": type(error).__name__}
print(json.dumps(info))`
  const result = await run(python, ['-I', '-B', '-X', 'utf8', '-c', script],
  {signal, timeout: 30000, env: {...process.env, PYTHONUTF8: '1'}})
  return JSON.parse(result.stdout)
}

export async function inspectPython(python, version, hooks = {}) {
  const info = await readPythonInfo(python, hooks)
  if (info.python[0] !== 3 || info.python[1] < 12) throw Error('PYTHON_VERSION: Python 3.12+ required')
  if (info.version !== version) throw Error(`CORE_VERSION_MISMATCH: expected ${version}, found ${info.version}`)
  if (!info.command_reference.available) throw Error('COMMAND_REFERENCE_UNAVAILABLE: cached Python command reference is missing or invalid')
  return info
}

export async function ensureManagedRuntime({environment, version, key, autoSetup},
  {inspect, install, log = () => {}, signal} = {}) {
  const python = join(environment, 'Scripts', 'python.exe')
  const marker = join(environment, 'hcl-runtime-ready.json')
  let markerError
  if (await exists(marker)) {
    try {
      const ready = JSON.parse(await readFile(marker, 'utf8'))
      if (ready?.fingerprint !== key || ready?.version !== version) throw Error('RUNTIME_MARKER_MISMATCH')
    } catch (error) {
      if (!(error instanceof SyntaxError) && error.message !== 'RUNTIME_MARKER_MISMATCH') throw error
      markerError = Error('RUNTIME_MARKER_MISMATCH: current fingerprint directory has an invalid ready marker')
    }
    if (markerError && !autoSetup) throw markerError
    if (!markerError) {
      try {
        await inspect(python)
        return {pythonExecutable: python, version, managedRuntime: true, fingerprint: key}
      } catch (error) {
        if (!autoSetup || signal?.aborted) throw error
        log('Managed environment needs repair; reinstalling the locked application.')
      }
    } else log('Current runtime marker is invalid; reinstalling before replacing it. Historical runtime directories are preserved.')
  } else if (!autoSetup) throw Error('RUNTIME_NOT_READY: enable autoSetup or configure pythonExecutable')
  if (signal?.aborted) throw Error('CANCELLED')
  await install()
  await inspect(python)
  const temp = marker + `.${process.pid}.tmp`
  await writeFile(temp, JSON.stringify({version, fingerprint: key, pythonExecutable: python}) + '\n')
  await rename(temp, marker)
  log('Python runtime ready. No device configuration has been executed.')
  return {pythonExecutable: python, version, managedRuntime: true, fingerprint: key}
}

export async function ensurePython(options, {signal, log = () => {}} = {}) {
  const {version} = await packageInfo()
  if (options.pythonExecutable) {
    await inspectPython(options.pythonExecutable, version, {signal})
    return {pythonExecutable: options.pythonExecutable, version, managedRuntime: false}
  }
  if (process.platform !== 'win32' || process.arch !== 'x64') {
    throw Error('AUTO_SETUP_PLATFORM: managed runtime needs Windows x64; configure an existing pythonExecutable')
  }
  const key = await fingerprint()
  const environment = join(options.runtimeDir, 'python-envs', key.slice(0, 24))
  log(`Package ${version}; managed runtime fingerprint ${key.slice(0, 24)}.`)
  return withMutex('runtime:' + options.runtimeDir, async signal => ensureManagedRuntime(
    {environment, version, key, autoSetup: options.autoSetup}, {
      signal, log, inspect: python => inspectPython(python, version, {signal}),
      install: async () => {
        const uv = await ensureUv(options, {signal, log})
        const env = {...process.env, PYTHONUTF8: '1', UV_LINK_MODE: 'copy',
          UV_PYTHON_INSTALL_DIR: join(options.runtimeDir, 'python'),
          UV_PROJECT_ENVIRONMENT: environment, UV_CACHE_DIR: join(options.runtimeDir, 'uv-cache')}
        log('Preparing Python 3.12 in the user runtime directory.')
        await run(uv, ['python', 'install', '3.12', '--no-bin'], {env, signal, onStderr: log})
        log('Installing the locked Python application and live-device dependencies.')
        await run(uv, ['sync', '--project', PACKAGE_ROOT, '--locked', '--extra', 'live',
          '--no-dev', '--no-editable', '--reinstall-package', 'hcl-mcp-workbench', '--python', '3.12'],
        {env, signal, onStderr: log})
      },
    }), {signal})
}

export async function diagnose(options, hooks = {}) {
  const {version} = await packageInfo()
  const key = await fingerprint()
  const environment = join(options.runtimeDir, 'python-envs', key.slice(0, 24))
  const python = options.pythonExecutable || join(environment, 'Scripts', 'python.exe')
  const result = {packageVersion: version, packageRoot: PACKAGE_ROOT,
    stateDir: options.stateDir, runtimeDir: options.runtimeDir,
    managedRuntime: !options.pythonExecutable, expectedFingerprint: key,
    pythonExecutable: python, mcpToolRegistry: 'verify_in_DSH'}
  if (!options.pythonExecutable) {
    const marker = join(environment, 'hcl-runtime-ready.json')
    result.markerPath = marker
    try {
      result.marker = JSON.parse(await readFile(marker, 'utf8'))
      result.markerMatches = result.marker?.fingerprint === key && result.marker?.version === version
    } catch (error) {result.markerMatches = false; result.markerError = error.message}
  }
  try {result.python = await readPythonInfo(python, hooks)}
  catch (error) {result.pythonError = error.message}
  try {
    const worker = await maintainWorker(options, 'inspect', hooks)
    result.worker = {...worker.worker, status: worker.status, stateDir: worker.state_dir,
      maintenancePython: worker.maintenance_python}
  }
  catch (error) {result.workerError = error.message}
  result.alignment = result.python?.version === version && result.python?.command_reference?.available &&
    (options.pythonExecutable || result.markerMatches) && result.worker?.status === 'running' &&
    result.worker?.version === version ? 'aligned' : 'needs_attention'
  return result
}

function parseResult(result) {
  const value = JSON.parse(result.stdout)
  if (value.error) throw Error(`${value.error.code}: ${value.error.message}`)
  return value
}

export async function ensureState(options, runtime, {signal, log = () => {}} = {}) {
  const python = runtime.pythonExecutable
  const cli = args => run(python, ['-I', '-X', 'utf8', '-m', 'hcl_mcp', '--home', options.stateDir, ...args],
    {signal, env: {...process.env, PYTHONUTF8: '1'}, timeout: 120000})
  return withMutex('state:' + options.stateDir, async signal => {
    const settingsPath = join(options.stateDir, 'settings.json')
    const labs = join(options.stateDir, 'labs')
    if (!(await exists(settingsPath))) {
      if (!options.autoSetup) throw Error('STATE_NOT_INITIALIZED: initialize the configured stateDir first')
      const roots = [...options.projectRoots]
      if (options.seedDemo || roots.length === 0) {await mkdir(labs, {recursive: true}); roots.push(labs)}
      for (const root of roots) if (!(await stat(root)).isDirectory()) throw Error('PROJECT_ROOT_NOT_DIRECTORY')
      parseResult(await cli(['init', ...roots.flatMap(p => ['--root', p])]))
      log('Initialized local state with explicit project roots.')
    }
    const settings = JSON.parse(await readFile(settingsPath, 'utf8'))
    const actualRoots = await Promise.all(settings.roots.map(p => realpath(p)))
    if (options.projectRoots.length) {
      const expected = [...options.projectRoots, ...(options.seedDemo ? [labs] : [])]
      const canonical = paths => [...new Set(paths.map(p => process.platform === 'win32' ? resolve(p).toLowerCase() : resolve(p)))].sort()
      const wanted = canonical(await Promise.all(expected.map(p => realpath(p))))
      if (JSON.stringify(wanted) !== JSON.stringify(canonical(actualRoots))) {
        throw Error('STATE_ROOTS_MISMATCH: existing roots are preserved; review them or choose a new stateDir')
      }
    }
    if (options.seedDemo && actualRoots.some(root => within(root, labs))) {
      await mkdir(labs, {recursive: true})
      for (const filename of ['demo.lab.yaml', 'intent.yaml', 'live.lab.yaml.example']) {
        const target = join(labs, filename)
        try {await copyFile(join(PACKAGE_ROOT, 'examples', filename), target, constants.COPYFILE_EXCL)}
        catch (error) {if (error.code !== 'EEXIST') throw error}
      }
      const source = await readFile(join(PACKAGE_ROOT, 'examples', 'demo.lab.yaml'))
      const target = join(labs, 'demo.lab.yaml')
      if (source.equals(await readFile(target))) {
        try {parseResult(await cli(['register', target]))}
        catch (error) {if (!String(error.message).includes('ALREADY_EXISTS')) throw error}
      } else log('Edited demo manifest preserved; automatic registration skipped.')
    }
    const doctor = parseResult(await cli(['doctor']))
    if (doctor.version !== runtime.version) {
      throw Error(`WORKER_VERSION_MISMATCH: existing Worker ${doctor.version}; finish its tasks, use --cli stop, and reload ${runtime.version}`)
    }
    return {...runtime, stateDir: options.stateDir, projectRoots: actualRoots}
  }, {signal})
}

export async function prepare(options, hooks) {
  const runtime = await ensurePython(options, hooks)
  return ensureState(options, runtime, hooks)
}
