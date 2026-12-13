<template>
  <div class="settings-page grid-mesh framer-appear">
    <!-- Header banner -->
    <div class="card header-banner margin-bottom-md glassmorphism">
      <div class="banner-content">
        <h2 class="gradient-text">Workspace Settings Center</h2>
        <p>Choose the model you talk to, check the connection to the model server, and, as an admin, set the security policy.</p>
      </div>
    </div>

    <!-- Tabs header -->
    <div class="tabs-header" v-reveal="60">
      <button :class="['tab-btn', { active: activeTab === 'system' }]" @click="activeTab = 'system'">
        <svg class="svg-icon" viewBox="0 0 24 24" style="margin-right: 6px;"><rect x="2" y="3" width="20" height="14" rx="2" ry="2"></rect><line x1="8" y1="21" x2="16" y2="21"></line><line x1="12" y1="17" x2="12" y2="21"></line></svg> System & Models
      </button>
      <button v-if="isAdmin" :class="['tab-btn', { active: activeTab === 'policies' }]" @click="activeTab = 'policies'">
        <svg class="svg-icon" viewBox="0 0 24 24" style="margin-right: 6px;"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line><polyline points="10 9 9 9 8 9"></polyline></svg> Pipeline Policies
      </button>
    </div>

    <!-- 1. SYSTEM & MODEL CONFIGURATION -->
    <div v-if="activeTab === 'system'" class="tab-content framer-appear" v-reveal="120">
      <div class="grid-two-cols">
        <!-- Ollama Connection settings -->
        <div class="card">
          <div class="card-header">
            <h3 class="card-title">Local LLM Gateway (Ollama)</h3>
          </div>
          <form @submit.prevent="saveSystemSettings" class="margin-top-sm">
            <p class="section-desc margin-bottom-sm">The Ollama server is set where Ravel is deployed (the OLLAMA_BASE_URL environment variable). Here you choose one of the models an admin allows on it.</p>

            <div class="form-group">
              <label class="form-label" for="ollamaModel">Model</label>
              <select v-model="systemForm.selectedModel" id="ollamaModel" class="form-control" required>
                <option v-for="name in models.allowed" :key="name" :value="name">{{ name }}{{ name === models.default ? ' (default)' : '' }}</option>
              </select>
            </div>

            <div class="form-actions">
              <button type="button" class="btn btn-secondary" @click="testOllamaConnection" :disabled="isTestingOllama">
                {{ isTestingOllama ? 'Testing...' : 'Test Connection' }}
              </button>
              <button type="submit" class="btn btn-primary">Save Settings</button>
            </div>
            <div v-if="ollamaStatusMsg" :class="['status-alert margin-top-sm', ollamaStatusSuccess ? 'text-success' : 'text-danger']">
              {{ ollamaStatusMsg }}
            </div>
          </form>
        </div>

        <!-- External Provider Keys -->
        <div class="card">
          <div class="card-header">
            <h3 class="card-title">API Provider Keys</h3>
          </div>
          <p class="section-desc margin-bottom-sm">Keys for hosted providers are not kept in this browser. Ravel runs its models on the Ollama server it is deployed with; a key saved here by an earlier version has been removed.</p>
        </div>
      </div>
    </div>

    <!-- 2. SYSTEM POLICIES (YAML EDITOR) -->
    <div v-if="isAdmin && activeTab === 'policies'" class="tab-content card framer-appear">
      <div class="card-header">
        <div>
          <h3 class="card-title">Active Security Policies (YAML)</h3>
          <p class="card-subtitle">The Guard, routing, retrieval and hallucination thresholds, applied as soon as the policy is saved. A setting the server does not apply is refused.</p>
        </div>
        <button class="btn btn-primary" @click="savePolicy" :disabled="isSavingPolicy">
          {{ isSavingPolicy ? 'Reloading...' : 'Apply & Hot-Reload Policy' }}
        </button>
      </div>

      <div v-if="policySaveMsg" :class="['alert margin-top-sm', policySaveSuccess ? 'alert-success' : 'alert-danger']">
        {{ policySaveMsg }}
      </div>

      <div class="editor-wrapper margin-top-sm">
        <textarea v-model="policyYaml" class="form-control yaml-textarea mono" rows="18" placeholder="# Load active configuration policy..."></textarea>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'

const config = useRuntimeConfig()
const { authHeaders, isAdmin } = useAuth()
const { updateSettings, models, fetchModels, checkModelServer, chosenModel, showAlert } = useStore()

const activeTab = ref('system')

// 1. System Config States
const systemForm = reactive({
  selectedModel: ''
})
const isTestingOllama = ref(false)
const ollamaStatusMsg = ref('')
const ollamaStatusSuccess = ref(false)

// 2. Policy States
const policyYaml = ref('')
const isSavingPolicy = ref(false)
const policySaveMsg = ref('')
const policySaveSuccess = ref(false)

onMounted(async () => {
  // Sync system settings: the chosen model, if the server still allows it, else its default
  await fetchModels()
  systemForm.selectedModel = chosenModel() || models.value.default
  
  // Provider keys and API keys are not kept in the browser: remove any that an earlier version stored
  if (import.meta.client) {
    for (const name of ['ravel_key_openai', 'ravel_key_anthropic', 'ravel_key_gemini', 'ravel_api_keys']) localStorage.removeItem(name)
  }

  // Load the policy, which only an admin can read or change
  if (isAdmin.value) await loadPolicy()
})

const saveSystemSettings = async () => {
  updateSettings({
    selectedModel: systemForm.selectedModel
  })
  await showAlert('System configurations updated successfully!', 'Success')
}

const testOllamaConnection = async () => {
  isTestingOllama.value = true
  ollamaStatusMsg.value = ''
  try {
    const { connected, defaultModel } = await checkModelServer()
    ollamaStatusSuccess.value = connected
    ollamaStatusMsg.value = connected
      ? `✔ The server is connected to Ollama. Its default model: ${defaultModel}`
      : '⚠️ The server could not reach Ollama.'
  } catch (err) {
    ollamaStatusSuccess.value = false
    ollamaStatusMsg.value = `⚠️ Connection check failed: ${err.message}`
  } finally {
    isTestingOllama.value = false
  }
}

const loadPolicy = async () => {
  try {
    const res = await $fetch(`${config.public.apiBase}/api/policy`, {
      headers: authHeaders()
    })
    policyYaml.value = res.yaml
  } catch (err) {
    console.error('Failed to load active policies:', err)
  }
}

const savePolicy = async () => {
  isSavingPolicy.value = true
  policySaveMsg.value = ''
  try {
    const res = await $fetch(`${config.public.apiBase}/api/policy`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...authHeaders()
      },
      body: {
        yaml: policyYaml.value
      }
    })
    policySaveSuccess.value = true
    policySaveMsg.value = `✔ ${res.message || 'Policy reloaded successfully'}`
  } catch (err) {
    policySaveSuccess.value = false
    policySaveMsg.value = `❌ Hot-Reload failed: ${err.data?.error || err.message}`
  } finally {
    isSavingPolicy.value = false
  }
}

</script>

<style scoped>
.grid-two-cols {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 24px;
}

.section-desc {
  font-size: 13.5px;
  color: var(--text-secondary);
}

.status-alert {
  font-size: 13.5px;
  font-weight: 500;
}

.form-actions {
  display: flex;
  gap: 12px;
  margin-top: 24px;
}

.alert {
  padding: 16px;
  border-radius: var(--radius);
  font-size: 14px;
}

.alert-success {
  background-color: var(--success-bg);
  color: var(--success);
  border: 1px solid var(--success-border);
}

.alert-danger {
  background-color: var(--danger-bg);
  color: var(--danger);
  border: 1px solid var(--danger-border);
}

.yaml-textarea {
  width: 100%;
  font-family: 'JetBrains Mono', monospace;
  font-size: 13px;
  padding: 16px;
  line-height: 1.5;
  background-color: #0F172A; /* Code style dark background for policy */
  color: #F8FAFC;
  border-color: #1E293B;
  border-radius: var(--radius);
}

.yaml-textarea:focus {
  border-color: var(--brand-primary);
}

@media (max-width: 992px) {
  .grid-two-cols {
    grid-template-columns: 1fr;
  }
}
</style>
