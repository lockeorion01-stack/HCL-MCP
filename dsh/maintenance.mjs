import { access, readdir } from 'node:fs/promises'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { run } from './process.mjs'

const helper = fileURLToPath(new URL('./maintenance.py', import.meta.url))

async function directories(path) {
  try {return (await readdir(path, {withFileTypes: true})).filter(item => item.isDirectory())}
  catch (error) {if (error.code === 'ENOENT') return []; throw error}
}

export async function maintenancePython(options, {signal} = {}) {
  const candidates = options.pythonExecutable ? [options.pythonExecutable] : [
    ...(await directories(join(options.runtimeDir, 'python-envs')))
      .filter(item => /^[a-f0-9]{24}$/.test(item.name)).sort((a, b) => a.name.localeCompare(b.name))
      .map(item => join(options.runtimeDir, 'python-envs', item.name, 'Scripts', 'python.exe')),
    ...(await directories(join(options.runtimeDir, 'python')))
      .filter(item => item.name.startsWith('cpython-3.')).sort((a, b) => b.name.localeCompare(a.name))
      .map(item => join(options.runtimeDir, 'python', item.name, 'python.exe')),
  ]
  for (const python of candidates) {
    if (signal?.aborted) throw Error('CANCELLED')
    try {
      await access(python)
      await run(python, ['-I', '-B', '-c', 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'],
        {signal, timeout: 10000})
      return python
    } catch (error) {if (signal?.aborted) throw error}
  }
  throw Error('MAINTENANCE_PYTHON_UNAVAILABLE: configure --python with an existing Python 3.12+; ' +
    'maintenance never downloads Python or requires an hcl_mcp installation')
}

export async function maintainWorker(options, action, hooks = {}) {
  // A new, uninitialized state cannot have a worker. Do not create it merely to stop it.
  try {await access(join(options.stateDir, 'worker.lock'))}
  catch (error) {
    if (error.code === 'ENOENT') return {status: 'not_running', state_dir: options.stateDir}
    throw error
  }
  const python = await maintenancePython(options, hooks)
  const result = await run(python, ['-I', '-B', '-X', 'utf8', helper, '--home', options.stateDir, action],
    {signal: hooks.signal, timeout: 120000, env: {...process.env, PYTHONUTF8: '1'}})
  return {...JSON.parse(result.stdout), maintenance_python: python}
}
