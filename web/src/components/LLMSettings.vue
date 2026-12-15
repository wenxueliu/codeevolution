<template>
  <div v-if="open" class="settings-backdrop" @click.self="$emit('close')">
    <section class="settings-dialog" role="dialog" aria-modal="true" aria-labelledby="llm-settings-title">
      <header>
        <div><h2 id="llm-settings-title">{{ t('LLM 设置') }}</h2><p>{{ t('用于代码问答、AI 解释和 Phase 3 知识抽取。') }}</p></div>
        <button ref="closeButton" type="button" :aria-label="t('关闭 LLM 设置')" @click="$emit('close')">×</button>
      </header>

      <UiState v-if="error" kind="error" :title="t('配置操作失败')" :message="error" />
      <div v-if="loading" class="loading" role="status">{{ t('正在读取配置...') }}</div>
      <form v-else @submit.prevent="save">
        <div v-if="settings.environment_override" class="environment-notice">
          {{ t('当前由环境变量配置并优先生效。页面配置可以保存，但需移除环境变量并重启服务后才会启用。') }}
        </div>

        <label>
          {{ t('接入方式') }}
          <select v-model="form.provider" data-testid="llm-provider" :disabled="settings.environment_override">
            <option value="openai">{{ t('OpenAI 兼容 API') }}</option>
            <option value="acp">{{ t('ACP Agent') }}</option>
          </select>
          <span>{{ t('ACP 通过本机 Agent 适配器执行模型调用，可在下方选择 Agent 或填写自定义命令。') }}</span>
        </label>

        <template v-if="form.provider === 'acp'">
          <div class="budget-row">
            <label>
              {{ t('ACP Agent') }}
              <select v-model="form.acp_provider" data-testid="llm-acp-provider">
                <option v-for="provider in acpProviders" :key="provider.id" :value="provider.id">{{ provider.label }}</option>
                <option value="custom">{{ t('自定义命令') }}</option>
              </select>
            </label>
            <label>
              {{ t('权限策略') }}
              <select v-model="form.acp_permission_policy" data-testid="llm-acp-permission">
                <option value="deny">{{ t('拒绝所有工具调用') }}</option>
                <option value="deny_edit">{{ t('允许读取与命令，禁止改文件') }}</option>
                <option value="allow_once">{{ t('每次工具调用均允许') }}</option>
              </select>
            </label>
          </div>
          <label>
            {{ t('适配器命令') }}
            <span>{{ form.acp_provider === 'custom' ? t('必填') : t('留空使用该 Agent 的默认命令') }}</span>
            <input
              v-model.trim="form.acp_command"
              :required="form.acp_provider === 'custom'"
              autocomplete="off"
              :placeholder="t('例如：npx -y @agentclientprotocol/claude-agent-acp')"
              data-testid="llm-acp-command"
            />
          </label>
          <div class="budget-row">
            <label>
              {{ t('会话目录') }}
              <span>{{ t('可选，默认使用数据目录下的 acp-workspace') }}</span>
              <input v-model.trim="form.acp_cwd" autocomplete="off" placeholder="/path/to/workspace" data-testid="llm-acp-cwd" />
            </label>
            <label>
              {{ t('超时（秒）') }}
              <input v-model.number="form.acp_timeout_seconds" type="number" min="10" max="3600" data-testid="llm-acp-timeout" />
            </label>
            <label>
              {{ t('空闲关闭（秒）') }}
              <span>{{ t('复用同一适配器进程，空闲超时后自动关闭') }}</span>
              <input v-model.number="form.acp_idle_timeout_seconds" type="number" min="5" max="3600" data-testid="llm-acp-idle-timeout" />
            </label>
          </div>
          <label>
            {{ t('模型名称') }}
            <span>{{ t('可选，仅用于界面显示与记录') }}</span>
            <input v-model.trim="form.model" autocomplete="off" placeholder="acp:claude" data-testid="llm-acp-model" />
          </label>
        </template>

        <template v-else>
          <label>{{ t('模型名称') }}<input v-model.trim="form.model" required autocomplete="off" :placeholder="t('例如：gpt-4o-mini、anthropic/claude-3-5-sonnet')" /></label>
          <label>{{ t('API Base') }} <span>{{ t('可选，支持 http:// 和 https://') }}</span><input v-model.trim="form.api_base" type="url" autocomplete="url" :placeholder="t('例如：http://localhost:8000/v1')" /></label>
          <label>{{ t('API Key') }} <span>{{ settings.api_key_configured ? t('留空则保留现有密钥') : t('必填') }}</span><input v-model="form.api_key" :required="!settings.api_key_configured" type="password" autocomplete="new-password" :placeholder="t('不会在页面中回显')" /></label>
          <div class="budget-row">
            <label>{{ t('上下文窗口 Tokens') }} <span>{{ t('可选，留空自动') }}</span><input v-model.number="form.context_window" type="number" min="1" :placeholder="t('如 32768')" /></label>
            <label>{{ t('单次输出上限 Tokens') }} <span>{{ t('可选，留空用各功能默认') }}</span><input v-model.number="form.max_output_tokens" type="number" min="1" :placeholder="t('如 4096')" /></label>
          </div>
          <label class="toggle-row">
            <span>{{ t('关闭思考 / 推理') }}<small>{{ t('推理模型会先把 token 预算几乎全部花在"思考"上，导致最终结果为空；开启后让模型直接输出。适用于结构化抽取（业务规则等）。') }}</small></span>
            <input v-model="form.disable_thinking" type="checkbox" :disabled="settings.environment_override" />
          </label>
          <label class="toggle-row">
            <span>{{ t('关闭 SSL 证书校验') }}<small>{{ t('HTTP 地址无需证书；仅在 HTTPS 使用自签名证书等场景下关闭。关闭后会降低传输安全性。') }}</small></span>
            <input v-model="form.disable_ssl_verification" type="checkbox" :disabled="settings.environment_override" />
          </label>
          <p v-if="settings.environment_override" class="toggle-note">{{ t('当前由环境变量提供配置，此开关不生效；如需调整请在环境侧设置。') }}</p>
          <p class="security-note">{{ t('密钥保存在 CodeEvolution 数据目录，文件权限为仅当前用户可读写。') }}</p>
        </template>

        <p v-if="form.provider === 'acp'" class="security-note">{{ t('ACP 配置保存在 CodeEvolution 数据目录；适配器命令在本机执行，请只配置可信命令。') }}</p>
        <div class="status-row">
          <span :class="['status-dot', settings.available ? 'ready' : '']"></span>
          {{ settings.available ? t('已配置 · {source}', { source: sourceLabel }) : t('尚未配置') }}
        </div>
        <div class="actions">
          <button v-if="settings.stored_configured" type="button" class="danger" :disabled="busy" @click="clearConfig">{{ t('清除页面配置') }}</button>
          <span></span>
          <button type="button" class="secondary" :disabled="busy || !settings.available" @click="testConnection">{{ testing ? t('正在测试...') : t('测试连接') }}</button>
          <button type="submit" class="primary" :disabled="busy">{{ saving ? t('正在保存...') : t('保存配置') }}</button>
        </div>
        <p v-if="success" class="success" role="status">{{ success }}</p>
      </form>
    </section>
  </div>
</template>

<script>
import UiState from './UiState.vue'
import { t } from '../i18n.js'
import { fetchAcpProviders, withCurrentProvider } from '../lib/acpProviders.js'
import { errorMessage } from '../api/errors.js'

export default {
  name: 'LLMSettings',
  components: { UiState },
  emits: ['close', 'saved'],
  props: { open: { type: Boolean, default: false } },
  data: () => ({
    loading: false,
    saving: false,
    testing: false,
    error: '',
    success: '',
    settings: {},
    acpProviders: [],
    form: {
      provider: 'openai',
      model: 'gpt-4o-mini',
      api_base: '',
      api_key: '',
      disable_thinking: true,
      disable_ssl_verification: false,
      context_window: null,
      max_output_tokens: null,
      acp_provider: 'claude',
      acp_command: '',
      acp_cwd: '',
      acp_permission_policy: 'deny',
      acp_timeout_seconds: 300,
      acp_idle_timeout_seconds: 300,
    },
  }),
  computed: {
    busy() { return this.saving || this.testing },
    sourceLabel() { return this.settings.source === 'environment' ? t('环境变量') : t('页面配置') },
  },
  watch: {
    open(value) {
      if (value) {
        this._previousFocus = typeof document !== 'undefined' ? document.activeElement : null
        this.load()
        this.$nextTick(() => this.$refs.closeButton?.focus())
      } else {
        this.restoreFocus()
      }
    },
  },
  mounted() { window.addEventListener('keydown', this.onKeydown); if (this.open) this.load() },
  beforeUnmount() {
    window.removeEventListener('keydown', this.onKeydown)
    this.restoreFocus()
  },
  methods: {
    t,
    restoreFocus() {
      const target = this._previousFocus
      this._previousFocus = null
      if (target?.focus && target !== document.body && target.isConnected) this.$nextTick(() => target.focus())
    },
    onKeydown(event) { if (event.key === 'Escape' && this.open) this.$emit('close') },
    async load() {
      const token = (this._loadToken || 0) + 1
      this._loadToken = token
      this.loading = true; this.error = ''; this.success = ''
      try {
        const [settings, providers] = await Promise.all([
          this.$api.get('/api/llm-config'),
          fetchAcpProviders(this.$api),
        ])
        if (token !== this._loadToken) return
        this.settings = settings
        this.acpProviders = withCurrentProvider(providers, settings.acp_provider)
        const toNum = value => Number.isFinite(Number(value)) && Number(value) > 0 ? Number(value) : null
        this.form = {
          provider: this.settings.provider === 'acp' ? 'acp' : 'openai',
          model: this.settings.model || 'gpt-4o-mini',
          api_base: this.settings.api_base || '',
          api_key: '',
          disable_thinking: this.settings.disable_thinking !== false,
          disable_ssl_verification: this.settings.disable_ssl_verification === true,
          context_window: toNum(this.settings.context_window),
          max_output_tokens: toNum(this.settings.max_output_tokens),
          acp_provider: this.settings.acp_provider || 'claude',
          acp_command: this.settings.acp_command || '',
          acp_cwd: this.settings.acp_cwd || '',
          acp_permission_policy: this.settings.acp_permission_policy || 'deny',
          acp_timeout_seconds: toNum(this.settings.acp_timeout_seconds) || 300,
          acp_idle_timeout_seconds: toNum(this.settings.acp_idle_timeout_seconds) || 300,
        }
      } catch (error) {
        if (token !== this._loadToken) return
        this.error = errorMessage(error, t('读取配置失败'))
      } finally {
        if (token === this._loadToken) this.loading = false
      }
    },
    async save() {
      this.saving = true; this.error = ''; this.success = ''
      try {
        const payload = {
          ...this.form,
          context_window: this.form.context_window || null,
          max_output_tokens: this.form.max_output_tokens || null,
          acp_timeout_seconds: this.form.acp_timeout_seconds || 300,
          acp_idle_timeout_seconds: this.form.acp_idle_timeout_seconds || 300,
        }
        await this.$api.request('/api/llm-config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
        this.form.api_key = ''
        this.success = t('配置已安全保存')
        this.$emit('saved')
        try {
          this.settings = await this.$api.get('/api/llm-config')
        } catch {
          this.success = t('已保存，但刷新配置失败，请重新打开设置查看。')
        }
      } catch (error) { this.error = errorMessage(error, t('保存配置失败')) }
      finally { this.saving = false }
    },
    async testConnection() {
      this.testing = true; this.error = ''; this.success = ''
      try {
        const result = await this.$api.request('/api/llm-config/test', { method: 'POST' })
        const detail = [result?.message, result?.model || result?.provider].filter(Boolean).join(' · ')
        this.success = detail || t('连接测试通过')
      } catch (error) { this.error = errorMessage(error, t('连接测试失败')) }
      finally { this.testing = false }
    },
    async clearConfig() {
      if (!window.confirm(t('确定清除页面保存的 LLM 配置吗？环境变量不会受影响。'))) return
      this.error = ''; this.success = ''
      try {
        await this.$api.delete('/api/llm-config')
        await this.load()
        this.success = t('页面配置已清除')
        this.$emit('saved')
      } catch (error) { this.error = errorMessage(error, t('清除配置失败')) }
    },
  },
}
</script>

<style scoped>
.settings-backdrop { position: fixed; z-index: 80; inset: 0; display: grid; place-items: center; padding: 18px; background: #11182799; }
.settings-dialog { width: min(560px, 100%); max-height: calc(100vh - 36px); overflow: auto; background: white; border-radius: 10px; box-shadow: 0 18px 60px #0005; }
header { display: flex; justify-content: space-between; gap: 18px; padding: 20px 22px; border-bottom: 1px solid #ececf0; }
header h2 { font-size: 20px; margin-bottom: 4px; } header p { color: var(--ce-muted); font-size: 12px; } header button { border: 0; background: none; color: var(--ce-muted); font-size: 25px; cursor: pointer; }
form { display: grid; gap: 15px; padding: 20px 22px; }
label { display: grid; gap: 5px; color: #353b47; font-size: 13px; font-weight: 600; } label span { color: var(--ce-muted); font-size: 11px; font-weight: 400; }
input, select { border: 1px solid #cdd2db; border-radius: 6px; padding: 9px 10px; font: inherit; background: white; }
.budget-row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
@media (max-width: 560px) { .budget-row { grid-template-columns: 1fr; } }
.toggle-row { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 10px 12px; border: 1px solid #e3e6ec; border-radius: 6px; background: #fafbfc; }
.toggle-row span { display: grid; gap: 3px; color: #353b47; font-weight: 600; } .toggle-row small { color: var(--ce-muted); font-size: 11px; font-weight: 400; line-height: 1.5; }
.toggle-row input[type="checkbox"] { width: 18px; height: 18px; accent-color: #e94560; cursor: pointer; }
.toggle-note { margin: -5px 0 0; color: #7a5c00; font-size: 11px; }
.toggle-row input:disabled { cursor: not-allowed; opacity: .55; }
.environment-notice { padding: 10px 12px; border: 1px solid #f1d58d; border-radius: 6px; background: #fff9e8; color: #715917; font-size: 12px; line-height: 1.5; }
.security-note { color: var(--ce-muted); font-size: 11px; margin: -5px 0 0; }
.status-row { display: flex; align-items: center; gap: 7px; color: #666; font-size: 12px; }
.status-dot { width: 8px; height: 8px; border-radius: 50%; background: #aaa; }.status-dot.ready { background: #20a464; }
.actions { display: grid; grid-template-columns: auto 1fr auto auto; align-items: center; gap: 8px; padding-top: 5px; }
.actions button { border: 0; border-radius: 6px; padding: 8px 12px; cursor: pointer; }.actions button:disabled { opacity: 1; cursor: not-allowed; }
.primary:disabled, .secondary:disabled { background: var(--ce-disabled-bg); color: var(--ce-disabled-text); }
.primary { background: var(--ce-primary); color: white; }
.primary:hover:not(:disabled) { background: var(--ce-primary-hover); }.secondary { background: #eceef3; color: #333; }.danger { background: transparent; color: #a82038; }
.success { margin: 0; color: #16834b; font-size: 12px; }.loading { padding: 40px 22px; color: var(--ce-muted); }
@media (max-width: 560px) { .settings-backdrop { padding: 0; }.settings-dialog { width: 100vw; height: 100vh; height: 100dvh; max-height: none; border-radius: 0; }.actions { grid-template-columns: 1fr 1fr; }.actions span { display: none; }.actions button { width: 100%; }.actions .danger { grid-column: 1 / -1; }.settings-dialog form { padding-bottom: calc(20px + env(safe-area-inset-bottom, 0px)); } }
</style>
