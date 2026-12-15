import assert from 'node:assert/strict'
import test from 'node:test'

import { HttpError, createApiClient, encodeQuery } from '../src/api/apiClient.js'

test('encodeQuery omits empty values and encodes repository names', () => {
  assert.equal(encodeQuery({ repo: 'order service', search: '', limit: 10 }), 'repo=order+service&limit=10')
})

test('api client uses the injected fetch adapter', async () => {
  const calls = []
  const client = createApiClient(async (url) => {
    calls.push(url)
    return { ok: true, headers: { get: () => 'application/json' }, json: async () => ({ ok: true }) }
  })
  assert.deepEqual(await client.get('/api/knowledge', { repo: 'orders' }), { ok: true })
  assert.deepEqual(calls, ['/api/knowledge?repo=orders'])
})

test('api client sends DELETE requests', async () => {
  const calls = []
  const client = createApiClient(async (url, options) => {
    calls.push([url, options.method])
    return { ok: true, headers: { get: () => 'application/json' }, json: async () => ({ ok: true }) }
  })
  assert.deepEqual(await client.delete('/api/repos/orders'), { ok: true })
  assert.deepEqual(calls, [['/api/repos/orders', 'DELETE']])
})

test('api client exposes a consistent HTTP error', async () => {
  const client = createApiClient(async () => ({
    ok: false, status: 404, statusText: 'Not Found',
    headers: { get: () => 'application/json' }, json: async () => ({ detail: 'missing' }),
  }))
  await assert.rejects(client.get('/missing'), (error) => {
    assert.ok(error instanceof HttpError)
    assert.equal(error.status, 404)
    assert.equal(error.message, 'missing')
    return true
  })
})

test('api client formats validation detail arrays for display', async () => {
  const client = createApiClient(async () => ({
    ok: false, status: 422, statusText: 'Unprocessable Entity',
    headers: { get: () => 'application/json' },
    json: async () => ({ detail: [{ loc: ['body', 'repo'], msg: 'Field required' }, { msg: 'Bad path' }] }),
  }))
  await assert.rejects(client.get('/api/repos'), (error) => {
    assert.ok(error instanceof HttpError)
    assert.equal(error.status, 422)
    assert.equal(error.message, 'body.repo: Field required; Bad path')
    return true
  })
})

test('api client wraps malformed JSON responses in a typed error', async () => {
  const client = createApiClient(async () => ({
    ok: true, status: 200,
    headers: { get: () => 'application/json' },
    json: async () => { throw new SyntaxError('Unexpected token <') },
  }))
  await assert.rejects(client.get('/api/broken'), (error) => {
    assert.ok(error instanceof HttpError)
    assert.equal(error.status, 200)
    assert.equal(error.message, 'Response could not be read')
    return true
  })
})

test('api client treats 204 responses as empty', async () => {
  const client = createApiClient(async () => ({
    ok: true, status: 204,
    headers: { get: () => 'application/json' },
    json: async () => { throw new Error('should not read a 204 body') },
  }))
  assert.equal(await client.get('/api/empty'), null)
})
