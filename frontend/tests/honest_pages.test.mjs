import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

// What the pages show is what the server does: nothing is made up in the browser and presented as real.
const source = (path) => readFileSync(new URL(`../app/${path}`, import.meta.url), 'utf8')

test('the settings page makes no API keys or invitations in the browser', () => {
  const settings = source('pages/settings.vue')
  for (const made of ['Math.random', 'Generate Token', 'Send Invite', "activeTab === 'keys'", "activeTab === 'team'"]) {
    assert.equal(settings.includes(made), false, made)
  }
  assert.match(settings, /'ravel_api_keys'\]\) localStorage\.removeItem\(name\)/)
})

test('the store keeps no API keys', () => {
  const store = source('composables/useStore.ts')
  for (const made of ['apiKeys', 'createApiKey', 'ravel_api_keys']) assert.equal(store.includes(made), false, made)
})

test('the threat map says that its events are made up', () => {
  const map = source('components/LiveThreatMap.vue')
  assert.match(map, /Threat Map \(demo\)/)
  assert.match(map, /made-up events: it does not show this server's traffic/)
  assert.equal(map.includes('LIVE'), false)
})

test('a chat shows no time to first token, which the server does not measure', () => {
  assert.equal(source('pages/chat/[id].vue').includes('ttft'), false)
  assert.equal(source('pages/docs.vue').includes('ttft'), false)
})

test('the docs page installs packages that exist, with their real API', () => {
  const docs = source('pages/docs.vue')
  for (const made of ['ravel-security-sdk', '@ravel/sdk', 'RavelClient(endpoint=']) assert.equal(docs.includes(made), false, made)
  assert.match(docs, /pip install ravel-security<\/pre>/)
  assert.match(docs, /from ravel import check/)
  assert.match(docs, /npm install ravel-security<\/pre>/)
})

test('a chat shows no per-token values, which the server does not measure', () => {
  for (const page of ['pages/chat/[id].vue', 'pages/docs.vue']) {
    assert.equal(source(page).includes('token_stats'), false, page)
    assert.equal(source(page).includes('CONTRASTED'), false, page)
  }
})
