import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'

// What the app's own source sends and keeps: read from every file under app/, so a new page is covered too.
const APP = new URL('../app/', import.meta.url).pathname

const sources = (dir = APP) =>
  readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return sources(path)
    return /\.(vue|ts|js)$/.test(entry.name) ? [[path.slice(APP.length), readFileSync(path, 'utf8')]] : []
  })

const matching = (pattern) => sources().filter(([, text]) => pattern.test(text)).map(([name]) => name)

test('the sources are read', () => {
  const names = sources().map(([name]) => name)
  assert.ok(names.includes('pages/settings.vue') && names.includes('pages/chat/[id].vue'), names.join(', '))
})

test('no request names a model server: the server uses the one it is deployed with', () => {
  assert.deepEqual(matching(/ollama_?endpoint/i), [])
})

test('no address carries the login token: it is sent in the Authorization header', () => {
  assert.deepEqual(matching(/[?&]token=/), [])
})

test('no provider key is kept in the browser, and one kept by an earlier version is removed', () => {
  assert.deepEqual(matching(/setItem\(\s*['"`]ravel_key_/), [])
  const settings = readFileSync(join(APP, 'pages/settings.vue'), 'utf8')
  for (const name of ['ravel_key_openai', 'ravel_key_anthropic', 'ravel_key_gemini']) assert.ok(settings.includes(`'${name}'`), name)
  assert.ok(/localStorage\.removeItem\(name\)/.test(settings), 'the settings page removes the old keys')
})

test('a refused chat message shows the reason the server gives', () => {
  const chat = readFileSync(join(APP, 'pages/chat/[id].vue'), 'utf8')
  assert.ok(/err\.data\?\.detail/.test(chat), 'the chat page shows err.data.detail')
})
