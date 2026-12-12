<template>
  <div class="home">
    <div class="page-header">
      <div class="page-heading">
        <h1>{{ t('代码仓') }}</h1>
        <p>{{ t('每个服务是一个 Scope，可包含多个代码仓。') }}</p>
      </div>
      <button class="primary" data-testid="add-repository" type="button" @click="toggleRegister">
        {{ t('添加代码仓') }}
      </button>
    </div>

    <form v-if="showRegister" data-testid="register-form" class="register-form" @submit.prevent="registerRepo">
      <div class="form-fields">
        <label class="field">
          <span class="field-label">{{ t('Scope 名称') }}</span>
          <input data-testid="repository-name" v-model.trim="newRepo.name" required :placeholder="t('例如：mall')" />
        </label>
        <label class="field">
          <span class="field-label">{{ t('代码仓路径') }}</span>
          <input
            data-testid="repository-path"
            v-model.trim="newRepo.path"
            required
            :placeholder="t('例如：/workspace/mall')"
            :aria-invalid="pathCheck && pathCheck.state === 'missing' ? 'true' : 'false'"
            @blur="preflight"
          />
        </label>
        <div class="form-actions">
          <button class="secondary" type="button" :disabled="registering" @click="cancelRegister">{{ t('取消') }}</button>
          <button class="primary" data-testid="register-repository" type="submit" :disabled="registering || !canSubmit">
            {{ registering ? t('正在注册...') : t('注册代码仓') }}
          </button>
        </div>
      </div>
      <p class="form-note">{{ t('注册只保存路径，不会修改代码仓。路径需是 Git 仓库，建议先在该仓库运行 codegraph init。') }}</p>
      <p v-if="pathCheck && pathCheck.state !== 'ready' && pathCheck.state !== 'no_index'" class="field-error" role="alert">
        {{ pathCheck.state === 'missing' ? t('路径不存在或不是目录。') : t('该路径不是 Git 仓库。') }}
      </p>
      <p v-else-if="pathCheck && pathCheck.state === 'no_index'" class="field-hint">
        {{ t('Git 仓库已识别；尚未生成代码图谱，注册后需先运行 codegraph init。') }}
      </p>
    </form>

    <div v-if="loadError" class="inline-error" role="alert">
      <strong>{{ t('代码仓加载失败') }}</strong>
      <span>{{ loadError.message }}</span>
      <button class="secondary sm" type="button" @click="loadRepos">{{ t('重新加载') }}</button>
    </div>
    <p v-else-if="loadingScopes && !repos.length" class="loading-line" role="status">{{ t('正在加载代码仓') }}</p>

    <div v-else-if="!repos.length" class="empty-state">
      <h2>{{ t('还没有代码仓') }}</h2>
      <ol class="steps">
        <li>
          <span class="step-title">{{ t('1 初始化代码图谱') }}</span>
          <div class="cmd-row">
            <code>codegraph init</code>
            <button class="secondary sm" type="button" @click="copyCommand">{{ copied ? t('已复制') : t('复制') }}</button>
          </div>
          <span class="step-hint">{{ t('在目标仓库根目录执行。') }}</span>
        </li>
        <li><span class="step-title">{{ t('2 添加代码仓') }}</span>
          <span class="step-hint">{{ t('填写绝对路径；一个 Scope 可包含多个代码仓。') }}</span></li>
        <li><span class="step-title">{{ t('3 运行分析') }}</span>
          <span class="step-hint">{{ t('发布快照后，在快照与知识中心查看可定位的证据。') }}</span></li>
      </ol>
      <div class="empty-actions">
        <button class="primary" type="button" @click="toggleRegister">{{ t('添加代码仓') }}</button>
        <a class="text-link" :href="readmeUrl" target="_blank" rel="noopener">{{ t('查看 README') }}</a>
      </div>
    </div>

    <ul v-else class="scope-list">
      <li v-for="scope in repos" :key="scope.id" class="scope-row">
        <div class="scope-main">
          <div class="scope-head">
            <h2>
              <router-link class="repo-link" :to="scopeLink(scope)" :aria-label="t('查看 {name} 的快照', { name: scope.name })">{{ scope.name }}</router-link>
            </h2>
            <span class="scope-count">{{ countLabel(scope) }}</span>
          </div>

          <ul v-if="scope.repositories.length" class="member-list">
            <li v-for="member in scope.repositories" :key="member.id || member.path" class="member-row">
              <div class="member-ident">
                <span class="member-name">{{ member.name || member.display_name }}</span>
                <span class="state-chip" :class="`state-${member.index_state || 'ready'}`">{{ stateText(member.index_state) }}</span>
              </div>
              <code class="member-path" :title="member.path">{{ member.path }}</code>
              <span v-if="member.snapshot_id" class="state-chip state-snapshot">{{ t('已发布快照') }}</span>
              <span v-else class="state-chip state-unsnapshotted">{{ t('尚未分析') }}</span>
              <button class="member-remove" type="button" :aria-label="t('移除此代码仓')" :title="t('移除此代码仓')" @click="askRemoveMember(scope, member)">×</button>
            </li>
          </ul>
          <p v-else class="member-empty">{{ t('此 Scope 还没有代码仓，添加后即可运行分析。') }}</p>

          <div v-if="addMemberForm[scope.id] !== undefined" class="member-add">
            <input
              data-testid="member-repository-path"
              v-model.trim="addMemberPath[scope.id]"
              :placeholder="t('代码仓绝对路径')"
              :aria-label="t('代码仓绝对路径')"
              @keyup.enter="addMember(scope)"
            />
            <button data-testid="confirm-member-repository" class="primary sm" type="button" :disabled="addingMember[scope.id]" @click="addMember(scope)">
              {{ addingMember[scope.id] ? t('添加中...') : t('确认') }}
            </button>
            <button class="secondary sm" type="button" @click="toggleAddMember(scope)">{{ t('取消') }}</button>
          </div>
        </div>

        <div class="scope-actions">
          <button class="primary sm" data-testid="run-analysis" type="button" :disabled="!scope.repositories.length || runningScope[scope.id]" @click="runAnalysis(scope)">
            {{ runningScope[scope.id] ? t('提交中...') : t('运行分析') }}
          </button>
          <button data-testid="add-member" class="secondary sm" type="button" @click="toggleAddMember(scope)">{{ t('添加代码仓') }}</button>
          <button class="danger-text sm" type="button" @click="askRemoveScope(scope)">{{ t('移除 Scope') }}</button>
        </div>
      </li>
    </ul>

    <div v-if="dialog" class="dialog-backdrop" @click.self="closeDialog">
      <div class="dialog" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-body" @keydown.esc="closeDialog">
        <h3 id="confirm-title">{{ dialog.title }}</h3>
        <p id="confirm-body">{{ dialog.body }}</p>
        <div class="dialog-actions">
          <button class="secondary" type="button" ref="dialogCancel" @click="closeDialog">{{ t('取消') }}</button>
          <button class="danger-fill" type="button" @click="confirmDialog">{{ dialog.confirmLabel }}</button>
        </div>
      </div>
    </div>

    <div v-if="toast" class="toast" role="status">
      <span>{{ toast.message }}</span>
      <button v-if="toast.undo" class="toast-undo" type="button" @click="undoRemove">{{ t('撤销') }}</button>
    </div>

    <p class="sr-only" aria-live="polite">{{ announcement }}</p>
  </div>
</template>

<script>
import { t } from '../i18n.js'

const README_URL = 'https://github.com/colbymchenry/codeevolution#readme'

export default {
  data() {
    return {
      repos: [],
      loadingScopes: false,
      loadError: null,
      showRegister: false,
      registering: false,
      newRepo: { name: '', path: '' },
      pathCheck: null,
      addMemberForm: {},
      addMemberPath: {},
      addingMember: {},
      runningScope: {},
      dialog: null,
      toast: null,
      announcement: '',
      copied: false,
      readmeUrl: README_URL,
      lastRemoved: null,
    }
  },
  computed: {
    canSubmit() {
      return Boolean(this.newRepo.name && this.newRepo.path) && this.pathCheck?.state !== 'missing' && this.pathCheck?.state !== 'not_git'
    },
  },
  async created() {
    await this.loadRepos()
  },
  methods: {
    t,
    stateText(state) {
      if (state === 'no_index') return this.t('未初始化索引')
      if (state === 'missing') return this.t('路径不存在')
      if (state === 'not_git') return this.t('不是 Git 仓库')
      return this.t('索引就绪')
    },
    countLabel(scope) {
      const count = scope.repositories.length
      return count === 1 ? this.t('1 个代码仓') : this.t('{count} 个代码仓', { count })
    },
    scopeLink(scope) {
      return { name: 'snapshots', query: { scope: scope.id } }
    },
    announce(message) {
      this.announcement = ''
      this.$nextTick(() => { this.announcement = message })
    },
    showToast(message, undo = false) {
      this.toast = { message, undo }
      clearTimeout(this._toastTimer)
      this._toastTimer = setTimeout(() => { this.toast = null }, undo ? 12000 : 4000)
    },
    toggleRegister() {
      this.showRegister = !this.showRegister
      if (!this.showRegister) this.pathCheck = null
      if (this.showRegister) this.$nextTick(() => this.$el.querySelector('[data-testid="repository-name"]')?.focus())
    },
    cancelRegister() {
      this.showRegister = false
      this.pathCheck = null
    },
    async copyCommand() {
      try {
        await navigator.clipboard.writeText('codegraph init')
        this.copied = true
        setTimeout(() => { this.copied = false }, 2000)
      } catch { this.announce('codegraph init') }
    },
    async loadRepos() {
      this.loadingScopes = true
      this.loadError = null
      try {
        const data = await this.$api.get('/api/scopes')
        const scopes = []
        for (const scope of data.scopes || []) {
          const members = await this.$api.get(`/api/scopes/${encodeURIComponent(scope.id)}/members`)
          const repositories = []
          for (const member of members.members || []) {
            let snapshotId = null
            try {
              const snapshots = await this.$api.get(`/api/repository-members/${encodeURIComponent(member.id)}/snapshots`, { limit: 1 })
              snapshotId = snapshots.items?.[0]?.id || null
            } catch { snapshotId = null }
            repositories.push({
              id: member.id,
              name: member.display_name,
              path: member.registered_path,
              index_state: member.index_state || 'ready',
              snapshot_id: snapshotId,
            })
          }
          scopes.push({ id: scope.id, name: scope.name, repositories })
        }
        this.repos = scopes
      } catch (error) {
        this.loadError = error
      } finally {
        this.loadingScopes = false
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
      if (this.registering) return
      this.registering = true
      const created = { scopeId: null }
      try {
        const data = await this.$api.get('/api/scopes')
        let scope = (data.scopes || []).find(item => item.name === this.newRepo.name)
        if (!scope) {
          const response = await this.$api.request('/api/scopes', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: this.newRepo.name }),
          })
          scope = response.scope || response
          created.scopeId = scope.id
        }
        await this.$api.request(`/api/scopes/${encodeURIComponent(scope.id)}/members`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            display_name: this.newRepo.path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || this.newRepo.name,
            registered_path: this.newRepo.path,
          }),
        })
        const name = this.newRepo.name
        this.newRepo = { name: '', path: '' }
        this.showRegister = false
        this.pathCheck = null
        await this.loadRepos()
        this.announce(this.t('已注册 {name}', { name }))
        this.showToast(this.t('已注册 {name}', { name }))
      } catch (error) {
        if (created.scopeId) {
          // Do not leave an unanalyzable scope behind (F28).
          try { await this.$api.delete(`/api/scopes/${encodeURIComponent(created.scopeId)}`) } catch { /* best effort */ }
        }
        this.loadError = null
        this.showToast(this.t('注册失败：{message}', { message: error.message }))
        this.announce(this.t('注册失败：{message}', { message: error.message }))
      } finally {
        this.registering = false
      }
    },
    toggleAddMember(scope) {
      if (this.addMemberForm[scope.id] !== undefined) {
        delete this.addMemberForm[scope.id]
        delete this.addMemberPath[scope.id]
      } else {
        this.addMemberForm[scope.id] = true
        this.addMemberPath[scope.id] = ''
        this.$nextTick(() => this.$el.querySelector('[data-testid="member-repository-path"]')?.focus())
      }
    },
    async addMember(scope) {
      const path = (this.addMemberPath[scope.id] || '').trim()
      if (!path) return
      this.addingMember[scope.id] = true
      try {
        await this.$api.request(`/api/scopes/${encodeURIComponent(scope.id)}/members`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            display_name: path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || scope.name,
            registered_path: path,
          }),
        })
        delete this.addMemberForm[scope.id]
        delete this.addMemberPath[scope.id]
        await this.loadRepos()
        this.announce(this.t('已添加代码仓'))
        this.showToast(this.t('已添加代码仓'))
      } catch (error) {
        this.showToast(this.t('添加代码仓失败：{message}', { message: error.message }))
      } finally {
        delete this.addingMember[scope.id]
      }
    },
    async runAnalysis(scope) {
      this.runningScope[scope.id] = true
      try {
        const memberIds = scope.repositories.map(member => member.id).filter(Boolean)
        const response = await this.$api.request('/api/analysis-runs', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ member_ids: memberIds }),
        })
        const run = response.run || response
        if (run?.id) window.sessionStorage?.setItem('codeevolution:last-analysis-run-id', run.id)
        this.announce(this.t('已提交 {count} 个成员的分析', { count: memberIds.length }))
        this.$router.push({ name: 'snapshots', query: { scope: scope.id } })
      } catch (error) {
        this.showToast(this.t('运行分析失败：{message}', { message: error.message }))
      } finally {
        this.runningScope[scope.id] = false
      }
    },
    askRemoveScope(scope) {
      const count = scope.repositories.length
      this.dialog = {
        kind: 'scope',
        scope,
        title: this.t('移除 Scope「{name}」？', { name: scope.name }),
        body: count
          ? this.t('将移除 {count} 个代码仓注册；不会删除代码、索引或已发布的快照。', { count })
          : this.t('这是一个空的 Scope；不会删除代码或已发布的快照。'),
        confirmLabel: this.t('移除'),
      }
      this.$nextTick(() => this.$refs.dialogCancel?.focus())
    },
    askRemoveMember(scope, member) {
      this.dialog = {
        kind: 'member',
        scope,
        member,
        title: this.t('从「{name}」移除此代码仓？', { name: scope.name }),
        body: member.path,
        confirmLabel: this.t('移除'),
      }
      this.$nextTick(() => this.$refs.dialogCancel?.focus())
    },
    closeDialog() {
      this.dialog = null
    },
    async confirmDialog() {
      const dialog = this.dialog
      if (!dialog) return
      this.dialog = null
      if (dialog.kind === 'scope') await this.removeScope(dialog.scope)
      else await this.removeMember(dialog.member)
    },
    async removeScope(scope) {
      try {
        await this.$api.delete(`/api/scopes/${encodeURIComponent(scope.id)}`)
        this.lastRemoved = { name: scope.name, repositories: scope.repositories.map(member => ({ path: member.path })) }
        this.repos = this.repos.filter(item => item.id !== scope.id)
        this.announce(this.t('已移除 {name}', { name: scope.name }))
        this.showToast(this.t('已移除 {name}', { name: scope.name }), true)
      } catch (error) {
        this.showToast(this.t('移除失败：{message}', { message: error.message }))
      }
    },
    async undoRemove() {
      const removed = this.lastRemoved
      if (!removed) return
      this.toast = null
      try {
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
        this.lastRemoved = null
        await this.loadRepos()
        this.announce(this.t('已恢复 {name}', { name: removed.name }))
      } catch (error) {
        this.showToast(this.t('撤销失败：{message}', { message: error.message }))
      }
    },
    async removeMember(member) {
      try {
        await this.$api.delete(`/api/repository-members/${encodeURIComponent(member.id)}`)
        await this.loadRepos()
        this.announce(this.t('已移除代码仓'))
        this.showToast(this.t('已移除代码仓'))
      } catch (error) {
        this.showToast(this.t('移除失败：{message}', { message: error.message }))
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
  max-width: 1120px;
}
.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 20px; }
.page-heading h1 { font-size: 24px; margin: 0 0 4px; color: var(--ink); }
.page-heading p { margin: 0; color: var(--muted); font-size: 13px; }
.primary, .secondary, .danger-text, .danger-fill, .sm {
  font: inherit; border-radius: 6px; cursor: pointer; white-space: nowrap;
}
.primary { border: 0; padding: 9px 14px; background: var(--red-fill); color: #fff; }
.primary:hover:not(:disabled) { background: #b81f3b; }
.primary:disabled, .secondary:disabled { opacity: 0.55; cursor: not-allowed; }
.secondary { border: 1px solid #cfd3da; padding: 9px 14px; background: #fff; color: #333a46; }
.secondary:hover:not(:disabled) { background: #f5f6f8; }
.danger-text { border: 1px solid transparent; padding: 9px 10px; background: transparent; color: var(--red-text); }
.danger-text:hover { background: #fdecef; border-color: #f2c6ce; }
.danger-fill { border: 0; padding: 9px 14px; background: #b3122f; color: #fff; }
.danger-fill:hover { background: #960f27; }
.sm { padding: 6px 10px; font-size: 12px; }

.register-form { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 16px; margin-bottom: 18px; }
.form-fields { display: grid; grid-template-columns: 220px minmax(260px, 1fr); gap: 12px 16px; align-items: end; }
.field { display: grid; gap: 6px; }
.field-label { color: var(--muted); font-size: 12px; }
.field input { border: 1px solid #cfd3da; border-radius: 6px; padding: 8px 10px; font: inherit; }
.field input:focus { outline: 2px solid var(--focus); outline-offset: 1px; border-color: var(--focus); }
.form-actions { display: flex; gap: 8px; grid-column: 1 / -1; justify-content: flex-end; }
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
.empty-actions { display: flex; align-items: center; gap: 14px; margin-top: 20px; flex-wrap: wrap; }
.text-link { color: var(--red-text); font-size: 13px; text-underline-offset: 3px; }

.scope-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 12px; }
.scope-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; padding: 16px 18px; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; }
.scope-main { min-width: 0; flex: 1; }
.scope-head { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.scope-head h2 { margin: 0; font-size: 16px; line-height: 1.35; }
.repo-link { color: var(--red-text); text-decoration: none; }
.repo-link:hover { text-decoration: underline; text-underline-offset: 3px; }
.scope-count { color: var(--muted); font-size: 12px; }
.member-list { list-style: none; margin: 10px 0 0; padding: 0; display: grid; gap: 6px; }
.member-row { display: flex; align-items: center; gap: 10px; min-width: 0; }
.member-ident { display: flex; align-items: center; gap: 8px; min-width: 0; }
.member-name { font-size: 13px; color: var(--ink); font-weight: 500; white-space: nowrap; }
.member-path { font-size: 12px; color: var(--muted); background: #f4f5f7; border-radius: 4px; padding: 2px 6px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; flex: 0 1 auto; }
.state-chip { font-size: 11px; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }
.state-ready { background: #eaf8f0; color: #1b6240; }
.state-no_index { background: #fff4e0; color: #7a4a00; }
.state-missing, .state-not_git { background: #fdecef; color: #8d2437; }
.state-snapshot { background: #eef2ff; color: #2b3f8f; }
.state-unsnapshotted { background: #f2f3f6; color: #4b5361; }
.member-remove { border: 1px solid transparent; background: none; color: var(--red-text); font-size: 16px; line-height: 1; width: 26px; height: 26px; border-radius: 6px; cursor: pointer; margin-left: auto; }
.member-remove:hover { background: #fdecef; border-color: #f2c6ce; }
.member-empty { margin: 10px 0 0; color: var(--muted); font-size: 13px; }
.member-add { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.member-add input { flex: 1 1 240px; min-width: 0; border: 1px solid #cfd3da; border-radius: 6px; padding: 6px 9px; font: inherit; font-size: 13px; }
.member-add input:focus { outline: 2px solid var(--focus); outline-offset: 1px; }
.scope-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }

.dialog-backdrop { position: fixed; inset: 0; z-index: 60; background: rgba(16, 20, 30, 0.45); display: flex; align-items: center; justify-content: center; padding: 20px; }
.dialog { background: #fff; border-radius: 10px; padding: 20px; max-width: 460px; width: 100%; box-shadow: 0 12px 32px rgba(16, 20, 30, 0.24); }
.dialog h3 { margin: 0 0 8px; font-size: 16px; color: var(--ink); }
.dialog p { margin: 0 0 18px; font-size: 13px; color: var(--muted); overflow-wrap: anywhere; }
.dialog-actions { display: flex; justify-content: flex-end; gap: 8px; }

.toast { position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%); z-index: 70; display: flex; align-items: center; gap: 14px; background: #1f2430; color: #f5f6f8; font-size: 13px; padding: 10px 16px; border-radius: 8px; box-shadow: 0 8px 20px rgba(16, 20, 30, 0.28); }
.toast-undo { border: 1px solid #6b7280; background: transparent; color: #fff; border-radius: 6px; padding: 3px 10px; font: inherit; font-size: 12px; cursor: pointer; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }

@media (max-width: 900px) {
  .scope-row { flex-direction: column; align-items: stretch; gap: 14px; }
  .scope-actions { flex-wrap: wrap; }
  .scope-actions button { min-height: 44px; }
  .form-fields { grid-template-columns: 1fr; }
  .member-remove { width: 44px; height: 44px; font-size: 18px; }
}
@media (max-width: 720px) {
  .page-header { flex-direction: column; align-items: stretch; gap: 12px; }
  .page-header .primary { width: 100%; min-height: 44px; }
  .member-row { flex-wrap: wrap; }
  .member-ident { order: 1; flex: 1 1 auto; }
  .member-remove { order: 2; margin-left: 0; }
  .member-path { order: 3; flex-basis: 100%; width: 100%; }
}
@media (prefers-reduced-motion: no-preference) {
  .primary, .secondary, .repo-link { transition: background-color 0.15s ease, color 0.15s ease; }
}
</style>
