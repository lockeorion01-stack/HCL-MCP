import { createHash } from 'node:crypto'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

export async function withMutex(key, action, {signal, platform = process.platform} = {}) {
  if (signal?.aborted) throw Error('CANCELLED')
  // Automatic installation is Windows-only. Custom Python on other platforms uses Python file locks.
  if (platform !== 'win32') return action(signal)
  const name = 'Local\\HclMcp-' + createHash('sha256').update(key).digest('hex').slice(0, 32)
  const child = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
    '-File', fileURLToPath(new URL('./mutex.ps1', import.meta.url)), '-Name', name],
  {windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'], shell: false})
  let buffer = '', stderr = '', ready = false, releasing = false, rejectReady
  const lost = new AbortController()
  const combined = signal ? AbortSignal.any([signal, lost.signal]) : lost.signal
  const abort = () => child.kill()
  const exited = new Promise(resolve => child.once('close', code => resolve(code)))
  const acquired = new Promise((resolve, reject) => {
    rejectReady = reject
    child.stdout.on('data', chunk => {
      buffer += chunk
      if (!ready && buffer.includes('LOCKED')) {ready = true; resolve()}
    })
    child.stderr.on('data', chunk => {stderr = (stderr + chunk).slice(-4000)})
    child.once('error', reject)
    child.once('close', () => {
      if (!ready) reject(Error('MUTEX_FAILED: ' + stderr))
      else if (!releasing) lost.abort(Error('MUTEX_OWNER_LOST'))
    })
  })
  acquired.catch(() => {})
  child.stdin.on('error', () => {})
  combined.addEventListener('abort', abort, {once: true})
  const timeout = setTimeout(() => {rejectReady(Error('MUTEX_TIMEOUT')); child.kill()}, 910000)
  try {
    if (combined.aborted) {child.kill(); throw Error('CANCELLED')}
    await acquired
    return await action(combined)
  } finally {
    releasing = true
    clearTimeout(timeout)
    combined.removeEventListener('abort', abort)
    child.stdin.end('\n')
    const timer = setTimeout(() => child.kill(), 5000)
    await exited
    clearTimeout(timer)
  }
}
