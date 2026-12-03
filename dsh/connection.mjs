// Keep activation pending while the official bridge retries an initial failure.
// Only its connected status proves that the initial tool synchronization ended.
export function waitForConnection(status, {signal, timeoutMs} = {}) {
  if (!status) return Promise.reject(Error('MCP_STATUS_UNAVAILABLE: cannot verify MCP readiness'))
  return new Promise((resolve, reject) => {
    let settled = false, unsubscribe = () => {}, lastError = ''
    const finish = error => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      unsubscribe()
      signal?.removeEventListener('abort', abort)
      error ? reject(error) : resolve()
    }
    const abort = () => finish(Error('MCP_STARTUP_CANCELLED: plugin unloaded during startup'))
    const timer = setTimeout(() => finish(Error('MCP_STARTUP_TIMEOUT: connection and tool discovery exceeded ' +
      `${timeoutMs} ms${lastError ? '; last failure: ' + lastError : ''}`)), Math.max(0, timeoutMs))
    const observe = value => {
      if (value.lastError) lastError = value.lastError
      if (value.state === 'connected') finish()
      else if (value.state === 'failed' || value.state === 'waiting-credentials') {
        finish(Error(`MCP_STARTUP_FAILED: ${value.reason || value.state}${lastError ? '; ' + lastError : ''}`))
      } else if (value.state === 'disposed') abort()
    }
    signal?.addEventListener('abort', abort, {once: true})
    if (signal?.aborted) {abort(); return}
    unsubscribe = status.onChange(observe)
    if (settled) unsubscribe()
    else observe(status.current())
  })
}

export async function connectBridge(ctx, bridge, config) {
  const controller = new AbortController()
  const removeUnloadListener = ctx.on('internal/plugin', fiber => {
    if (fiber === ctx.fiber && fiber.uid === null) controller.abort()
  }, {global: true})
  const startedAt = performance.now()
  try {
    // failOnStartupError would roll back this fiber on the first failed
    // generation and dispose the supervisor before it can perform a retry.
    await bridge.apply(ctx, {...config, failOnStartupError: false})
    await waitForConnection(bridge.connectionStatusOf(ctx.fiber), {
      signal: controller.signal,
      timeoutMs: config.startupTimeoutMs - (performance.now() - startedAt),
    })
  } finally {
    removeUnloadListener()
  }
}
