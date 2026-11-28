// Revisit: when axios or follow-redirects is upgraded. · Last touched: 2026-11-28.
// Lane E: regression for the axios <1.20.0 / follow-redirects <=1.16.1 advisories.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import axios from 'axios'

const lock = JSON.parse(readFileSync(new URL('../package-lock.json', import.meta.url)))
const atLeast = (v, min) => {
  const a = v.split('.').map(Number), b = min.split('.').map(Number)
  for (let i = 0; i < 3; i++) if (a[i] !== b[i]) return a[i] > b[i]
  return true
}

test('locked axios and follow-redirects are outside the advisory ranges', () => {
  assert.ok(atLeast(lock.packages['node_modules/axios'].version, '1.20.0'))
  assert.ok(atLeast(lock.packages['node_modules/follow-redirects'].version, '1.16.2'))
})

test('prototype pollution cannot override method, headers or baseURL of a request', async () => {
  const seen = []
  const api = axios.create({ baseURL: '/api', timeout: 1000, adapter: async config => {
    seen.push({ method: config.method, url: config.url, baseURL: config.baseURL, auth: config.headers.get('Authorization'), x: config.headers.get('X-Evil') })
    return { data: {}, status: 200, statusText: 'OK', headers: {}, config }
  } })
  Object.prototype.method = 'delete'
  Object.prototype.baseURL = 'http://evil.invalid'
  Object.prototype.headers = { Authorization: 'Bearer stolen', 'X-Evil': '1' }
  try { await api.get('/health') } finally {
    delete Object.prototype.method; delete Object.prototype.baseURL; delete Object.prototype.headers
  }
  assert.equal(seen[0].method, 'get')
  assert.equal(seen[0].baseURL, '/api')
  assert.equal(seen[0].auth, undefined)
  assert.equal(seen[0].x, undefined)
})
