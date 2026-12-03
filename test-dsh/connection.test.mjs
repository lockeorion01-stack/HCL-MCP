import assert from 'node:assert/strict'
import test from 'node:test'
import { connectBridge, waitForConnection } from '../dsh/connection.mjs'

function statusCell(initial = {state: 'connecting', attempt: 0}) {
  let value = initial
  const listeners = new Set()
  return {
    current: () => value,
    onChange: listener => {listeners.add(listener); return () => listeners.delete(listener)},
    publish: next => {value = next; for (const listener of [...listeners]) listener(value)},
    observers: () => listeners.size,
  }
}

test('activation waits through initial retries until tools are connected', async () => {
  const status = statusCell()
  let resolved = false
  const pending = waitForConnection(status, {timeoutMs: 1000}).then(() => {resolved = true})
  status.publish({state: 'reconnecting', attempt: 1, lastError: 'Connection closed'})
  await Promise.resolve()
  assert.equal(resolved, false)
  status.publish({state: 'connected', toolCount: 21})
  await pending
  assert.equal(resolved, true)
  assert.equal(status.observers(), 0)
})

test('already synchronized tools finish activation without waiting for another event', async () => {
  const status = statusCell({state: 'connected', toolCount: 21})
  await waitForConnection(status, {timeoutMs: 1000})
  assert.equal(status.observers(), 0)
})

test('exhausted retries reject activation with the actual last failure', async () => {
  const status = statusCell()
  const pending = waitForConnection(status, {timeoutMs: 1000})
  status.publish({state: 'failed', reason: 'gave-up', lastError: 'WORKER_VERSION_MISMATCH'})
  await assert.rejects(pending, /MCP_STARTUP_FAILED: gave-up; WORKER_VERSION_MISMATCH/)
  assert.equal(status.observers(), 0)
})

test('startup has one overall deadline across reconnect attempts', async () => {
  const status = statusCell({state: 'reconnecting', lastError: 'Connection closed'})
  await assert.rejects(waitForConnection(status, {timeoutMs: 15}), /MCP_STARTUP_TIMEOUT.*Connection closed/)
  assert.equal(status.observers(), 0)
})

test('unload cancels pending activation and removes its observer', async () => {
  const status = statusCell()
  const controller = new AbortController()
  const pending = waitForConnection(status, {signal: controller.signal, timeoutMs: 1000})
  controller.abort()
  await assert.rejects(pending, /MCP_STARTUP_CANCELLED/)
  assert.equal(status.observers(), 0)
  await assert.rejects(waitForConnection(status, {signal: controller.signal, timeoutMs: 1000}),
    /MCP_STARTUP_CANCELLED/)
  assert.equal(status.observers(), 0)
})

test('bridge activation preserves the supervisor while requiring synchronized readiness', async () => {
  const status = statusCell()
  const fiber = {uid: 'test'}
  let unload, removed = false, returned = false
  const context = {fiber, on(event, callback) {
    assert.equal(event, 'internal/plugin')
    unload = callback
    return () => {removed = true}
  }}
  const bridge = {
    async apply(ctx, config) {
      assert.equal(ctx, context)
      assert.equal(config.failOnStartupError, false)
      status.publish({state: 'reconnecting', lastError: 'Connection closed'})
    },
    connectionStatusOf: owner => {assert.equal(owner, fiber); return status},
  }
  const pending = connectBridge(context, bridge, {startupTimeoutMs: 1000, failOnStartupError: true})
    .then(() => {returned = true})
  await Promise.resolve()
  assert.equal(returned, false)
  unload({uid: null})
  assert.equal(returned, false)
  status.publish({state: 'connected', toolCount: 21})
  await pending
  assert.equal(returned, true)
  assert.equal(removed, true)
})

test('bridge unload during its first attempt cancels activation instead of hanging', async () => {
  const fiber = {uid: 'test'}
  const status = statusCell()
  let unload, removed = false
  const context = {fiber, on: (event, callback) => {unload = callback; return () => {removed = true}}}
  const bridge = {
    async apply() {fiber.uid = null; unload(fiber)},
    connectionStatusOf: () => status,
  }
  await assert.rejects(connectBridge(context, bridge, {startupTimeoutMs: 1000}), /MCP_STARTUP_CANCELLED/)
  assert.equal(removed, true)
  assert.equal(status.observers(), 0)
})
