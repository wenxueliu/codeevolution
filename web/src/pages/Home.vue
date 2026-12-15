<template>
  <div class="home">
    <div class="page-header">
      <div class="page-heading">
        <h1>{{ t('服务') }}</h1>
        <p>{{ t('一个服务可以包含多个代码仓；每个代码仓独立分析并发布快照。') }}</p>
      </div>
      <div class="header-actions">
        <a class="text-link" :href="readmeUrl" target="_blank" rel="noopener">{{ t('安装与使用文档') }}</a>
        <button class="primary" data-testid="add-repository" type="button" aria-controls="register-form" :aria-expanded="showRegister ? 'true' : 'false'" @click="toggleRegister">
          {{ t('接入代码仓') }}
        </button>
      </div>
    </div>

    <form v-if="showRegister" id="register-form" data-testid="register-form" class="register-form" @submit.prevent="registerRepo">
      <div class="form-fields">
        <label class="field">
          <span class="field-label">{{ t('目标服务') }}</span>
          <select data-testid="repository-scope" v-model="registerTarget">
            <option value="__new__">{{ t('新建服务') }}</option>
            <option v-for="scope in scopes" :key="scope.id" :value="scope.id">{{ scope.name }}</option>
          </select>
        </label>
        <label v-if="registerTarget === '__new__'" class="field">
          <span class="field-label">{{ t('新服务名称') }}</span>
          <input data-testid="repository-name" v-model.trim="newRepo.name" required :placeholder="t('例如：mall')" />
        </label>
        <label class="field">
          <span class="field-label">{{ t('代码仓路径') }}</span>
          <input
            data-testid="repository-path"
            v-model.trim="newRepo.path"
            required
            :placeholder="t('本地 Git 仓库的绝对路径')"
            :aria-invalid="pathError ? 'true' : 'false'"
            aria-describedby="path-hint"
            @blur="preflight"
            @input="pathCheck = null"
          />
        </label>
        <div class="form-actions">
          <button class="secondary" type="button" :disabled="registering" @click="cancelRegister">{{ t('取消') }}</button>
          <button class="primary" data-testid="register-repository" type="submit" :disabled="registering || !canSubmit">
            {{ registering ? t('正在接入…') : t('接入代码仓') }}
          </button>
        </div>
      </div>
      <p id="path-hint" class="form-note">{{ t('接入只保存路径，不会修改源码。分析时会自动初始化并同步 CodeGraph。') }}</p>
      <p v-if="nameCollision" class="field-hint" role="status">{{ t('“{name}”已存在，代码仓会接入该服务；如需新建服务，请换个名字。', { name: newRepo.name }) }}</p>
      <p v-if="pathError" class="field-error" role="alert">{{ pathError }}</p>
      <p v-else-if="pathCheck && pathCheck.state === 'no_index'" class="field-hint">
        {{ t('Git 仓库已识别；分析时会在该仓库初始化 CodeGraph。') }}
      </p>
    </form>

    <div v-if="loadError" class="inline-error" role="alert">
      <strong>{{ t('服务加载失败') }}</strong>
      <span>{{ loadErrorMessage }}</span>
      <button class="secondary sm" type="button" :disabled="loadingScopes" @click="loadRepos">{{ loadingScopes ? t('正在加载…') : t('重新加载') }}</button>
    </div>
    <p v-else-if="loadingScopes && !scopes.length" class="loading-line" role="status">{{ t('正在加载服务…') }}</p>

    <div v-else-if="!scopes.length" class="empty-state">
      <h2>{{ t('还没有服务') }}</h2>
      <ol class="steps">
        <li>
          <span class="step-title">{{ t('1 安装并初始化代码图谱') }}</span>
          <div class="cmd-row">
            <code class="cmd-block">{{ codegraphCommands }}</code>
            <button class="secondary sm" type="button" @click="copyCommand">{{ copied ? t('已复制') : t('复制') }}</button>
          </div>
          <span class="step-hint">{{ t('在目标仓库根目录执行；之后每次分析会自行同步。') }}</span>
        </li>
        <li><span class="step-title">{{ t('2 接入代码仓') }}</span>
          <span class="step-hint">{{ t('填写绝对路径；一个服务可包含多个代码仓。') }}</span></li>
        <li><span class="step-title">{{ t('3 运行分析') }}</span>
          <span class="step-hint">{{ t('分析完成后会发布快照；之后可在这里查看证据。') }}</span></li>
      </ol>
      <div class="empty-actions">
        <button class="primary" type="button" @click="toggleRegister">{{ t('接入代码仓') }}</button>
        <a class="text-link" :href="readmeUrl" target="_blank" rel="noopener">{{ t('安装与使用文档') }}</a>
      </div>
    </div>

    <div v-else class="scope-table">
      <div class="toolbar" role="search">
        <label class="search-field">
          <span class="sr-only">{{ t('搜索服务或代码仓') }}</span>
          <input v-model.trim="query" type="search" data-testid="scope-search" :placeholder="t('搜索服务或代码仓')" />
        </label>
        <label class="toolbar-field">
          <span class="sr-only">{{ t('按状态筛选') }}</span>
          <select v-model="filter" data-testid="scope-filter">
            <option value="all">{{ t('全部服务') }}</option>
            <option value="attention">{{ t('需要关注') }}</option>
            <option value="ready">{{ t('已有快照') }}</option>
          </select>
        </label>
        <label class="toolbar-field">
          <span class="sr-only">{{ t('排序') }}</span>
          <select v-model="sort" data-testid="scope-sort">
            <option value="recent">{{ t('最新快照优先') }}</option>
            <option value="name">{{ t('名称') }}</option>
          </select>
        </label>
        <button class="secondary sm" type="button" data-testid="run-pending" :disabled="!pendingMembers.length || batchRunning" @click="runAllPending">
          {{ batchRunning ? t('正在提交分析…') : t('运行待分析（{count}）', { count: pendingMembers.length }) }}
        </button>
      </div>
      <p v-if="filterHint" class="toolbar-hint">{{ filterHint }}</p>
      <p class="sr-only">{{ t('每行是一个服务：包含代码仓、代码图谱状态、快照与下一步操作。') }}</p>
      <p class="sr-only" role="status" aria-live="polite">{{ liveMessage }}</p>
      <div class="table-head" aria-hidden="true">
        <span>{{ t('服务') }}</span>
        <span>{{ t('代码仓') }}</span>
        <span>{{ t('快照') }}</span>
        <span>{{ t('下一步') }}</span>
      </div>

      <p v-if="!visibleScopes.length" class="cell-sub filter-empty">{{ t('没有符合条件的服务') }}
        <button class="link-button" type="button" @click="resetFilters">{{ t('重置筛选与排序') }}</button>
      </p>
      <section v-for="scope in visibleScopes" :key="scope.id" class="scope-row">
        <div class="cell cell-service">
          <h2><router-link class="repo-link" :to="scopeRoute(scope)" :aria-label="t('查看 {name} 的快照', { name: scope.name })">{{ scope.name }}</router-link></h2>
          <p class="cell-sub">{{ countLabel(scope) }}</p>
        </div>

        <div class="cell cell-repos">
          <ul v-if="scope.repositories.length" class="repo-list">
            <li v-for="member in scope.repositories" :key="member.id || member.path" class="repo-item">
              <div class="repo-main">
                <span class="chip-dot" :class="`dot-${member.index_state || 'ready'}`" aria-hidden="true"></span>
                <router-link
                  v-if="member.snapshot"
                  class="repo-name repo-name-link"
                  :to="memberEvidence(member)"
                  :aria-label="t('查看 {name} 的证据', { name: member.name })"
                >{{ member.name }}</router-link>
                <span v-else class="repo-name">{{ member.name }}</span>
                <span class="repo-index" :class="`index-${member.index_state || 'ready'}`">{{ stateText(member.index_state) }}</span>
                <span class="repo-state" :class="memberStateTone(member)">{{ memberStateText(member) }}</span>
                <button
                  v-if="memberRetryable(member)"
                  class="retry-link"
                  type="button"
                  :disabled="Boolean(retryingMember[member.id])"
                  :aria-label="t('重试分析 {name}', { name: member.name })"
                  @click="retryMember(member)"
                >{{ retryingMember[member.id] ? t('正在重试…') : t('重试分析') }}</button>
                <span
                  v-if="memberFailureReason(member)"
                  class="repo-failure"
                  :title="memberFailureReason(member)"
                >{{ memberFailureReason(member) }}</span>
              </div>
              <code class="repo-path">{{ member.path }}</code>
              <button class="chip-remove" type="button" :aria-label="t('从 {scope} 移除代码仓 {name}', { scope: scope.name, name: member.name })" @click="askRemoveMember(scope, member)">×</button>
            </li>
          </ul>
          <p v-else class="cell-sub">{{ t('此服务还没有代码仓') }}</p>
        </div>

        <div class="cell cell-snapshot">
          <span class="cell-label">{{ t('快照') }}</span>
          <span class="metric" :class="scopeSummaryTone(scope)">{{ scopeSummaryText(scope) }}</span>
          <small v-if="scopeSummaryDetail(scope)" class="cell-sub">{{ scopeSummaryDetail(scope) }}</small>
        </div>

        <div class="cell cell-actions">
          <span class="cell-label">{{ t('下一步') }}</span>
          <button
            v-if="!scope.repositories.length"
            class="primary sm"
            type="button"
            :aria-label="t('向 {name} 接入代码仓', { name: scope.name })"
            @click="openAddMember(scope)"
          >{{ t('接入代码仓') }}</button>
          <span v-else-if="scopeRunning(scope)" class="metric metric-info">{{ t('分析中…') }}</span>
          <template v-else-if="scopePendingMembers(scope).length">
            <button
              data-testid="run-analysis"
              class="primary sm"
              type="button"
              :disabled="runningScope[scope.id]"
              :aria-label="t('运行分析：{name}（{count} 个待分析代码仓）', { name: scope.name, count: scopePendingMembers(scope).length })"
              @click="runAnalysis(scope)"
            >
              {{ runningScope[scope.id] ? t('正在提交分析…') : t('运行分析') }}
            </button>
            <span class="cell-sub">{{ t('{count} 个待分析', { count: scopePendingMembers(scope).length }) }}</span>
          </template>
          <template v-else>
            <router-link class="primary sm" :to="evidenceRoute(scope)" :aria-label="t('查看最新证据（{name}）', { name: latestEvidenceName(scope) })">
              {{ t('查看最新证据') }}
            </router-link>
            <button class="secondary sm" type="button" :aria-label="t('重新分析服务 {name} 的全部代码仓', { name: scope.name })" :disabled="runningScope[scope.id]" @click="runAnalysis(scope)">
              {{ runningScope[scope.id] ? t('正在提交分析…') : t('重新分析') }}
            </button>
          </template>
          <button
            class="icon-button"
            type="button"
            aria-haspopup="true"
            :aria-expanded="openMenu === scope.id ? 'true' : 'false'"
            :aria-controls="`scope-menu-${scope.id}`"
            :aria-label="t('{name} 的更多操作', { name: scope.name })"
            @click="toggleMenu(scope)"
          >⋯</button>
        </div>
        <div v-if="openMenu === scope.id" :id="`scope-menu-${scope.id}`" class="row-menu">
          <button type="button" data-testid="add-member" @click="openAddMember(scope)">{{ t('接入代码仓') }}</button>
          <button type="button" class="menu-danger" @click="askRemoveScope(scope)">{{ t('移除服务') }}</button>
        </div>

        <form v-if="addMemberForm[scope.id]" class="member-add" @submit.prevent="addMember(scope)">
          <input
            data-testid="member-repository-path"
            v-model.trim="addMemberPath[scope.id]"
            :placeholder="t('代码仓绝对路径')"
            :aria-label="t('向 {name} 接入代码仓的绝对路径', { name: scope.name })"
          />
          <button data-testid="confirm-member-repository" class="primary sm" type="submit" :disabled="addingMember[scope.id]">
            {{ addingMember[scope.id] ? t('正在接入…') : t('接入') }}
          </button>
          <button class="secondary sm" type="button" @click="toggleAddMember(scope)">{{ t('取消') }}</button>
        </form>
      </section>
    </div>

    <div v-if="dialog" class="dialog-backdrop" @click.self="closeDialog">
      <div
        ref="dialogPanel"
        class="dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-title"
        aria-describedby="confirm-body"
        @keydown.tab="trapFocus"
        @keydown.esc="closeDialog"
      >
        <h3 id="confirm-title">{{ dialog.title }}</h3>
        <div id="confirm-body" class="dialog-body">
          <p v-if="dialog.path" class="dialog-path">
            <span class="dialog-path-label">{{ t('路径') }}</span>
            <code>{{ dialog.path }}</code>
          </p>
          <p>{{ dialog.body }}</p>
        </div>
        <div class="dialog-actions">
          <button class="secondary" type="button" ref="dialogCancel" @click="closeDialog">{{ t('取消') }}</button>
          <button class="danger-fill" type="button" ref="dialogConfirm" @click="confirmDialog">{{ dialog.confirmLabel }}</button>
        </div>
      </div>
    </div>

    <div
      v-if="toast"
      class="toast"
      role="status"
      @mouseenter="pauseToast"
      @mouseleave="resumeToast"
      @focusin="pauseToast"
      @focusout="resumeToast"
    >
      <span>{{ toast.message }}</span>
      <button v-if="toast.undo" class="toast-undo" type="button" @click="undoRemove">{{ t('撤销') }}</button>
    </div>
  </div>
</template>

<script>
import { locale, t } from '../i18n.js'
import { errorMessage } from '../api/errors.js'

const README_URL = 'https://github.com/wenxueliu/codeevolution#readme'
const CODEGRAPH_COMMANDS = 'npm i -g @colbymchenry/codegraph\ncodegraph init'
const ACTIVE_RUN_STATES = ['queued', 'running']
const RETRYABLE_RUN_STATES = ['failed', 'cancelled', 'interrupted']
const POLL_INTERVAL_MS = 4000

export default {
  data() {
    return {
      scopes: [],
      loadingScopes: false,
      loadError: null,
      showRegister: false,
      registering: false,
      newRepo: { name: '', path: '' },
      registerTarget: '__new__',
      pathCheck: null,
      query: '',
      filter: 'all',
      sort: 'recent',
      batchRunning: false,
      addMemberForm: {},
      addMemberPath: {},
      addingMember: {},
      runningScope: {},
      retryingMember: {},
      liveMessage: '',
      openMenu: null,
      dialog: null,
      toast: null,
      copied: false,
      readmeUrl: README_URL,
      codegraphCommands: CODEGRAPH_COMMANDS,
      lastRemoved: null,
      refreshTimer: null,
    }
  },
  computed: {
    locale() {
      return locale.value
    },
    loadErrorMessage() {
      return errorMessage(this.loadError)
    },
    activeMemberCount() {
      let count = 0
      for (const scope of this.scopes) {
        for (const member of scope.repositories) {
          if (ACTIVE_RUN_STATES.includes(member.run_state)) count += 1
        }
      }
      return count
    },
    hasActiveRuns() {
      return this.activeMemberCount > 0
    },
    pathError() {
      if (!this.pathCheck) return ''
      if (this.pathCheck.state === 'missing') return this.t('找不到该目录；请检查路径后重试。')
      if (this.pathCheck.state === 'not_git') return this.t('该路径不是 Git 仓库；请填写仓库根目录。')
      return ''
    },
    canSubmit() {
      const path = (this.newRepo.path || '').trim()
      const named = this.registerTarget !== '__new__' || Boolean(this.newRepo.name)
      return named && Boolean(path)
        && this.pathCheck?.path === path
        && this.pathCheck?.state !== 'missing'
        && this.pathCheck?.state !== 'not_git'
    },
    nameCollision() {
      if (this.registerTarget !== '__new__' || !this.newRepo.name) return false
      return this.scopes.some(scope => scope.name === this.newRepo.name)
    },
    visibleScopes() {
      const query = this.query.toLowerCase()
      const matched = this.scopes.filter(scope => {
        if (query) {
          const haystack = [scope.name, ...scope.repositories.map(member => `${member.name} ${member.path}`)]
            .join(' ')
            .toLowerCase()
          if (!haystack.includes(query)) return false
        }
        if (this.filter === 'attention') return this.needsAttention(scope)
        if (this.filter === 'ready') return Boolean(this.evidenceRoute(scope))
        return true
      })
      const sorted = [...matched]
      if (this.sort === 'name') {
        sorted.sort((a, b) => a.name.localeCompare(b.name))
      } else {
        sorted.sort((a, b) => {
          const av = this.newestSnapshot(a)?.snapshot.captured_at || ''
          const bv = this.newestSnapshot(b)?.snapshot.captured_at || ''
          if (av === bv) return a.name.localeCompare(b.name)
          return bv.localeCompare(av)
        })
      }
      return sorted
    },
    pendingScopes() {
      return this.scopes.filter(scope => this.scopePendingMembers(scope).length && !this.scopeRunning(scope))
    },
    pendingMembers() {
      return this.pendingScopes.flatMap(scope => this.scopePendingMembers(scope))
    },
    filterHint() {
      if (this.filter === 'attention') {
        return this.t('需要关注：还没有代码仓，或包含尚未分析、分析未成功、代码图谱未就绪、快照不完整或有未提交改动的代码仓。')
      }
      if (this.filter === 'ready') {
        return this.t('已有快照：至少有一个代码仓已发布快照的服务。')
      }
      return ''
    },
  },
  async created() {
    this._loadPromise = null
    this._lastActiveCount = 0
    this._unmounted = false
    window.addEventListener('focus', this.onFocusRefresh)
    document.addEventListener('visibilitychange', this.onVisibilityChange)
    await this.loadRepos()
  },
  beforeUnmount() {
    this._unmounted = true
    window.removeEventListener('focus', this.onFocusRefresh)
    document.removeEventListener('visibilitychange', this.onVisibilityChange)
    clearTimeout(this._toastTimer)
    clearTimeout(this.refreshTimer)
    clearTimeout(this.pollTimer)
  },
  methods: {
    t,
    schedulePoll() {
      clearTimeout(this.pollTimer)
      this.pollTimer = null
      if (this._unmounted || !this.hasActiveRuns) return
      if (typeof document !== 'undefined' && document.hidden) return
      this.pollTimer = setTimeout(() => {
        if (!this._unmounted) this.loadRepos()
      }, POLL_INTERVAL_MS)
    },
    announceRunChange() {
      const count = this.activeMemberCount
      const previous = this._lastActiveCount || 0
      this._lastActiveCount = count
      if (count > 0) {
        this.liveMessage = count === 1
          ? this.t('1 个代码仓正在分析')
          : this.t('{count} 个代码仓正在分析', { count })
      } else if (previous > 0) {
        this.liveMessage = this.t('分析已结束，代码仓状态已更新')
      } else {
        this.liveMessage = ''
      }
    },
    onVisibilityChange() {
      if (document.visibilityState === 'visible') this.loadRepos()
    },
    onFocusRefresh() {
      clearTimeout(this.refreshTimer)
      this.refreshTimer = setTimeout(() => this.loadRepos(), 600)
    },
    stateText(state) {
      if (state === 'no_index') return this.t('未初始化代码图谱')
      if (state === 'missing') return this.t('路径不存在')
      if (state === 'not_git') return this.t('不是 Git 仓库')
      if (state === 'unknown') return this.t('代码图谱状态未知')
      return this.t('代码图谱就绪')
    },
    runStateOf(attempt) {
      if (!attempt?.status) return 'idle'
      if (attempt.status === 'pending') return 'queued'
      if (attempt.status === 'running') return 'running'
      if (attempt.status === 'failed') return 'failed'
      if (attempt.status === 'cancelled') return 'cancelled'
      if (attempt.status === 'interrupted') return 'interrupted'
      return 'done'
    },
    scopeRunning(scope) {
      return scope.repositories.some(member => ACTIVE_RUN_STATES.includes(member.run_state))
    },
    scopePendingMembers(scope) {
      return scope.repositories.filter(member => {
        if (ACTIVE_RUN_STATES.includes(member.run_state)) return false
        if (RETRYABLE_RUN_STATES.includes(member.run_state)) return true
        return !member.snapshot
      })
    },
    memberRetryable(member) {
      return RETRYABLE_RUN_STATES.includes(member.run_state)
    },
    failureStageLabel(stage) {
      const labels = {
        queued: '排队',
        validating: '校验',
        digest_before: '检查源码',
        codegraph_init: '初始化 CodeGraph',
        codegraph_sync: '同步 CodeGraph',
        digest_after: '复核源码',
        freezing_graph: '冻结图谱',
        freezing_sources: '冻结源码',
        digest_final: '最终校验',
        analyzing: '分析',
        publishing: '发布',
        finished: '完成',
      }
      return labels[stage] ? this.t(labels[stage]) : ''
    },
    memberFailureReason(member) {
      if (!RETRYABLE_RUN_STATES.includes(member.run_state)) return ''
      const attempt = member.attempt || {}
      const message = String(attempt.error_message || '').trim()
      const stage = this.failureStageLabel(attempt.stage)
      if (message) return stage ? this.t('{stage}：{message}', { stage, message }) : message
      if (stage) return this.t('停在「{stage}」阶段', { stage })
      return ''
    },
    memberStateText(member) {
      if (member.run_state === 'queued') return this.t('排队中')
      if (member.run_state === 'running') return this.t('分析中…')
      if (member.run_state === 'failed') return this.t('分析失败')
      if (member.run_state === 'cancelled') return this.t('分析已取消')
      if (member.run_state === 'interrupted') return this.t('分析已中断')
      if (!member.snapshot) return this.t('尚未分析')
      const age = this.formatAge(member.snapshot.captured_at)
      return this.t('快照 {age}', { age })
    },
    memberStateTone(member) {
      if (member.run_state === 'queued' || member.run_state === 'running') return 'metric-info'
      if (member.run_state === 'failed') return 'metric-danger'
      if (member.run_state === 'cancelled' || member.run_state === 'interrupted') return 'metric-warn'
      if (!member.snapshot) return 'metric-muted'
      if (member.snapshot.completeness === 'incomplete' || member.snapshot.dirty) return 'metric-warn'
      return 'metric-ok'
    },
    memberFlags(member) {
      if (!member.snapshot) return ''
      const flags = []
      if (member.snapshot.completeness === 'incomplete') flags.push(this.t('不完整'))
      if (member.snapshot.dirty) flags.push(this.t('有未提交改动'))
      return flags.join(' · ')
    },
    memberEvidence(member) {
      if (!member.snapshot) return null
      return { name: 'knowledge', params: { repoName: member.name }, query: { snapshot_id: member.snapshot.id } }
    },
    newestSnapshot(scope) {
      const items = scope.repositories.filter(member => member.snapshot)
      if (!items.length) return null
      return items.slice().sort((a, b) => String(b.snapshot.captured_at).localeCompare(String(a.snapshot.captured_at)))[0]
    },
    scopeSummaryText(scope) {
      const total = scope.repositories.length
      if (!total) return '—'
      const done = scope.repositories.filter(member => member.snapshot).length
      if (!done) return this.t('尚无快照')
      return this.t('快照覆盖 {done}/{total}', { done, total })
    },
    scopeSummaryDetail(scope) {
      const parts = []
      const total = scope.repositories.length
      const failed = scope.repositories.filter(member => member.run_state === 'failed').length
      const newest = this.newestSnapshot(scope)
      if (newest) {
        const flags = this.memberFlags(newest)
        if (total === 1) {
          if (flags) parts.push(flags)
        } else {
          parts.push(this.t('最新快照 {age}', { age: this.formatAge(newest.snapshot.captured_at) }) + (flags ? ` · ${flags}` : ''))
        }
      }
      if (failed) parts.push(this.t('{count} 个代码仓失败', { count: failed }))
      return parts.join(' · ')
    },
    scopeSummaryTone(scope) {
      const total = scope.repositories.length
      if (!total) return 'metric-muted'
      if (scope.repositories.some(member => member.run_state === 'failed')) return 'metric-danger'
      const done = scope.repositories.filter(member => member.snapshot).length
      if (!done) return 'metric-muted'
      if (done < total) return 'metric-warn'
      return scope.repositories.some(member => member.snapshot.completeness === 'incomplete' || member.snapshot.dirty)
        ? 'metric-warn'
        : 'metric-ok'
    },
    formatAge(value) {
      const then = new Date(value).getTime()
      if (!Number.isFinite(then)) return this.t('快照已发布')
      const minutes = Math.round((Date.now() - then) / 60000)
      try {
        const rtf = new Intl.RelativeTimeFormat(this.locale === 'en' ? 'en' : 'zh-CN', { numeric: 'auto' })
        if (Math.abs(minutes) < 60) return rtf.format(-minutes, 'minute')
        const hours = Math.round(minutes / 60)
        if (Math.abs(hours) < 24) return rtf.format(-hours, 'hour')
        return rtf.format(-Math.round(hours / 24), 'day')
      } catch {
        return this.t('快照已发布')
      }
    },
    countLabel(scope) {
      const count = scope.repositories.length
      if (!count) return ''
      return count === 1 ? this.t('1 个代码仓') : this.t('{count} 个代码仓', { count })
    },
    latestEvidenceName(scope) {
      return this.newestSnapshot(scope)?.name || ''
    },
    scopeRoute(scope) {
      return { name: 'snapshots', query: { scope: scope.id } }
    },
    evidenceRoute(scope) {
      const newest = this.newestSnapshot(scope)
      return newest ? this.memberEvidence(newest) : null
    },
    showToast(message, undo = false) {
      this.toast = { message, undo }
      this._toastRemaining = undo ? 20000 : 5000
      this._toastStartedAt = Date.now()
      clearTimeout(this._toastTimer)
      this._toastTimer = setTimeout(() => { this.toast = null }, this._toastRemaining)
    },
    pauseToast() {
      if (!this.toast) return
      this._toastRemaining -= Date.now() - this._toastStartedAt
      clearTimeout(this._toastTimer)
    },
    resumeToast() {
      if (!this.toast) return
      this._toastStartedAt = Date.now()
      this._toastTimer = setTimeout(() => { this.toast = null }, Math.max(this._toastRemaining, 3000))
    },
    toggleMenu(scope) {
      this.openMenu = this.openMenu === scope.id ? null : scope.id
    },
    needsAttention(scope) {
      if (!scope.repositories.length) return true
      if (scope.repositories.some(member => ['failed', 'cancelled', 'interrupted'].includes(member.run_state))) return true
      if (scope.repositories.some(member => member.index_state !== 'ready')) return true
      return scope.repositories.some(member => !member.snapshot
        || member.snapshot.completeness === 'incomplete'
        || member.snapshot.dirty)
    },
    resetFilters() {
      this.query = ''
      this.filter = 'all'
      this.sort = 'recent'
    },
    toggleRegister() {
      this.showRegister = !this.showRegister
      if (!this.showRegister) this.pathCheck = null
      if (this.showRegister) {
        this.registerTarget = '__new__'
        this.$nextTick(() => this.$el.querySelector('[data-testid="repository-name"], [data-testid="repository-scope"]')?.focus())
      }
    },
    cancelRegister() {
      this.showRegister = false
      this.pathCheck = null
    },
    async copyCommand() {
      const command = this.codegraphCommands
      try {
        await navigator.clipboard.writeText(command)
        this.copied = true
        setTimeout(() => { this.copied = false }, 2000)
      } catch { this.showToast(command) }
    },
    async loadRepos() {
      if (this._loadPromise) return this._loadPromise
      this._loadPromise = this._fetchRepos().finally(() => { this._loadPromise = null })
      return this._loadPromise
    },
    async _fetchRepos() {
      this.loadingScopes = true
      try {
        const data = await this.$api.get('/api/scopes')
        const scopes = await Promise.all((data.scopes || []).map(async scope => {
          const members = await this.$api.get(`/api/scopes/${encodeURIComponent(scope.id)}/members`)
          const repositories = (members.members || []).map(member => {
            const attempt = member.last_attempt || null
            return {
              id: member.id,
              name: member.display_name,
              path: member.registered_path,
              index_state: member.status_error ? 'unknown' : (member.index_state || 'ready'),
              snapshot: member.snapshot || null,
              run_state: this.runStateOf(attempt),
              attempt: attempt ? {
                status: attempt.status || '',
                stage: attempt.stage || '',
                completed_at: attempt.completed_at || null,
                error_message: attempt.error_message || '',
                snapshot_id: attempt.snapshot_id || null,
              } : null,
            }
          })
          return { id: scope.id, name: scope.name, repositories }
        }))
        this.scopes = scopes
        this.loadError = null
        this.announceRunChange()
      } catch (error) {
        this.loadError = error
      } finally {
        this.loadingScopes = false
        this.schedulePoll()
      }
    },
    async preflight() {
      const path = (this.newRepo.path || '').trim()
      if (!path) { this.pathCheck = null; return }
      try {
        this.pathCheck = await this.$api.get('/api/repository-members/preflight', { path })
      } catch {
        this.pathCheck = null
      }
    },
    async registerRepo() {
      if (this.registering || !this.canSubmit) return
      this.registering = true
      const created = { scopeId: null }
      try {
        let scope
        if (this.registerTarget !== '__new__') {
          scope = this.scopes.find(item => item.id === this.registerTarget)
          if (!scope) throw Object.assign(new Error('scope not found'), { status: 404 })
        } else {
          const data = await this.$api.get('/api/scopes')
          scope = (data.scopes || []).find(item => item.name === this.newRepo.name)
          if (!scope) {
            const response = await this.$api.request('/api/scopes', {
              method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ name: this.newRepo.name }),
            })
            scope = response.scope || response
            created.scopeId = scope.id
          }
        }
        const createdMember = await this.$api.request(`/api/scopes/${encodeURIComponent(scope.id)}/members`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            display_name: this.newRepo.path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || this.newRepo.name,
            registered_path: this.newRepo.path,
          }),
        })
        const repositoryName = createdMember?.member?.display_name
          || this.newRepo.path.replace(/[\\/]+$/, '').split(/[\\/]/).pop()
          || scope.name
        this.newRepo = { name: '', path: '' }
        this.registerTarget = '__new__'
        this.showRegister = false
        this.pathCheck = null
        await this.loadRepos()
        this.showToast(this.t('已接入代码仓 {name} 到服务 {scope}', { name: repositoryName, scope: scope.name }))
      } catch (error) {
        if (created.scopeId) {
          try { await this.$api.delete(`/api/scopes/${encodeURIComponent(created.scopeId)}`) } catch { /* best effort */ }
        }
        this.showToast(this.friendlyError(error, this.t('接入代码仓失败')))
      } finally {
        this.registering = false
      }
    },
    friendlyError(error, fallback) {
      const status = error?.status
      if (status === 409) return this.t('该名称或路径已被使用，或操作与当前状态冲突；请刷新后重试。')
      if (status === 404) return this.t('目标服务或代码仓不存在，请刷新后重试。')
      if (status === 422) return this.t('代码仓路径无效或已经接入该服务；请检查后重试。')
      return `${fallback}：${error?.message || ''}`
    },
    openAddMember(scope) {
      this.openMenu = null
      this.addMemberForm[scope.id] = true
      this.addMemberPath[scope.id] = ''
      this.$nextTick(() => this.$el.querySelector('[data-testid="member-repository-path"]')?.focus())
    },
    toggleAddMember(scope) {
      if (this.addMemberForm[scope.id] !== undefined) {
        delete this.addMemberForm[scope.id]
        delete this.addMemberPath[scope.id]
      } else {
        this.openAddMember(scope)
      }
    },
    async addMember(scope) {
      const path = (this.addMemberPath[scope.id] || '').trim()
      if (!path) return
      this.addingMember[scope.id] = true
      try {
        const response = await this.$api.request(`/api/scopes/${encodeURIComponent(scope.id)}/members`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            display_name: path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || scope.name,
            registered_path: path,
          }),
        })
        const repositoryName = response?.member?.display_name
          || path.replace(/[\\/]+$/, '').split(/[\\/]/).pop()
          || scope.name
        delete this.addMemberForm[scope.id]
        delete this.addMemberPath[scope.id]
        await this.loadRepos()
        this.showToast(this.t('已接入代码仓 {name} 到服务 {scope}', { name: repositoryName, scope: scope.name }))
      } catch (error) {
        this.showToast(this.friendlyError(error, this.t('接入代码仓失败')))
      } finally {
        delete this.addingMember[scope.id]
      }
    },
    async runAllPending() {
      const memberIds = this.pendingMembers.map(member => member.id).filter(Boolean)
      if (!memberIds.length || this.batchRunning) return
      this.batchRunning = true
      try {
        const response = await this.$api.request('/api/analysis-runs', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ member_ids: memberIds }),
        })
        const run = response.run || response
        if (run?.id) window.sessionStorage?.setItem('codeevolution:last-analysis-run-id', run.id)
        await this.loadRepos()
        this.showToast(memberIds.length === 1
          ? this.t('已提交 1 个代码仓的分析')
          : this.t('已提交 {count} 个代码仓的分析', { count: memberIds.length }))
      } catch (error) {
        this.showToast(this.friendlyError(error, this.t('运行分析失败')))
      } finally {
        this.batchRunning = false
      }
    },
    async runAnalysis(scope) {
      this.runningScope[scope.id] = true
      this.openMenu = null
      try {
        const pending = this.scopePendingMembers(scope)
        const pool = pending.length ? pending : scope.repositories
        const memberIds = pool.map(member => member.id).filter(Boolean)
        const response = await this.$api.request('/api/analysis-runs', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ member_ids: memberIds }),
        })
        const run = response.run || response
        if (run?.id) window.sessionStorage?.setItem('codeevolution:last-analysis-run-id', run.id)
        await this.loadRepos()
        this.showToast(memberIds.length === 1
          ? this.t('已提交 1 个代码仓的分析')
          : this.t('已提交 {count} 个代码仓的分析', { count: memberIds.length }))
      } catch (error) {
        this.showToast(this.friendlyError(error, this.t('运行分析失败')))
      } finally {
        this.runningScope[scope.id] = false
      }
    },
    async retryMember(member) {
      if (!member?.id || this.retryingMember[member.id]) return
      if (ACTIVE_RUN_STATES.includes(member.run_state)) return
      this.retryingMember[member.id] = true
      this.openMenu = null
      try {
        const response = await this.$api.request('/api/analysis-runs', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ member_ids: [member.id] }),
        })
        const run = response.run || response
        if (run?.id) window.sessionStorage?.setItem('codeevolution:last-analysis-run-id', run.id)
        await this.loadRepos()
        this.showToast(this.t('已重新提交 {name} 的分析', { name: member.name }))
      } catch (error) {
        this.showToast(this.friendlyError(error, this.t('重试分析失败')))
      } finally {
        delete this.retryingMember[member.id]
      }
    },
    askRemoveScope(scope) {
      const count = scope.repositories.length
      this.openMenu = null
      this.openDialog({
        kind: 'scope',
        scope,
        title: this.t('移除服务「{name}」？', { name: scope.name }),
        body: count
          ? this.t('将从此服务移除 {count} 个代码仓；不会删除代码、索引或已发布的快照。', { count })
          : this.t('这是一个空的服务；移除后，不会删除任何代码或已发布的快照。'),
        confirmLabel: this.t('移除服务'),
      })
    },
    askRemoveMember(scope, member) {
      this.openDialog({
        kind: 'member',
        scope,
        member,
        title: this.t('从服务「{scope}」移除代码仓「{name}」？', { scope: scope.name, name: member.name }),
        body: this.t('移除后，代码、索引和已发布的快照都会保留。'),
        path: member.path,
        confirmLabel: this.t('移除代码仓'),
      })
    },
    openDialog(dialog) {
      this.dialogTrigger = document.activeElement
      this.dialog = dialog
      this.$nextTick(() => this.$refs.dialogCancel?.focus())
    },
    closeDialog() {
      this.dialog = null
      this.$nextTick(() => this.dialogTrigger?.focus?.())
    },
    trapFocus(event) {
      const buttons = this.$refs.dialogPanel?.querySelectorAll('button') || []
      if (buttons.length < 2) return
      const first = buttons[0]
      const last = buttons[buttons.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault(); last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault(); first.focus()
      }
    },
    async confirmDialog() {
      const dialog = this.dialog
      if (!dialog) return
      this.dialog = null
      if (dialog.kind === 'scope') await this.removeScope(dialog.scope)
      else await this.removeMember(dialog.scope, dialog.member)
    },
    async removeScope(scope) {
      try {
        await this.$api.delete(`/api/scopes/${encodeURIComponent(scope.id)}`)
        this.lastRemoved = { kind: 'scope', name: scope.name, repositories: scope.repositories.map(member => ({ path: member.path })) }
        this.scopes = this.scopes.filter(item => item.id !== scope.id)
        this.showToast(this.t('已移除服务 {name}', { name: scope.name }), true)
      } catch (error) {
        this.showToast(this.friendlyError(error, this.t('移除失败')))
      }
    },
    async removeMember(scope, member) {
      try {
        await this.$api.delete(`/api/repository-members/${encodeURIComponent(member.id)}`)
        this.lastRemoved = { kind: 'member', scopeId: scope.id, name: member.name, path: member.path }
        await this.loadRepos()
        this.showToast(this.t('已移除代码仓 {name}', { name: member.name }), true)
      } catch (error) {
        this.showToast(this.friendlyError(error, this.t('移除失败')))
      }
    },
    async undoRemove() {
      const removed = this.lastRemoved
      if (!removed) return
      this.toast = null
      try {
        if (removed.kind === 'member') {
          await this.$api.request(`/api/scopes/${encodeURIComponent(removed.scopeId)}/members`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              display_name: removed.name,
              registered_path: removed.path,
            }),
          })
        } else {
          const response = await this.$api.request('/api/scopes', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: removed.name }),
          })
          const scope = response.scope || response
          for (const member of removed.repositories) {
            await this.$api.request(`/api/scopes/${encodeURIComponent(scope.id)}/members`, {
              method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                display_name: member.path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || removed.name,
                registered_path: member.path,
              }),
            })
          }
        }
        this.lastRemoved = null
        await this.loadRepos()
        this.showToast(this.t(removed.kind === 'member' ? '已恢复代码仓 {name}' : '已恢复服务 {name}', { name: removed.name }))
      } catch (error) {
        this.showToast(this.friendlyError(error, this.t('撤销失败')))
      }
    },
  },
}
</script>

<style scoped>
.home {
  --ink: #1f2430;
  --muted: #5f6673;
  --line: #e3e6ec;
  --surface: #ffffff;
  --red-fill: #d42a4a;
  --red-text: #c81e3c;
  --focus: #1d4ed8;
}
.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 20px; }
.page-heading h1 { font-size: 24px; margin: 0 0 4px; color: var(--ink); }
.page-heading p { margin: 0; color: var(--muted); font-size: 13px; }
.header-actions { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
.text-link { color: var(--red-text); font-size: 13px; text-underline-offset: 3px; display: inline-block; padding: 6px 0; }
.primary, .secondary, .danger-text, .danger-fill, .sm { font: inherit; border-radius: 6px; cursor: pointer; white-space: nowrap; }
.primary { border: 0; padding: 9px 14px; background: var(--red-fill); color: #fff; text-decoration: none; display: inline-flex; align-items: center; }
.primary:hover { background: #b81f3b; }
.primary:disabled, .secondary:disabled { background: #eceef2; color: #525a67; border-color: #dadde4; cursor: not-allowed; opacity: 1; }
.secondary { border: 1px solid #cfd3da; padding: 9px 14px; background: #fff; color: #333a46; }
.secondary:hover:not(:disabled) { background: #f5f6f8; }
.danger-text { border: 1px solid transparent; padding: 9px 10px; background: transparent; color: var(--red-text); }
.danger-fill { border: 0; padding: 9px 14px; background: #b3122f; color: #fff; }
.danger-fill:hover { background: #960f27; }
.sm { padding: 6px 11px; font-size: 12px; }

.register-form { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 16px; margin-bottom: 18px; }
.form-fields { display: flex; flex-wrap: wrap; gap: 12px 16px; align-items: flex-end; }
.form-fields .field { flex: 1 1 200px; }
.form-fields .field:has(input[data-testid="repository-path"]) { flex: 2 1 300px; }
.field { display: grid; gap: 6px; }
.field-label { color: var(--muted); font-size: 12px; }
.field input, .field select { border: 1px solid #cfd3da; border-radius: 6px; padding: 8px 10px; font: inherit; background: #fff; }
.form-actions { display: flex; gap: 8px; flex-basis: 100%; justify-content: flex-end; }
.form-note { margin: 12px 0 0; color: var(--muted); font-size: 12px; }
.field-error { margin: 8px 0 0; color: #8d2437; font-size: 12px; }
.field-hint { margin: 8px 0 0; color: #7a4a00; font-size: 12px; }

.inline-error, .loading-line { margin: 0 0 12px; font-size: 13px; }
.inline-error { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 10px 14px; border-radius: 8px; background: #fff4f5; border: 1px solid #efc4cb; color: #8d2437; }
.loading-line { color: var(--muted); }

.empty-state { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 24px; }
.empty-state h2 { margin: 0 0 16px; font-size: 17px; color: var(--ink); }
.steps { list-style: none; margin: 0; padding: 0; display: grid; gap: 14px; }
.steps li { display: grid; gap: 6px; }
.step-title { font-weight: 600; font-size: 13px; color: var(--ink); }
.step-hint { color: var(--muted); font-size: 12px; }
.cmd-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.cmd-row code { background: #f4f5f7; border: 1px solid var(--line); border-radius: 6px; padding: 5px 9px; font-size: 12px; color: #232a36; }
.cmd-row .cmd-block { white-space: pre; }
.empty-actions { display: flex; align-items: center; gap: 14px; margin-top: 20px; flex-wrap: wrap; }

.scope-table { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; }
.table-head, .scope-row {
  display: grid;
  grid-template-columns: minmax(160px, 1fr) minmax(260px, 1.9fr) minmax(150px, 1fr) minmax(210px, auto);
  gap: 16px;
  align-items: start;
  padding: 14px 18px;
}
.table-head { color: var(--muted); font-size: 11px; letter-spacing: .04em; border-bottom: 1px solid var(--line); }
.scope-row { border-bottom: 1px solid var(--line); }
.scope-row:last-child { border-bottom: 0; }
.cell { min-width: 0; }
.cell-label { display: none; }
.cell-service h2 { margin: 0; font-size: 15px; line-height: 1.35; }
.repo-link { color: var(--ink); text-decoration: none; display: inline-block; padding: 3px 0; }
.repo-link:hover { text-decoration: underline; text-underline-offset: 3px; }
.cell-sub { display: block; margin: 2px 0 0; color: var(--muted); font-size: 12px; }

.repo-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; }
.repo-item { display: grid; grid-template-columns: minmax(0, 1fr) auto; column-gap: 8px; align-items: center; }
.repo-main { grid-column: 1; grid-row: 1; display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; min-width: 0; }
.repo-path { grid-column: 1 / -1; grid-row: 2; font-size: 11px; color: var(--muted); overflow-wrap: anywhere; }
.chip-remove { grid-column: 2; grid-row: 1; }
.repo-name { font-size: 13px; color: var(--ink); font-weight: 500; overflow-wrap: anywhere; }
.repo-name-link { color: var(--red-text); text-decoration: none; }
.repo-name-link:hover { text-decoration: underline; text-underline-offset: 3px; }
.repo-index { font-size: 11px; white-space: nowrap; color: var(--muted); }
.retry-link { border: 0; background: none; color: var(--red-text); font: inherit; font-size: 11px; line-height: 1.2; padding: 2px 0; cursor: pointer; text-decoration: underline; text-underline-offset: 3px; }
.retry-link:disabled { color: var(--muted); cursor: not-allowed; text-decoration: none; }
.repo-failure { flex-basis: 100%; min-width: 0; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; color: #8d2437; font-size: 11px; line-height: 1.4; }
.index-ready { color: #1b6240; }
.index-no_index { color: #7a4a00; }
.index-missing, .index-not_git, .index-unknown { color: #8d2437; }
.repo-state { font-size: 11px; font-weight: 500; white-space: nowrap; }
.chip-dot { width: 7px; height: 7px; border-radius: 50%; background: #2f9e6a; flex: 0 0 auto; }
.dot-no_index { background: #c98a00; }
.dot-missing, .dot-not_git, .dot-unknown { background: #c8324d; }
.chip-remove { border: 0; background: none; color: var(--red-text); font-size: 14px; line-height: 1; width: 24px; height: 24px; border-radius: 4px; cursor: pointer; }
.chip-remove:hover { background: #fdecef; }

.toolbar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 12px 18px; border-bottom: 1px solid var(--line); }
.search-field { flex: 1 1 220px; }
.search-field input { width: 100%; border: 1px solid #cfd3da; border-radius: 6px; padding: 7px 10px; font: inherit; font-size: 13px; }
.toolbar-field select { border: 1px solid #cfd3da; border-radius: 6px; padding: 7px 10px; font: inherit; font-size: 13px; background: #fff; }
.toolbar-hint { margin: 0; padding: 0 18px 12px; color: var(--muted); font-size: 12px; line-height: 1.5; }
.filter-empty { padding: 16px 18px; }
.link-button { border: 0; background: none; color: var(--red-text); font: inherit; font-size: 12px; cursor: pointer; text-decoration: underline; }
.metric { font-size: 12px; font-weight: 500; }
.metric-ok { color: #1b6240; }
.metric-warn { color: #7a4a00; }
.metric-danger { color: #a11132; }
.metric-info { color: #2b3f8f; }
.metric-muted { color: var(--muted); }
.cell-actions { display: flex; align-items: center; gap: 8px; justify-content: flex-end; flex-wrap: wrap; }
.icon-button { border: 1px solid var(--line); background: #fff; color: #333a46; border-radius: 6px; width: 32px; height: 32px; font-size: 16px; line-height: 1; cursor: pointer; }
.icon-button:hover { background: #f5f6f8; }
.row-menu { grid-column: 1 / -1; display: flex; gap: 8px; flex-wrap: wrap; padding-top: 10px; border-top: 1px dashed var(--line); margin-top: 2px; }
.row-menu button { border: 1px solid var(--line); background: #fff; text-align: left; padding: 6px 10px; border-radius: 6px; font: inherit; font-size: 12px; color: #333a46; cursor: pointer; }
.row-menu button:hover { background: #f4f5f7; }
.row-menu .menu-danger { color: var(--red-text); }
.member-add { grid-column: 1 / -1; display: flex; gap: 8px; margin-top: 4px; flex-wrap: wrap; }
.member-add input { flex: 1 1 280px; min-width: 0; border: 1px solid #cfd3da; border-radius: 6px; padding: 7px 10px; font: inherit; font-size: 13px; }

.dialog-backdrop { position: fixed; inset: 0; z-index: 60; background: rgba(16, 20, 30, 0.45); display: flex; align-items: center; justify-content: center; padding: 20px; }
.dialog { background: #fff; border-radius: 10px; padding: 20px; max-width: 460px; width: 100%; box-shadow: 0 12px 32px rgba(16, 20, 30, 0.24); }
.dialog h3 { margin: 0 0 8px; font-size: 16px; color: var(--ink); }
.dialog-body { margin: 0 0 18px; font-size: 13px; color: var(--muted); overflow-wrap: anywhere; }
.dialog-body p { margin: 0; }
.dialog-body p + p { margin-top: 8px; }
.dialog-path-label { display: block; margin-bottom: 2px; font-size: 11px; color: var(--muted); }
.dialog-path code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; word-break: break-all; }
.dialog-actions { display: flex; justify-content: flex-end; gap: 8px; }

.toast { position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%); z-index: 70; display: flex; align-items: center; gap: 14px; background: #1f2430; color: #f5f6f8; font-size: 13px; padding: 10px 16px; border-radius: 8px; box-shadow: 0 8px 20px rgba(16, 20, 30, 0.28); }
.toast-undo { border: 1px solid #6b7280; background: transparent; color: #fff; border-radius: 6px; padding: 3px 10px; font: inherit; font-size: 12px; cursor: pointer; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }

@media (max-width: 900px) {
  .table-head { display: none; }
  .scope-row { grid-template-columns: 1fr; gap: 10px; padding: 16px; }
  .cell-label { display: block; font-size: 11px; color: var(--muted); margin-bottom: 3px; }
  .cell-actions { justify-content: flex-start; flex-wrap: wrap; }
  .cell-actions .cell-label { flex-basis: 100%; }
  .cell-actions button, .cell-actions .primary { min-height: 44px; }
  .icon-button { width: 44px; height: 44px; }
  .chip-remove { width: 44px; height: 44px; font-size: 18px; }
  .repo-path { font-size: 11px; }
  .repo-index, .repo-state { font-size: 12px; }
}
@media (max-width: 720px) {
  .page-header { flex-direction: column; align-items: stretch; gap: 12px; }
  .page-heading h1 { font-size: 20px; }
  .header-actions { justify-content: space-between; }
  .header-actions .primary { min-height: 44px; }

}
@media (prefers-reduced-motion: no-preference) {
  .primary, .secondary, .repo-link, .icon-button { transition: background-color 0.15s ease, color 0.15s ease; }
}
</style>
