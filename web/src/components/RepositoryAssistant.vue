<template>
  <div v-if="repoName" class="assistant-shell">
    <button ref="toggleButton" v-if="!open" class="assistant-toggle" :aria-label="t('代码问答')" @click="openAssistant" :aria-expanded="open">
      <span class="assistant-toggle-text">{{ t('代码问答') }}</span>
      <span class="assistant-toggle-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="currentColor"><path d="M4 3h16a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3h-6.6l-4.7 3.7A1 1 0 0 1 7 19.9V17H4a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3Zm2 5a1 1 0 1 0 0 2h12a1 1 0 1 0 0-2H6Zm0 4a1 1 0 1 0 0 2h8a1 1 0 1 0 0-2H6Z"/></svg>
      </span>
    </button>
    <aside v-if="open" class="assistant-panel" role="dialog" aria-modal="true" :aria-label="t('代码仓问答助手')">
      <header>
        <div><strong>{{ t('代码仓问答') }}</strong><small>{{ t('{name} · 只读操作', { name: repoName }) }}</small></div>
        <button ref="closeButton" @click="closeAssistant" :aria-label="t('关闭')">×</button>
      </header>
      <div class="tabs" role="tablist">
        <button role="tab" :aria-selected="tab === 'chat' ? 'true' : 'false'" :class="{ active: tab === 'chat' }" @click="tab = 'chat'">{{ t('问答') }}</button>
        <button role="tab" :aria-selected="tab === 'audit' ? 'true' : 'false'" :class="{ active: tab === 'audit' }" @click="showAudit">{{ t('审计日志') }}</button>
        <button role="tab" :aria-selected="tab === 'ui-tests' ? 'true' : 'false'" :class="{ active: tab === 'ui-tests' }" @click="showUiTests">{{ t('UI 测试') }}</button>
      </div>

      <section v-if="tab === 'chat'" class="chat-body">
        <div class="welcome" v-if="!messages.length">{{ t('询问类、方法、调用方、功能历史或演进统计。模型会生成受控查询计划，不执行任意 SQL。') }}</div>
        <article v-for="(message, index) in messages" :key="index" :class="['message', message.role]">
          <p>{{ message.text }}</p>
          <details v-if="message.operations?.length">
            <summary>{{ t('查看执行操作（{count}）', { count: message.operations.length }) }}</summary>
            <div v-for="operation in message.operations" :key="operation.operation" class="operation">
              <code>{{ operation.operation }}</code><span>{{ operation.source }}</span>
              <pre>{{ format(operation.rows) }}</pre>
            </div>
          </details>
        </article>
      </section>

      <section v-else-if="tab === 'audit'" class="audit-body">
        <div v-if="auditLoading" role="status">{{ t('正在加载...') }}</div>
        <p v-else-if="auditError" class="error" role="alert">{{ auditError }} <button class="link" type="button" @click="showAudit">{{ t('重试') }}</button></p>
        <article v-for="log in logs" :key="log.id" class="audit-entry">
          <div><b>#{{ log.id }} {{ statusText(log.status) }}</b><time>{{ formatTime(log.created_at) }}</time></div>
          <p>{{ log.question }}</p>
          <code v-for="item in log.plan" :key="item.operation">{{ item.operation }}</code>
          <small>{{ t('{count} 条 · {duration} ms', { count: log.result_count, duration: Number(log.duration_ms).toFixed(1) }) }}</small>
          <p v-if="log.error" class="error">{{ log.error }}</p>
        </article>
        <div v-if="!auditLoading && !auditError && !logs.length" class="welcome">{{ t('暂无审计记录') }}</div>
      </section>

      <section v-else class="ui-test-body">
        <div class="recorder-status" :class="{ recording: activeRecording }">
          {{ activeRecording ? t('正在录制 #{id}，请在新标签页操作', { id: activeRecording.id }) : t('当前未录制') }}
        </div>
        <p v-if="targetsError" class="error" role="alert">{{ targetsError }}</p>
        <form v-if="!activeRecording" class="target-form" @submit.prevent="startRecording">
          <label>{{ t('测试名称') }}<input v-model.trim="testName" required :placeholder="t('例如：创建商品')" /></label>
          <label>{{ t('目标名称') }}<input v-model.trim="targetName" required :placeholder="t('例如：mall-admin')" /></label>
          <label>{{ t('目标地址') }}<input v-model.trim="targetUrl" required type="url" placeholder="http://localhost:8080" /></label>
          <label>{{ t('额外允许域名') }}<input v-model.trim="allowedOrigins" placeholder="https://login.example.com, ..." /></label>
          <button :disabled="uiBusy">{{ uiBusy ? t('正在打开...') : t('打开并开始录制') }}</button>
        </form>
        <div v-else class="record-actions">
          <button @click="collectRecording" :disabled="uiBusy || collecting">{{ collecting ? t('正在同步...') : t('同步步骤') }}</button>
          <button class="danger" @click="stopRecording" :disabled="uiBusy">{{ t('停止录制') }}</button>
        </div>
        <form v-if="activeRecording" class="checkpoint-form" @submit.prevent="addCheckpoint">
          <select v-model="checkpointType">
            <option value="assert-visible">{{ t('文本可见') }}</option><option value="assert-url">{{ t('URL 包含') }}</option>
            <option value="assert-response">{{ t('接口应答') }}</option><option value="fixture">{{ t('Fixture 请求') }}</option>
            <option value="upload">{{ t('文件上传') }}</option><option value="drag">{{ t('拖拽') }}</option>
          </select>
          <input v-model.trim="checkpointValue" required :placeholder="checkpointPlaceholder" />
          <button :disabled="uiBusy">{{ t('添加检查点') }}</button>
        </form>
        <p v-if="uiError" class="error" role="alert">{{ uiError }}</p>
        <div class="recordings-heading"><b>{{ t('录制记录') }}</b><button @click="loadRecordings">{{ t('刷新') }}</button></div>
        <p v-if="recordingsError" class="error" role="alert">{{ recordingsError }} <button class="link" type="button" @click="loadRecordings">{{ t('重试') }}</button></p>
        <article v-for="recording in recordings" :key="recording.id" class="recording-entry">
          <div><b>{{ recording.name }}</b><span>#{{ recording.id }} · {{ statusText(recording.status) }}</span></div>
          <small>{{ recording.start_url }}</small>
          <p>{{ t('{steps} 步 · {requests} 个接口请求', { steps: recording.steps?.length || 0, requests: recording.network_log?.length || 0 }) }}</p>
          <details v-if="recording.steps?.length"><summary>{{ t('查看 DSL') }}</summary><pre>{{ format(recording.steps) }}</pre></details>
          <button v-if="recording.status === 'recorded'" @click="runRecording(recording)" :disabled="uiBusy">{{ t('回放') }}</button>
          <span v-if="recording.lastRun" :class="['run-result', recording.lastRun.status]">
            {{ recording.lastRun.error ? t('{status}：{error}', { status: statusText(recording.lastRun.status), error: recording.lastRun.error }) : statusText(recording.lastRun.status) }}
          </span>
        </article>
      </section>

      <form v-if="tab === 'chat'" @submit.prevent="send" class="composer">
        <textarea v-model.trim="question" :disabled="sending" maxlength="2000" :placeholder="t('例如：谁调用了 createOrder？')" @keydown.ctrl.enter="send"></textarea>
        <button :disabled="sending || !question">{{ sending ? t('查询中...') : t('发送') }}</button>
      </form>
    </aside>
  </div>
</template>

<script>
import { locale, t } from '../i18n.js'
import { errorMessage } from '../api/errors.js'

export default {
  name: 'RepositoryAssistant',
  props: { repoName: { type: String, default: '' } },
  data: () => ({
    open: false, tab: 'chat', question: '', sending: false, auditLoading: false,
    messages: [], logs: [], targets: [], recordings: [], activeRecording: null,
    targetName: '', targetUrl: '', testName: '', allowedOrigins: '', uiBusy: false, uiError: '', collectTimer: null,
    checkpointType: 'assert-visible', checkpointValue: '',
    auditError: '', targetsError: '', recordingsError: '', collecting: false,
  }),
  computed: {
    checkpointPlaceholder() {
      if (this.checkpointType === 'assert-visible') return t('期望出现的文本')
      if (this.checkpointType === 'assert-url') return t('URL 中应包含的内容')
      if (this.checkpointType === 'assert-response') return '/api/orders 200'
      return t('JSON，例如 {"url":"..."}')
    },
  },
  mounted() { window.addEventListener('keydown', this.onKeydown) },
  beforeUnmount() { this.stopCollectTimer(); window.removeEventListener('keydown', this.onKeydown) },
  methods: {
    t,
    statusText(status) {
      const labels = {
        success: 'success', failed: 'failed', running: 'running', completed: 'completed',
        recording: 'recording', recorded: 'recorded', pending: 'pending', cancelled: 'cancelled', passed: 'passed',
      }
      return labels[status] ? this.t(labels[status]) : status || '—'
    },
    openAssistant() {
      this._previousFocus = typeof document !== 'undefined' ? document.activeElement : null
      this.open = true
      this.$nextTick(() => this.$refs.closeButton?.focus())
    },
    closeAssistant() {
      this.open = false
      const trigger = this._previousFocus
      this._previousFocus = null
      this.$nextTick(() => (this.$refs.toggleButton || trigger)?.focus?.())
    },
    onKeydown(event) { if (event.key === 'Escape' && this.open) this.closeAssistant() },
    async send() {
      if (!this.question || this.sending) return
      const question = this.question
      this.messages.push({ role: 'user', text: question })
      this.question = ''
      this.sending = true
      try {
        const response = await this.$api.request('/api/chat', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repo: this.repoName, question }),
        })
        this.messages.push({ role: 'assistant', text: response.answer, operations: response.operations })
      } catch (error) {
        if (!this.question) this.question = question
        this.messages.push({ role: 'assistant error', text: errorMessage(error, this.t('问答请求失败')) })
      } finally { this.sending = false }
    },
    async showAudit() {
      this.tab = 'audit'; this.auditLoading = true; this.auditError = ''
      try {
        const response = await this.$api.get('/api/audit-logs', { repo: this.repoName, limit: 50 })
        this.logs = response.logs || []
      } catch (error) {
        this.auditError = errorMessage(error, this.t('审计日志加载失败'))
      } finally { this.auditLoading = false }
    },
    async showUiTests() {
      this.tab = 'ui-tests'
      await Promise.allSettled([this.loadTargets(), this.loadRecordings()])
    },
    async loadTargets() {
      this.targetsError = ''
      try {
        const response = await this.$api.get('/api/ui-test-targets', { repo: this.repoName })
        this.targets = response.targets || []
      } catch (error) {
        this.targetsError = errorMessage(error, this.t('测试目标加载失败'))
      }
    },
    async loadRecordings() {
      this.recordingsError = ''
      try {
        const response = await this.$api.get('/api/ui-recordings', { repo: this.repoName })
        this.recordings = response.recordings || []
        this.activeRecording = this.recordings.find(item => item.status === 'recording') || null
        if (this.activeRecording) this.startCollectTimer()
        else this.stopCollectTimer()
      } catch (error) {
        this.recordingsError = errorMessage(error, this.t('录制记录加载失败'))
      }
    },
    async startRecording() {
      this.uiBusy = true; this.uiError = ''
      try {
        const target = await this.$api.request('/api/ui-test-targets', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repo: this.repoName, name: this.targetName, base_url: this.targetUrl, allowed_origins: this.allowedOrigins.split(',').map(item => item.trim()).filter(Boolean) }),
        })
        const existing = this.targets.findIndex(item => item.id === target.id)
        if (existing >= 0) this.targets.splice(existing, 1, target); else this.targets.push(target)
        this.activeRecording = await this.$api.request('/api/ui-recordings/start', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repo: this.repoName, target_id: target.id, name: this.testName, start_url: this.targetUrl }),
        })
        this.startCollectTimer()
        await this.loadRecordings()
      } catch (error) { this.uiError = errorMessage(error, this.t('无法开始录制')) }
      finally { this.uiBusy = false }
    },
    startCollectTimer() {
      this.stopCollectTimer()
      this.collectTimer = setInterval(() => { if (!this.collecting) this.collectRecording() }, 1000)
    },
    stopCollectTimer() { if (this.collectTimer) clearInterval(this.collectTimer); this.collectTimer = null },
    async collectRecording() {
      if (!this.activeRecording || this.uiBusy || this.collecting) return
      const recordingId = this.activeRecording.id
      this.collecting = true
      try {
        const recording = await this.$api.request(`/api/ui-recordings/${recordingId}/collect`, { method: 'POST' })
        if (!this.activeRecording || this.activeRecording.id !== recordingId) return
        this.activeRecording = recording
        if (recording?.status !== 'recording') {
          this.stopCollectTimer()
          await this.loadRecordings()
        }
      } catch (error) { this.uiError = errorMessage(error, this.t('录制步骤同步失败')) }
      finally { this.collecting = false }
    },
    async stopRecording() {
      if (!this.activeRecording) return
      this.uiBusy = true; this.stopCollectTimer()
      try {
        await this.$api.request(`/api/ui-recordings/${this.activeRecording.id}/stop`, { method: 'POST' })
        this.activeRecording = null
        await this.loadRecordings()
      } catch (error) { this.uiError = errorMessage(error, this.t('停止录制失败')) }
      finally { this.uiBusy = false }
    },
    async addCheckpoint() {
      if (!this.activeRecording) return
      this.uiBusy = true; this.uiError = ''
      try {
        const checkpoint = this.buildCheckpoint()
        this.activeRecording = await this.$api.request(`/api/ui-recordings/${this.activeRecording.id}/checkpoints`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(checkpoint),
        })
        this.checkpointValue = ''
      } catch (error) {
        this.uiError = error instanceof SyntaxError
          ? this.t('JSON 格式无效')
          : errorMessage(error, this.t('添加检查点失败'))
      }
      finally { this.uiBusy = false }
    },
    buildCheckpoint() {
      if (this.checkpointType === 'assert-visible') return { action: this.checkpointType, target: { strategy: 'text', value: this.checkpointValue }, payload: {} }
      if (this.checkpointType === 'assert-url') return { action: this.checkpointType, target: {}, payload: { value: this.checkpointValue } }
      if (this.checkpointType === 'assert-response') {
        const [path, status = '200'] = this.checkpointValue.split(/\s+/)
        return { action: this.checkpointType, target: {}, payload: { path, status: Number(status) } }
      }
      const value = JSON.parse(this.checkpointValue)
      return { action: this.checkpointType, target: value.target || {}, payload: value }
    },
    async runRecording(recording) {
      this.uiBusy = true; this.uiError = ''
      try {
        recording.lastRun = await this.$api.request(`/api/ui-recordings/${recording.id}/run`, { method: 'POST' })
      } catch (error) { this.uiError = errorMessage(error, this.t('回放失败')) }
      finally { this.uiBusy = false }
    },
    format(value) { return JSON.stringify(value, null, 2) },
    formatTime(value) {
      const date = new Date(Number(value) * 1000)
      if (Number.isNaN(date.getTime())) return '-'
      try {
        return new Intl.DateTimeFormat(locale.value === 'en' ? 'en' : 'zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(date)
      } catch {
        return date.toLocaleString()
      }
    },
  },
}
</script>

<style scoped>
.assistant-toggle { position: fixed; right: 0; top: 42%; z-index: 30; border: 0; border-radius: 8px 0 0 8px; background: var(--ce-primary); color: white; padding: 12px 9px; writing-mode: vertical-rl; cursor: pointer; box-shadow: 0 2px 12px #0003; }
.assistant-toggle-icon { display: none; }
.assistant-panel { position: fixed; z-index: 29; right: 0; top: 52px; bottom: 0; width: min(440px, 94vw); background: #fff; box-shadow: -4px 0 20px #0002; display: flex; flex-direction: column; }
header { padding: 16px 18px; background: #1a1a2e; color: #fff; display: flex; justify-content: space-between; align-items: center; }
header div { display: flex; flex-direction: column; gap: 3px; } header small { color: #aaa; } header button { border: 0; background: none; color: #fff; font-size: 24px; cursor: pointer; }
.tabs { display: flex; border-bottom: 1px solid #eee; } .tabs button { flex: 1; padding: 11px; border: 0; background: #fff; cursor: pointer; } .tabs .active { color: var(--ce-primary-text); border-bottom: 2px solid var(--ce-accent); }
.chat-body, .audit-body, .ui-test-body { flex: 1; overflow: auto; padding: 16px; }
.welcome { color: var(--ce-muted); background: #f6f7fa; border-radius: 8px; padding: 14px; line-height: 1.6; }
.message { margin: 10px 0; padding: 11px 13px; border-radius: 10px; line-height: 1.5; } .message.user { margin-left: 45px; background: #fff0f2; } .message.assistant { margin-right: 25px; background: #f3f5f8; } .message.error { color: #a82038; }
.message p, .audit-entry p { margin: 0 0 7px; white-space: pre-wrap; } details summary { cursor: pointer; color: #555; font-size: 12px; }
.operation { margin-top: 8px; } .operation > span { float: right; color: var(--ce-muted); font-size: 11px; } code { color: #c52d47; font-size: 11px; } pre { max-height: 180px; overflow: auto; background: #202333; color: #d9dfef; padding: 8px; font-size: 11px; white-space: pre-wrap; }
.composer { border-top: 1px solid #ddd; padding: 12px; display: flex; gap: 8px; } textarea { flex: 1; min-height: 62px; resize: vertical; border: 1px solid #ccc; border-radius: 6px; padding: 8px; } .composer button { border: 0; border-radius: 6px; padding: 0 16px; color: white; background: var(--ce-primary); } .composer button:disabled { background: var(--ce-disabled-bg); color: var(--ce-disabled-text); opacity: 1; cursor: not-allowed; }
.audit-entry { padding: 11px 0; border-bottom: 1px solid #eee; } .audit-entry > div { display: flex; justify-content: space-between; } .audit-entry time, .audit-entry small { color: var(--ce-muted); font-size: 11px; } .audit-entry code { display: inline-block; margin: 3px 5px 5px 0; background: #fff0f2; padding: 2px 5px; } .error { color: #a82038; }
.link { border: 0; background: none; color: var(--ce-primary-text); cursor: pointer; font: inherit; text-decoration: underline; padding: 0 0 0 6px; }
.recorder-status { padding: 10px; border-radius: 6px; background: #f3f5f8; margin-bottom: 12px; } .recorder-status.recording { background: #fff0f2; color: #c52d47; }
.target-form { display: grid; gap: 9px; padding-bottom: 14px; border-bottom: 1px solid #eee; } .target-form label { display: grid; gap: 4px; font-size: 12px; color: #666; } .target-form input { padding: 8px; border: 1px solid #ccc; border-radius: 5px; } .target-form button, .record-actions button, .recording-entry button { border: 0; border-radius: 5px; padding: 7px 11px; background: var(--ce-primary); color: #fff; cursor: pointer; }
.record-actions { display: flex; gap: 8px; margin-bottom: 12px; } .record-actions .danger { background: #a82038; }
.checkpoint-form { display: grid; grid-template-columns: 110px 1fr auto; gap: 6px; margin-bottom: 12px; } .checkpoint-form select, .checkpoint-form input { min-width: 0; padding: 7px; border: 1px solid #ccc; border-radius: 5px; } .checkpoint-form button { border: 0; border-radius: 5px; color: #fff; background: #596579; }
.recordings-heading { display: flex; justify-content: space-between; margin: 14px 0 6px; } .recordings-heading button { border: 0; background: none; color: var(--ce-primary-text); cursor: pointer; }
.recording-entry { padding: 11px 0; border-bottom: 1px solid #eee; } .recording-entry > div { display: flex; justify-content: space-between; gap: 8px; } .recording-entry span, .recording-entry small { color: var(--ce-muted); font-size: 11px; } .recording-entry p { margin: 5px 0; font-size: 12px; } .recording-entry pre { max-height: 160px; } .run-result { margin-left: 8px; } .run-result.passed { color: #16834b; } .run-result.failed { color: #a82038; }
@media (max-width: 600px) {
  .assistant-toggle { top: auto; bottom: calc(14px + env(safe-area-inset-bottom, 0px)); right: 14px; width: 50px; height: 50px; display: grid; place-items: center; border-radius: 50%; padding: 0; writing-mode: horizontal-tb; }
  .assistant-toggle-text { display: none; }
  .assistant-toggle-icon { display: block; width: 23px; height: 23px; }
  .assistant-panel { inset: 0; width: 100vw; z-index: 60; }
  .checkpoint-form { grid-template-columns: 1fr; }
  .composer { padding-bottom: max(12px, env(safe-area-inset-bottom)); }
}
</style>
