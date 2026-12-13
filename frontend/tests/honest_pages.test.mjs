import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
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

test('the docs page names ravel-security with its real API, and installs it from GitHub until its first release', () => {
  const docs = source('pages/docs.vue')
  for (const made of ['ravel-security-sdk', '@ravel/sdk', 'RavelClient(endpoint=']) assert.equal(docs.includes(made), false, made)
  assert.match(docs, /from ravel import check/)
  assert.match(docs, /until the first release is on PyPI/i)
  assert.match(docs, /pip install "git\+https:\/\/github\.com\/Syf-Almjd\/Ravel\.git#subdirectory=packages\/ravel-check"/)
  assert.match(docs, /until the first release is on npm/i)
  assert.match(docs, /https:\/\/github\.com\/Syf-Almjd\/Ravel\/blob\/main\/docs\/for-agents\.md/)
})

test('a chat shows no per-token values, which the server does not measure', () => {
  for (const page of ['pages/chat/[id].vue', 'pages/docs.vue']) {
    assert.equal(source(page).includes('token_stats'), false, page)
    assert.equal(source(page).includes('CONTRASTED'), false, page)
  }
})

test('the landing page claims only what exists and takes the version from the server', () => {
  const page = source('pages/index.vue')
  for (const made of ['v2.4', 'OpenAI', 'Anthropic', 'Gemini', 'commercial APIs', 'tool call', 'memory poisoning', '30+']) {
    assert.equal(page.includes(made), false, made)
  }
  assert.match(page, /\/api\/health`\)\)\.version/)
})

test('the walkthrough and the example session say they are illustrations, with no times or scores', () => {
  const sandbox = source('components/InteractiveSandbox.vue')
  assert.match(sandbox, /Illustration/)
  assert.match(sandbox, /nothing is sent to a server/)
  for (const made of ['latency', 'score:', 'ms<']) assert.equal(sandbox.includes(made), false, made)
  assert.match(source('components/TerminalMock.vue'), /illustration/)
  assert.equal(source('components/TerminalMock.vue').includes('SILENT_TERMINATE'), false)
})

test('no page states a stage time that was not measured', () => {
  const timed = /\d+(\.\d+)?\s*ms</
  for (const page of ['pages/index.vue', 'components/InteractiveSandbox.vue', 'pages/security.vue', 'pages/docs.vue']) {
    assert.equal(timed.test(source(page)), false, page)
  }
  assert.equal(source('pages/security.vue').includes('&lt; 0.1ms'), false)
})

test('the guard and the DoLa check are described as what they are, not as reading the model\'s layers', () => {
  for (const page of ['pages/chat.vue', 'pages/docs.vue', 'pages/index.vue', 'components/InteractiveSandbox.vue']) {
    const text = source(page)
    for (const made of ['early layer', 'late layer', 'Layer Contrast', 'layer decoding', 'contrasted layer', 'early vs late']) {
      assert.equal(text.includes(made), false, `${page}: ${made}`)
    }
  }
})

test('the dashboard lists no node that the server does not have', () => {
  assert.equal(source('pages/dashboard.vue').includes('Provider API Proxy'), false)
})

test('the app has no page unrelated to Ravel', () => {
  assert.equal(existsSync(new URL('../app/pages/retro.vue', import.meta.url)), false)
})

test('the landing page says hidden characters are removed and flagged, not refused', () => {
  const page = source('pages/index.vue')
  assert.equal(/hidden characters[^.;]*are refused/i.test(page), false)
  assert.match(page, /Hidden characters are removed from a prompt and flagged; prompts with injection phrases, blocklisted requests or a high classifier score are refused before the model is asked/)
})

test('the landing page says the dashboard shows only the total time', () => {
  const page = source('pages/index.vue')
  assert.equal(page.includes("time is measured for every request and shown in the chat's diagnostics and on the dashboard"), false)
  assert.match(page, /the dashboard shows the total/)
  assert.equal(source('pages/dashboard.vue').match(/metrics\?\.(sanitizer|guard_slm|ease|drag|dola)_ms/), null)
})

test('a stage the server did not run shows "not run", not 0.0 ms', () => {
  const security = source('pages/security.vue')
  assert.equal(security.includes('guard_slm_ms ?? 0'), false)
  assert.match(security, /formatLatency\(t\.metrics\?\.guard_slm_ms\)/)
  for (const page of ['pages/security.vue', 'pages/chat/[id].vue']) {
    assert.match(source(page), /if \(ms === undefined \|\| ms === null\) return 'not run'/, page)
  }
})
