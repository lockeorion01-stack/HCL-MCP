import { spawn } from 'node:child_process'

export function run(file, args, {signal, timeout = 900000, env = process.env, onStderr} = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(file, args, {env, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true, shell: false})
    let stdout = '', stderr = '', pendingErrorLine = '', settled = false, failure
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    const finish = (error, result) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      signal?.removeEventListener('abort', abort)
      error ? reject(error) : resolve(result)
    }
    const stop = error => {
      failure ??= error
      child.kill()
    }
    const abort = () => stop(Error('CANCELLED: bootstrap cancelled'))
    const timer = setTimeout(() => stop(Error(`PROCESS_TIMEOUT: ${timeout} ms`)), timeout)
    signal?.addEventListener('abort', abort, {once: true})
    if (signal?.aborted) abort()
    child.stdout.on('data', chunk => {
      stdout += chunk.toString('utf8')
      if (Buffer.byteLength(stdout) > 4 * 1024 * 1024) stop(Error('OUTPUT_TOO_LARGE'))
    })
    child.stderr.on('data', chunk => {
      const text = chunk.toString('utf8')
      stderr = (stderr + text).slice(-16000)
      pendingErrorLine += text
      const lines = pendingErrorLine.split(/[\r\n]+/)
      pendingErrorLine = lines.pop()
      for (const line of lines) if (line) onStderr?.(line)
    })
    child.stderr.on('end', () => {if (pendingErrorLine) onStderr?.(pendingErrorLine)})
    child.on('error', error => finish(error))
    child.on('close', (code, exitSignal) => {
      if (failure) return finish(failure)
      if (code !== 0) return finish(Error(`PROCESS_FAILED (${code ?? exitSignal}): ${stderr || stdout}`))
      finish(null, {stdout, stderr})
    })
  })
}
