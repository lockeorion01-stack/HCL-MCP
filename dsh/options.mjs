import { homedir } from 'node:os'
import { isAbsolute, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

export const PACKAGE_ROOT = fileURLToPath(new URL('../', import.meta.url))

export function within(root, path) {
  const rel = relative(resolve(root), resolve(path))
  return rel === '' || (rel !== '..' && !rel.startsWith(`..${sep}`) && !isAbsolute(rel))
}

export function normalizeOptions(raw = {}, env = process.env) {
  const permitted = new Set(['pythonExecutable', 'stateDir', 'runtimeDir', 'projectRoots', 'autoSetup', 'seedDemo',
    'serverName', 'startupTimeoutMs', 'toolCallTimeoutMs'])
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw Error('INVALID_OPTIONS: expected object')
  for (const key of Object.keys(raw)) if (!permitted.has(key)) throw Error(`INVALID_OPTIONS: ${key}`)
  const base = env.LOCALAPPDATA || join(homedir(), '.local', 'share')
  const result = {
    pythonExecutable: raw.pythonExecutable || '',
    stateDir: raw.stateDir || join(base, 'HclMcp', 'dsh'),
    runtimeDir: raw.runtimeDir || join(base, 'HclMcp', 'runtimes'),
    projectRoots: raw.projectRoots ?? [],
    autoSetup: raw.autoSetup ?? true,
    seedDemo: raw.seedDemo ?? true,
  }
  for (const key of ['pythonExecutable', 'stateDir', 'runtimeDir']) {
    if (typeof result[key] !== 'string' || /[\0\r\n]/.test(result[key])) throw Error(`INVALID_OPTIONS: ${key}`)
    if (result[key] && !isAbsolute(result[key])) throw Error(`ABSOLUTE_PATH_REQUIRED: ${key}`)
  }
  for (const key of ['stateDir', 'runtimeDir']) {
    result[key] = resolve(result[key])
    if (within(PACKAGE_ROOT, result[key])) throw Error(`PACKAGE_PATH_READ_ONLY: ${key} must be outside the installed package`)
  }
  if (!Array.isArray(result.projectRoots) || result.projectRoots.length > 32 ||
      result.projectRoots.some(p => typeof p !== 'string' || !isAbsolute(p) || /[\0\r\n]/.test(p))) {
    throw Error('INVALID_PROJECT_ROOTS: use up to 32 absolute directories')
  }
  result.projectRoots = [...new Set(result.projectRoots.map(p => resolve(p)))]
  if (typeof result.autoSetup !== 'boolean' || typeof result.seedDemo !== 'boolean') throw Error('INVALID_OPTIONS: booleans required')
  return result
}
