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

test('a conversation the server refuses is not made up in the browser, and the reason is shown', () => {
  const store = readFileSync(join(APP, 'composables/useStore.ts'), 'utf8')
  const create = store.slice(store.indexOf('const createConversation'), store.indexOf('const deleteConversation'))
  assert.ok(/showAlert\(err\.data\?\.detail/.test(create), 'the server\'s reason is shown')
  assert.ok(/return null/.test(create) && !/unshift\(fallback/i.test(create), 'nothing is made up')
  for (const [name, text] of sources()) {
    for (const call of text.matchAll(/const (\w+) = await createConversation\([^\n]*\n([^\n]*)/g)) {
      assert.ok(call[2].includes(`if (${call[1]})`), `${name} checks the conversation was made`)
    }
  }
})

test('a prompt in the address is put in the input box and never sent by itself', () => {
  const chat = readFileSync(join(APP, 'pages/chat/[id].vue'), 'utf8')
  const script = chat.slice(chat.indexOf('<script'))
  const mounted = script.slice(script.indexOf('onMounted('), script.indexOf('watch(activeId'))
  assert.ok(mounted.includes('route.query.init_prompt') && /promptInput\.value = initPrompt/.test(mounted), mounted)
  assert.ok(!/handleFormSubmit|\$fetch|requestSubmit|\.click\(/.test(mounted), 'nothing is sent when the page opens')
  // A message is sent only by the user: the form's submit button and the Enter key
  assert.deepEqual([...script.matchAll(/handleFormSubmit\(/g)].length, 1)
  assert.ok(/const handleEnterKey = [^]*?handleFormSubmit\(\)[^]*?\n}/.test(script))
  assert.ok(chat.includes('@submit.prevent="handleFormSubmit"'))
})

test('a logout the server could not complete is reported, and the login is kept unless the user says otherwise', () => {
  const auth = readFileSync(join(APP, 'composables/useAuth.ts'), 'utf8')
  const logout = auth.slice(auth.indexOf('const logout'), auth.indexOf('const fetchProfile'))
  assert.ok(!/finally/.test(logout), 'the login is not forgotten whatever the server answered')
  assert.ok(/err\.status !== 401\)[^]*?return err\.data\?\.detail/.test(logout), 'the server\'s reason is returned')
  // The login is forgotten in one place only: after the request, when the server ended the session or it had already ended
  assert.equal([...logout.matchAll(/clearAuth\(\)/g)].length, 1, logout)
  assert.ok(/\n {4}}\n {4}clearAuth\(\)\n {4}return null\n/.test(logout), logout)
  const sidebar = readFileSync(join(APP, 'components/Sidebar.vue'), 'utf8')
  assert.ok(/const failure = await logout\(\)\n {2}if \(failure && await showConfirm\([^]*?\)\) {\n {4}clearAuth\(\)/.test(sidebar), 'the user is asked')
})

test('the model choices come from the server, and a choice it does not allow is not sent', () => {
  const topbar = readFileSync(join(APP, 'components/Topbar.vue'), 'utf8')
  assert.ok(/v-for="name in models\.allowed"/.test(topbar) && !/<option value=/.test(topbar), 'no model list is written into the page')
  const store = readFileSync(join(APP, 'composables/useStore.ts'), 'utf8')
  assert.ok(store.includes('/api/models'), 'the store reads the allowed models')
  assert.ok(/models\.value\.allowed\.includes\(settings\.value\.selectedModel\) \? settings\.value\.selectedModel : null/.test(store))
  const chat = readFileSync(join(APP, 'pages/chat/[id].vue'), 'utf8')
  assert.ok(/model_name: chosenModel\(\)/.test(chat) && !/selectedModel/.test(chat), 'the chat sends only an allowed choice')
  const settings = readFileSync(join(APP, 'pages/settings.vue'), 'utf8')
  const choice = settings.slice(settings.indexOf('<select v-model="systemForm.selectedModel"'), settings.indexOf('</select>'))
  assert.match(choice, /^<select v-model="systemForm\.selectedModel"[^>]*>\s*<option v-for="name in models\.allowed"[^>]*>[^<]*<\/option>\s*$/)
  assert.ok(/systemForm\.selectedModel = chosenModel\(\) \|\| models\.value\.default/.test(settings), 'the settings page starts from an allowed model')
})
