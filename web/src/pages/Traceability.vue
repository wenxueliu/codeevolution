<template>
  <div class="trace-page" data-testid="traceability" :aria-busy="busy || building ? 'true' : 'false'">
    <header class="trace-header">
      <div>
        <h1>{{ t('提交追溯图') }}</h1>
        <p>{{ t('从提交推断需求与问题，并连接代码文件与已有用例。') }}</p>
      </div>
    </header>

    <div class="trace-toolbar">
      <input
        v-model.trim="repo"
        data-testid="trace-repo"
        class="repo-input"
        :placeholder="t('仓库绝对路径')"
        :aria-label="t('仓库绝对路径')"
        @keyup.enter="load"
      />
      <button class="secondary" type="button" :disabled="busy" @click="load">{{ t('刷新') }}</button>
      <button
        class="primary"
        type="button"
        data-testid="trace-build"
        :disabled="building || !repo"
        @click="build"
      >
        {{ building ? t('构建中...') : t('构建追溯图') }}
      </button>
    </div>

    <p class="trace-note">
      {{ t('需求与问题由提交聚类推断，不是外部需求库；用例关系来自静态 import 与路径匹配，均可人工复核。') }}
    </p>

    <p v-if="error" class="inline-error" role="alert">
      <strong>{{ t('操作失败：{message}', { message: errorText(error) }) }}</strong>
      <button class="link" type="button" :disabled="busy" @click="load">{{ t('重试') }}</button>
    </p>

    <UiState
      v-if="!graph && !busy && !error"
      kind="empty"
      :title="t('尚未构建')"
      :message="t('输入本地 Git 仓库路径，构建提交、需求、问题、代码文件与用例之间的关系图。')"
    />
    <UiState v-else-if="busy && !graph" kind="loading" :title="t('正在加载')" />

    <UiState
      v-else-if="graph && !graph.built"
      kind="empty"
      :title="t('尚未构建')"
      :message="t('该仓库还没有追溯图，点击「构建追溯图」开始。')"
    />

    <template v-else-if="graph">
      <div class="summary" data-testid="trace-summary">
        <div v-for="card in cards" :key="card.key">
          <strong>{{ card.value }}</strong>
          <span>{{ card.label }}</span>
        </div>
      </div>

      <p class="trace-meta">
        <code>{{ graph.repo.path }}</code>
        <span>HEAD <code>{{ short(graph.repo.head) }}</code></span>
        <span>{{ formatTime(graph.repo.built_at) }}</span>
      </p>

      <p v-if="busy" class="refreshing" role="status" aria-live="polite">{{ t('正在刷新') }}</p>
      <nav class="tabs" role="tablist">
        <button role="tab" :aria-selected="tab === 'requirements' ? 'true' : 'false'" :class="{ active: tab === 'requirements' }" type="button" @click="tab = 'requirements'">
          {{ t('需求') }} ({{ graph.requirements.length }})
        </button>
        <button role="tab" :aria-selected="tab === 'issues' ? 'true' : 'false'" :class="{ active: tab === 'issues' }" type="button" @click="tab = 'issues'">
          {{ t('问题') }} ({{ graph.issues.length }})
        </button>
        <button role="tab" :aria-selected="tab === 'commits' ? 'true' : 'false'" :class="{ active: tab === 'commits' }" type="button" @click="tab = 'commits'">
          {{ t('提交') }} ({{ graph.commits.length }})
        </button>
        <button role="tab" :aria-selected="tab === 'tests' ? 'true' : 'false'" :class="{ active: tab === 'tests' }" type="button" @click="tab = 'tests'">
          {{ t('用例') }} ({{ graph.tests.length }})
        </button>
      </nav>

      <section v-if="tab === 'requirements'" class="panel" data-testid="trace-requirements">
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{{ t('需求') }}</th>
                <th>{{ t('范围') }}</th>
                <th>{{ t('提交') }}</th>
                <th>{{ t('文件数') }}</th>
                <th>{{ t('用例') }}</th>
                <th>{{ t('置信度') }}</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="item in graph.requirements" :key="item.id">
                <tr class="trace-row" :class="{ expanded: expanded === item.id }" tabindex="0" :aria-expanded="expanded === item.id ? 'true' : 'false'" @click="toggle(item.id)" @keydown.enter="toggle(item.id)" @keydown.space.prevent="toggle(item.id)">
                  <td>
                    <code class="trace-id">{{ item.id }}</code>
                    <span class="trace-title">{{ item.title }}</span>
                  </td>
                  <td>{{ item.scope }}</td>
                  <td>{{ item.commit_count }}</td>
                  <td>{{ item.file_count }}</td>
                  <td>{{ item.test_ids.length }}</td>
                  <td><span class="score">{{ pct(item.confidence) }}</span></td>
                </tr>
                <tr v-if="expanded === item.id" class="detail-row">
                  <td colspan="6">
                    <div class="detail-grid">
                      <div>
                        <h4>{{ t('关联提交') }}</h4>
                        <ul>
                          <li v-for="sha in item.commit_ids" :key="sha">
                            <code>{{ short(sha) }}</code>
                            <span>{{ commitById[sha]?.subject }}</span>
                          </li>
                        </ul>
                      </div>
                      <div>
                        <h4>{{ t('代码文件') }}</h4>
                        <ul>
                          <li v-for="path in item.code_files.slice(0, 15)" :key="path"><code>{{ path }}</code></li>
                        </ul>
                        <small v-if="item.code_files.length > 15">{{ t('共 {count} 个文件', { count: item.code_files.length }) }}</small>
                      </div>
                      <div>
                        <h4>{{ t('关联用例') }}</h4>
                        <ul>
                          <li v-for="id in item.test_ids" :key="id">
                            <span>{{ testById[id]?.name }}</span>
                            <small>{{ testById[id]?.path }}</small>
                          </li>
                        </ul>
                        <p v-if="!item.test_ids.length" class="detail-empty">{{ t('未匹配到用例') }}</p>
                      </div>
                      <div>
                        <h4>{{ t('关联问题') }}</h4>
                        <ul>
                          <li v-for="id in item.issue_ids" :key="id">
                            <button class="link" type="button" @click.stop="openIssue(id)">{{ id }}</button>
                            <span>{{ issueById[id]?.title }}</span>
                          </li>
                        </ul>
                        <p v-if="!item.issue_ids.length" class="detail-empty">{{ t('未发现关联问题') }}</p>
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </section>

      <section v-if="tab === 'issues'" class="panel" data-testid="trace-issues">
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{{ t('问题') }}</th>
                <th>{{ t('范围') }}</th>
                <th>{{ t('提交') }}</th>
                <th>{{ t('关联需求') }}</th>
                <th>{{ t('用例') }}</th>
                <th>{{ t('置信度') }}</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="item in graph.issues" :key="item.id">
                <tr class="trace-row" :class="{ expanded: expanded === item.id }" tabindex="0" :aria-expanded="expanded === item.id ? 'true' : 'false'" @click="toggle(item.id)" @keydown.enter="toggle(item.id)" @keydown.space.prevent="toggle(item.id)">
                  <td>
                    <code class="trace-id">{{ item.id }}</code>
                    <span class="trace-title">{{ item.title }}</span>
                  </td>
                  <td>{{ item.scope }}</td>
                  <td>{{ item.commit_count }}</td>
                  <td>
                    <button
                      v-for="id in item.requirement_ids"
                      :key="id"
                      class="link"
                      type="button"
                      @click.stop="openRequirement(id)"
                    >{{ id }}</button>
                    <span v-if="!item.requirement_ids.length">-</span>
                  </td>
                  <td>{{ item.test_ids.length }}</td>
                  <td><span class="score">{{ pct(item.confidence) }}</span></td>
                </tr>
                <tr v-if="expanded === item.id" class="detail-row">
                  <td colspan="6">
                    <div class="detail-grid">
                      <div>
                        <h4>{{ t('关联提交') }}</h4>
                        <ul>
                          <li v-for="sha in item.commit_ids" :key="sha">
                            <code>{{ short(sha) }}</code>
                            <span>{{ commitById[sha]?.subject }}</span>
                          </li>
                        </ul>
                      </div>
                      <div>
                        <h4>{{ t('代码文件') }}</h4>
                        <ul>
                          <li v-for="path in item.code_files.slice(0, 15)" :key="path"><code>{{ path }}</code></li>
                        </ul>
                        <small v-if="item.code_files.length > 15">{{ t('共 {count} 个文件', { count: item.code_files.length }) }}</small>
                      </div>
                      <div>
                        <h4>{{ t('关联用例') }}</h4>
                        <ul>
                          <li v-for="id in item.test_ids" :key="id">
                            <span>{{ testById[id]?.name }}</span>
                            <small>{{ testById[id]?.path }}</small>
                          </li>
                        </ul>
                        <p v-if="!item.test_ids.length" class="detail-empty">{{ t('未匹配到用例') }}</p>
                      </div>
                      <div>
                        <h4>{{ t('关联需求') }}</h4>
                        <ul>
                          <li v-for="id in item.requirement_ids" :key="id">
                            <button class="link" type="button" @click.stop="openRequirement(id)">{{ id }}</button>
                            <span>{{ requirementById[id]?.title }}</span>
                          </li>
                        </ul>
                        <p v-if="!item.requirement_ids.length" class="detail-empty">{{ t('未发现关联需求') }}</p>
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </section>

      <section v-if="tab === 'commits'" class="panel" data-testid="trace-commits">
        <div class="toolbar">
          <label class="search">
            <span>{{ t('搜索提交（标题 / SHA）') }}</span>
            <input v-model.trim="query" type="search" />
          </label>
          <span class="toolbar-count">{{ t('共 {count} 个提交', { count: filteredCommits.length }) }}</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{{ t('提交') }}</th>
                <th>{{ t('标题') }}</th>
                <th>{{ t('类型') }}</th>
                <th>{{ t('范围') }}</th>
                <th>{{ t('需求') }} / {{ t('问题') }}</th>
                <th>{{ t('用例') }}</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="item in filteredCommits" :key="item.sha">
                <tr class="trace-row" :class="{ expanded: expanded === item.sha }" tabindex="0" :aria-expanded="expanded === item.sha ? 'true' : 'false'" @click="toggle(item.sha)" @keydown.enter="toggle(item.sha)" @keydown.space.prevent="toggle(item.sha)">
                  <td><code>{{ item.short_sha }}</code></td>
                  <td>{{ item.subject }}</td>
                  <td>{{ item.change_type }}</td>
                  <td>{{ item.scope }}</td>
                  <td>
                    <button
                      v-for="id in item.requirement_ids"
                      :key="id"
                      class="link"
                      type="button"
                      @click.stop="openRequirement(id)"
                    >{{ id }}</button>
                    <button
                      v-for="id in item.issue_ids"
                      :key="id"
                      class="link danger"
                      type="button"
                      @click.stop="openIssue(id)"
                    >{{ id }}</button>
                    <span v-if="!item.requirement_ids.length && !item.issue_ids.length">-</span>
                  </td>
                  <td>{{ item.test_ids.length }}</td>
                </tr>
                <tr v-if="expanded === item.sha" class="detail-row">
                  <td colspan="6">
                    <div class="detail-grid">
                      <div>
                        <h4>{{ t('代码文件') }}</h4>
                        <ul>
                          <li v-for="file in item.files" :key="file.path">
                            <code>{{ file.path }}</code>
                            <small>{{ file.change_type }}</small>
                          </li>
                        </ul>
                      </div>
                      <div>
                        <h4>{{ t('关联需求') }}</h4>
                        <ul>
                          <li v-for="id in item.requirement_ids" :key="id">
                            <button class="link" type="button" @click.stop="openRequirement(id)">{{ id }}</button>
                            <span>{{ requirementById[id]?.title }}</span>
                          </li>
                        </ul>
                        <p v-if="!item.requirement_ids.length" class="detail-empty">{{ t('未发现关联需求') }}</p>
                      </div>
                      <div>
                        <h4>{{ t('关联问题') }}</h4>
                        <ul>
                          <li v-for="id in item.issue_ids" :key="id">
                            <button class="link" type="button" @click.stop="openIssue(id)">{{ id }}</button>
                            <span>{{ issueById[id]?.title }}</span>
                          </li>
                        </ul>
                        <p v-if="!item.issue_ids.length" class="detail-empty">{{ t('未发现关联问题') }}</p>
                      </div>
                      <div>
                        <h4>{{ t('关联用例') }}</h4>
                        <ul>
                          <li v-for="id in item.test_ids" :key="id">
                            <span>{{ testById[id]?.name }}</span>
                            <small>{{ testById[id]?.path }}</small>
                          </li>
                        </ul>
                        <p v-if="!item.test_ids.length" class="detail-empty">{{ t('未匹配到用例') }}</p>
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
        <p v-if="!filteredCommits.length" class="empty">{{ t('未找到匹配的提交') }}</p>
      </section>

      <section v-if="tab === 'tests'" class="panel" data-testid="trace-tests">
        <div class="toolbar">
          <label class="search">
            <span>{{ t('搜索用例（名称 / 路径）') }}</span>
            <input v-model.trim="testQuery" type="search" />
          </label>
          <span class="toolbar-count">{{ t('共 {count} 个用例', { count: filteredTests.length }) }}</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{{ t('用例') }}</th>
                <th>{{ t('类型') }}</th>
                <th>{{ t('覆盖文件') }}</th>
                <th>{{ t('需求') }} / {{ t('问题') }}</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="item in filteredTests" :key="item.id">
                <tr class="trace-row" :class="{ expanded: expanded === item.id }" tabindex="0" :aria-expanded="expanded === item.id ? 'true' : 'false'" @click="toggle(item.id)" @keydown.enter="toggle(item.id)" @keydown.space.prevent="toggle(item.id)">
                  <td>
                    <strong>{{ item.name }}</strong>
                    <small>{{ item.path }}</small>
                  </td>
                  <td>{{ item.kind }}</td>
                  <td>{{ item.covered.length }}</td>
                  <td>
                    <button
                      v-for="id in item.requirement_ids"
                      :key="id"
                      class="link"
                      type="button"
                      @click.stop="openRequirement(id)"
                    >{{ id }}</button>
                    <button
                      v-for="id in item.issue_ids"
                      :key="id"
                      class="link danger"
                      type="button"
                      @click.stop="openIssue(id)"
                    >{{ id }}</button>
                    <span v-if="!item.requirement_ids.length && !item.issue_ids.length">-</span>
                  </td>
                </tr>
                <tr v-if="expanded === item.id" class="detail-row">
                  <td colspan="4">
                    <div class="detail-grid">
                      <div>
                        <h4>{{ t('覆盖文件') }}</h4>
                        <ul>
                          <li v-for="covered in item.covered" :key="covered.path">
                            <code>{{ covered.path }}</code>
                            <small>{{ covered.method }} · {{ pct(covered.confidence) }}</small>
                          </li>
                        </ul>
                      </div>
                      <div>
                        <h4>{{ t('关联需求') }} / {{ t('问题') }}</h4>
                        <ul>
                          <li v-for="id in item.requirement_ids" :key="id">
                            <button class="link" type="button" @click.stop="openRequirement(id)">{{ id }}</button>
                            <span>{{ requirementById[id]?.title }}</span>
                          </li>
                          <li v-for="id in item.issue_ids" :key="id">
                            <button class="link danger" type="button" @click.stop="openIssue(id)">{{ id }}</button>
                            <span>{{ issueById[id]?.title }}</span>
                          </li>
                        </ul>
                        <p v-if="!item.requirement_ids.length && !item.issue_ids.length" class="detail-empty">{{ t('未关联需求或问题') }}</p>
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
        <p v-if="!filteredTests.length" class="empty">{{ t('未找到匹配的用例') }}</p>
      </section>
    </template>
  </div>
</template>

<script>
import UiState from '../components/UiState.vue'
import { locale, t } from '../i18n.js'
import { errorMessage } from '../api/errors.js'

const STORAGE_KEY = 'codeevolution:trace-repo'

export default {
  components: { UiState },
  data: () => ({
    repo: '',
    graph: null,
    busy: false,
    building: false,
    error: null,
    tab: 'requirements',
    expanded: '',
    query: '',
    testQuery: '',
  }),
  computed: {
    cards() {
      const summary = this.graph?.summary || {}
      return [
        { key: 'commits', value: summary.commits || 0, label: t('提交') },
        { key: 'requirements', value: summary.requirements || 0, label: t('需求') },
        { key: 'issues', value: summary.issues || 0, label: t('问题') },
        { key: 'tests', value: summary.tests || 0, label: t('用例') },
        { key: 'relations', value: summary.relations || 0, label: t('关系') },
      ]
    },
    commitById() {
      return Object.fromEntries((this.graph?.commits || []).map((item) => [item.sha, item]))
    },
    testById() {
      return Object.fromEntries((this.graph?.tests || []).map((item) => [item.id, item]))
    },
    requirementById() {
      return Object.fromEntries((this.graph?.requirements || []).map((item) => [item.id, item]))
    },
    issueById() {
      return Object.fromEntries((this.graph?.issues || []).map((item) => [item.id, item]))
    },
    filteredCommits() {
      const query = this.query.trim().toLowerCase()
      const commits = this.graph?.commits || []
      if (!query) return commits
      return commits.filter(
        (item) =>
          item.subject.toLowerCase().includes(query) ||
          item.sha.toLowerCase().startsWith(query) ||
          item.short_sha.toLowerCase().startsWith(query)
      )
    },
    filteredTests() {
      const query = this.testQuery.trim().toLowerCase()
      const tests = this.graph?.tests || []
      if (!query) return tests
      return tests.filter(
        (item) =>
          item.name.toLowerCase().includes(query) || item.path.toLowerCase().includes(query)
      )
    },
  },
  mounted() {
    let stored = ''
    try {
      stored = globalThis.localStorage?.getItem(STORAGE_KEY) || ''
    } catch {
      /* storage can be unavailable in private mode */
    }
    if (stored) {
      this.repo = stored
      this.load()
    }
  },
  methods: {
    t,
    errorText(error) { return errorMessage(error) },
    async load() {
      const repo = (this.repo || '').trim()
      if (!repo) { this.error = null; return }
      const seq = (this._loadSeq || 0) + 1
      this._loadSeq = seq
      this.busy = true
      try {
        const graph = await this.$api.get('/api/traceability', { repo })
        if (seq !== this._loadSeq || repo !== (this.repo || '').trim()) return
        this.graph = graph
        this.error = null
        this.persistRepo(repo)
      } catch (error) {
        if (seq === this._loadSeq) this.error = error
      } finally {
        if (seq === this._loadSeq) this.busy = false
      }
    },
    async build() {
      const repo = (this.repo || '').trim()
      if (!repo || this.building) return
      this.building = true
      this.error = null
      try {
        await this.$api.request('/api/traceability/build', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repo }),
        })
        this.persistRepo(repo)
        if (repo === (this.repo || '').trim()) await this.load()
      } catch (error) {
        this.error = error
      } finally {
        this.building = false
      }
    },
    persistRepo(repo = this.repo) {
      try {
        globalThis.localStorage?.setItem(STORAGE_KEY, repo)
      } catch {
        /* storage can be unavailable in private mode */
      }
    },
    toggle(key) {
      this.expanded = this.expanded === key ? '' : key
    },
    openRequirement(id) {
      this.tab = 'requirements'
      this.expanded = id
    },
    openIssue(id) {
      this.tab = 'issues'
      this.expanded = id
    },
    short(value) {
      return (value || '').slice(0, 8)
    },
    pct(value) {
      const number = Number(value)
      return Number.isFinite(number) ? `${Math.round(number * 100)}%` : '-'
    },
    formatTime(value) {
      if (!value) return '-'
      const date = new Date(value)
      if (Number.isNaN(date.getTime())) return String(value)
      try {
        return new Intl.DateTimeFormat(locale.value === 'en' ? 'en' : 'zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(date)
      } catch {
        return String(value)
      }
    },
  },
}
</script>

<style scoped>
.trace-page { display: flex; flex-direction: column; gap: 16px; }
.trace-header { display: block; }
.trace-header h1 { margin: 0 0 5px; font-size: 24px; }
.trace-header p { margin: 0; color: var(--ce-muted); font-size: 13px; }
.trace-toolbar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.repo-input { flex: 1 1 320px; max-width: 620px; min-width: 0; border: 1px solid #cfd3da; border-radius: 6px; padding: 8px 10px; }
.refreshing { margin: 0; color: var(--ce-muted); font-size: 12px; }
.trace-row:focus-visible { outline: 2px solid #1d4ed8; outline-offset: -2px; }
.primary, .secondary { border-radius: 6px; padding: 8px 13px; cursor: pointer; }
.primary { border: 0; background: var(--ce-primary); color: #fff; }
.primary:hover:not(:disabled) { background: var(--ce-primary-hover); }
.primary:disabled, .secondary:disabled { background: var(--ce-disabled-bg); color: var(--ce-disabled-text); border-color: #dadde4; cursor: not-allowed; }
.secondary:hover:not(:disabled) { background: #f5f6f8; }
.secondary { border: 1px solid #cdd2dc; background: #fff; color: #444; }
.trace-note { margin: 0; padding: 10px 14px; border: 1px solid #f0d9a8; background: #fffaf0; color: #7a5a16; border-radius: 8px; font-size: 12px; line-height: 1.55; }
.inline-error { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin: 0; padding: 10px 14px; border-radius: 6px; background: #fdecef; color: #8d2437; font-size: 13px; overflow-wrap: anywhere; }
.summary { display: flex; background: #fff; border: 1px solid #e7e7eb; border-radius: 8px; }
.summary div { flex: 1; padding: 13px 16px; border-right: 1px solid #eee; }
.summary div:last-child { border: 0; }
.summary strong, .summary span { display: block; }
.summary strong { font-size: 21px; color: var(--ce-primary-text); }
.summary span { color: var(--ce-muted); font-size: 12px; margin-top: 3px; }
.trace-meta { margin: 0; display: flex; gap: 14px; flex-wrap: wrap; color: var(--ce-muted); font-size: 12px; }
.trace-meta code, .trace-title, .trace-id { overflow-wrap: anywhere; }
.trace-meta code { color: #333; }
.tabs { display: flex; gap: 6px; }
.tabs button { border: 1px solid #e1e4ea; background: #fff; color: #555; border-radius: 6px; padding: 7px 12px; cursor: pointer; }
.tabs button.active { border-color: #e94560; color: var(--ce-primary-text); background: #fff5f7; }
.panel { background: #fff; border: 1px solid #e7e7eb; border-radius: 8px; overflow: hidden; }
.table-wrap { overflow: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 10px 12px; border-bottom: 1px solid #eee; text-align: left; vertical-align: top; }
th { color: var(--ce-muted); font-size: 11px; white-space: nowrap; }
.trace-row { cursor: pointer; }
.trace-row:hover, .trace-row.expanded { background: #fff9fa; }
.trace-id { display: block; color: #2670a6; font-size: 11px; margin-bottom: 2px; }
.trace-title { display: block; }
.score { color: #1a8050; font-weight: 700; }
.link { border: 0; background: transparent; color: #2670a6; cursor: pointer; padding: 0 6px 0 0; }
.link.danger { color: #b8324a; }
.detail-row td { background: #fafafd; }
.detail-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.detail-grid h4 { margin: 0 0 6px; font-size: 12px; color: #555; }
.detail-grid ul { margin: 0; padding-left: 16px; }
.detail-grid li { margin: 4px 0; word-break: break-all; }
.detail-grid small, .detail-empty { display: block; color: #999; font-size: 11px; }
.toolbar { display: flex; gap: 12px; align-items: end; padding: 12px; border-bottom: 1px solid #eee; }
.toolbar .search { flex: 1; display: grid; gap: 5px; color: #555; font-size: 12px; }
.toolbar input { border: 1px solid #cfd3da; border-radius: 5px; padding: 7px 8px; }
.toolbar-count { color: var(--ce-muted); font-size: 12px; white-space: nowrap; }
.empty { margin: 0; padding: 28px; text-align: center; color: var(--ce-muted); }
@media (max-width: 800px) {
  .repo-input { flex: 1 1 100%; width: 100%; max-width: none; }
  .trace-toolbar button { flex: 1 1 0; min-width: 0; min-height: 40px; white-space: nowrap; }
  .summary { flex-wrap: wrap; }
  .summary div { min-width: 50%; }
  .detail-grid { grid-template-columns: 1fr; }
  .tabs { overflow-x: auto; }
  .tabs button { flex: 0 0 auto; }
  .toolbar { flex-direction: column; align-items: stretch; }
}
@media (max-width: 720px) {
  .trace-header h1 { font-size: 20px; }
  .trace-header p { font-size: 12px; line-height: 1.5; }
}
</style>
