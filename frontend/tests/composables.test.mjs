import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import { ref } from 'vue'

// The composables run as they do in the app, with Nuxt's helpers stood in for: shared state, the API base,
// and $fetch, which records each request and answers with what the test sets.
const state = new Map()
let requests = []
let answer = () => ({})

globalThis.useState = (key, init) => {
  if (!state.has(key)) state.set(key, ref(init()))
  return state.get(key)
}
globalThis.useRuntimeConfig = () => ({ public: { apiBase: '' } })
globalThis.$fetch = async (url, options = {}) => {
  requests.push({ url, ...options })
  return answer(url, options)
}
globalThis.navigateTo = () => {}
const { useAuth } = await import('../app/composables/useAuth.ts')
globalThis.useAuth = useAuth
const { useStore } = await import('../app/composables/useStore.ts')

const refused = (status, detail) => Object.assign(new Error(`HTTP ${status}`), { status, data: detail && { detail } })
const refuse = (status, detail) => () => { throw refused(status, detail) }

const loggedIn = async () => {
  const auth = useAuth()
  answer = () => ({ user: { id: 'u1', role: 'user' }, token: 'the-token' })
  assert.deepEqual(await auth.login('user@example.com', 'a-long-passphrase'), { success: true })
  requests = []
  answer = () => ({})
  return auth
}

beforeEach(() => {
  state.clear()
  requests = []
  answer = () => ({})
})

test('logout ends the session on the server, then forgets the login', async () => {
  const auth = await loggedIn()
  assert.equal(await auth.logout(), null)
  assert.deepEqual(requests.map(({ url, method, headers }) => [url, method, headers]),
    [['/api/auth/logout', 'POST', { Authorization: 'Bearer the-token' }]])
  assert.equal(auth.isAuthenticated.value, false)
})

test('a logout the server could not complete keeps the login and gives the reason', async () => {
  const auth = await loggedIn()
  answer = refuse(500, 'Logging out failed: the session could not be ended. Try again.')
  assert.equal(await auth.logout(), 'Logging out failed: the session could not be ended. Try again.')
  assert.equal(auth.isAuthenticated.value, true)
  answer = refuse(undefined)
  assert.equal(await auth.logout(), 'HTTP undefined')
  assert.equal(auth.isAuthenticated.value, true)
})

test('a session that had already ended is forgotten at logout', async () => {
  const auth = await loggedIn()
  answer = refuse(401, 'Authentication required')
  assert.equal(await auth.logout(), null)
  assert.equal(auth.isAuthenticated.value, false)
})

test('the models come from the server, and only an allowed choice is named', async () => {
  await loggedIn()
  const store = useStore()
  assert.equal(store.chosenModel(), null)
  answer = () => ({ default: 'gemma3:1b', allowed: ['gemma3:1b', 'llama3.2:1b'] })
  await store.fetchModels()
  assert.deepEqual(requests.map(({ url, headers }) => [url, headers]), [['/api/models', { Authorization: 'Bearer the-token' }]])
  for (const [chosen, named] of [['llama3.2:1b', 'llama3.2:1b'], ['gemma3:1b', 'gemma3:1b'], ['qwen2.5:1.5b', null],
    ['LLAMA3.2:1B', null], ['', null]]) {
    store.settings.value.selectedModel = chosen
    assert.equal(store.chosenModel(), named, chosen)
  }
})

test('a conversation the server refuses is not made up, and its reason is shown', async () => {
  await loggedIn()
  const store = useStore()
  answer = refuse(403, 'An account can have at most 2 conversations. Delete one to start another.')
  const made = store.createConversation()
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(store.dialog.value.isOpen, true)
  assert.equal(store.dialog.value.message, 'An account can have at most 2 conversations. Delete one to start another.')
  store.dialog.value.resolve(true)
  assert.equal(await made, null)
  assert.deepEqual(store.conversations.value, [])
})

test('a conversation the server makes is added and returned', async () => {
  await loggedIn()
  const store = useStore()
  answer = () => ({ id: 'conv_1', title: 'New Security Session' })
  assert.deepEqual(await store.createConversation(), { id: 'conv_1', title: 'New Security Session' })
  assert.deepEqual(store.conversations.value.map((c) => c.id), ['conv_1'])
})

test('the model server check asks /api/health without the login, and names the default model from /api/models', async () => {
  await loggedIn()
  const store = useStore()
  answer = (url) => url === '/api/health'
    ? { status: 'healthy', ollama_connected: true, model: 'what-an-older-server-named' }
    : { default: 'llama3.2:1b', allowed: ['llama3.2:1b'] }
  assert.deepEqual(await store.checkModelServer(), { connected: true, defaultModel: 'llama3.2:1b' })
  assert.deepEqual(requests.map(({ url, headers }) => [url, headers]),
    [['/api/health', undefined], ['/api/models', { Authorization: 'Bearer the-token' }]])
  answer = (url) => { if (url === '/api/health') return { status: 'healthy', ollama_connected: false }; throw refused(500) }
  assert.deepEqual(await store.checkModelServer(), { connected: false, defaultModel: 'llama3.2:1b' })
})
