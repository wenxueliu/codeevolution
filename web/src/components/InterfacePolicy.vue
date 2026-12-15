<template>
  <details class="interface-policy" data-testid="interface-policy">
    <summary class="interface-policy-summary">
      <span class="interface-policy-title">{{ t('排除规则') }}</span>
      <span v-if="meta" class="interface-policy-state" :class="meta.exists ? 'ok' : 'warn'">
        {{ meta.exists ? t('仓库声明') : t('内置默认（未声明）') }}
      </span>
      <span v-if="dirty" class="interface-policy-dirty">{{ t('未保存的修改') }}</span>
    </summary>

    <div class="interface-policy-body">
      <p class="interface-policy-hint">
        {{ t('公开面排除规则保存在仓库的 .codeevolution/interface.json，可在此查看和修改；预览只重算当前 Snapshot 的公开面，保存后下次分析生成的新 Snapshot 才生效。') }}
      </p>

      <p v-if="error" class="interface-policy-error" role="alert">{{ error }}</p>
      <p v-else-if="loading && !meta" class="interface-policy-placeholder">{{ t('正在加载排除规则') }}</p>

      <template v-else-if="meta">
        <section class="policy-meta">
          <div><span>{{ t('配置文件') }}</span><code>{{ meta.config_path }}</code></div>
          <div>
            <span>{{ t('来源') }}</span>
            <strong :class="meta.exists ? 'ok' : 'warn'">
              {{ meta.exists ? t('仓库声明') : t('内置默认（未声明）') }}
            </strong>
          </div>
          <div v-if="policy">
            <span>{{ t('源码证据') }}</span>
            <strong>{{ policy.python_source_evidence ? t('启用') : t('关闭') }}</strong>
          </div>
        </section>

        <div class="policy-toolbar">
          <button class="secondary" type="button" :disabled="!!busy" @click="preview">
            {{ busy === 'preview' ? t('预览中...') : t('预览影响') }}
          </button>
          <button class="secondary" type="button" :disabled="!!busy" @click="resetDefaults">
            {{ t('恢复内置默认') }}
          </button>
          <button class="primary" type="button" :disabled="!!busy || !dirty" @click="save">
            {{ busy === 'save' ? t('保存中...') : t('保存') }}
          </button>
          <span class="policy-dirty">{{ dirty ? t('未保存的修改') : t('已保存') }}</span>
        </div>

        <p v-if="message" class="interface-policy-message">{{ message }}</p>

        <div class="policy-grid">
          <section
            v-for="field in listFields"
            :key="field.key"
            class="policy-panel"
            :data-testid="`policy-${field.key}`"
          >
            <div class="policy-panel-heading">
              <h4>{{ t(field.label) }}</h4>
              <span>{{ t('{count} 项', { count: (policy?.[field.key] || []).length }) }}</span>
            </div>
            <p class="policy-panel-hint">{{ t(field.hint) }}</p>
            <div class="policy-chips">
              <span
                v-for="item in policy?.[field.key] || []"
                :key="item"
                class="policy-chip"
              >
                <code>{{ item }}</code>
                <button
                  type="button"
                  class="policy-chip-remove"
                  :aria-label="t('移除 {name}', { name: item })"
                  @click="removeItem(field.key, item)"
                >×</button>
              </span>
              <span v-if="!(policy?.[field.key] || []).length" class="muted">{{ t('无') }}</span>
            </div>
            <form class="policy-add" @submit.prevent="addItem(field.key)">
              <input
                v-model="drafts[field.key]"
                type="text"
                :placeholder="t(field.placeholder)"
                :data-testid="`policy-input-${field.key}`"
              />
              <button class="secondary sm" type="submit" :disabled="!(drafts[field.key] || '').trim()">
                {{ t('添加') }}
              </button>
            </form>
          </section>
        </div>

        <label class="policy-toggle">
          <input v-model="policy.python_source_evidence" type="checkbox" @change="markDirty" />
          <span>{{ t('用源码证据识别 Python 的 @property 与 get_/set_ 访问器') }}</span>
        </label>
        <p class="policy-panel-hint">
          {{ t('关闭后不再解析源码，所有 Python 访问器都会保留在公开面（只会多列，不会误删）。') }}
        </p>

        <section v-if="previewResult" class="policy-preview" data-testid="policy-preview">
          <h4>{{ t('预览影响') }}</h4>
          <p>
            {{ t('按当前规则，公开入口 {entries} 个，覆盖 {files} 个文件。', { entries: previewResult.entry_count, files: previewResult.file_count }) }}
            <span v-if="previewResult.truncated">{{ t('（仅展示前 200 条）') }}</span>
          </p>
          <ul class="policy-preview-list">
            <li v-for="row in previewResult.entries" :key="`${row.qualified_name}@${row.line}`">
              <code>{{ row.name }}</code>
              <small>{{ row.file_path }}:{{ row.line }}</small>
            </li>
          </ul>
        </section>
      </template>
    </div>
  </details>
</template>

<script>
import { t } from '../i18n.js'
import { errorMessage } from '../api/errors.js'

function emptyDrafts() {
  return {
    excluded_segments: '',
    accessor_languages: '',
    object_methods: '',
    accessor_prefixes: '',
    jvm_languages: '',
  }
}

export default {
  name: 'InterfacePolicy',
  props: {
    snapshotId: { type: String, default: '' },
  },
  emits: ['refreshed'],
  data() {
    return {
      loading: false,
      busy: '',
      error: '',
      message: '',
      meta: null,
      policy: null,
      savedPolicy: null,
      drafts: emptyDrafts(),
      previewResult: null,
      listFields: [
        {
          key: 'excluded_segments',
          label: '排除的路径段',
          hint: '路径中出现这些目录名时不算公开面，例如 tests、docs、scripts。',
          placeholder: '例如 internal',
        },
        {
          key: 'accessor_languages',
          label: '按访问器规则处理的语言',
          hint: '这些语言的 getter/setter、构造方法与 Object 方法会被剔除。',
          placeholder: '例如 java',
        },
        {
          key: 'object_methods',
          label: 'Object 协议方法',
          hint: '这些方法名永远不算业务接口。',
          placeholder: '例如 compareTo',
        },
        {
          key: 'accessor_prefixes',
          label: '访问器前缀',
          hint: 'get、set、is 等前缀会与字段证据配合判定访问器。',
          placeholder: '例如 fetch',
        },
        {
          key: 'jvm_languages',
          label: 'JVM 源码树语言',
          hint: '这些语言按 src/main/java 包路径判断，com/example 不算示例目录。',
          placeholder: '例如 groovy',
        },
      ],
    }
  },
  computed: {
    dirty() {
      if (!this.policy || !this.savedPolicy) return false
      return JSON.stringify(this.policy) !== JSON.stringify(this.savedPolicy)
    },
  },
  watch: {
    snapshotId: {
      immediate: true,
      handler() {
        this.resetState()
        this.load()
      },
    },
  },
  methods: {
    t,
    resetState() {
      this.meta = null
      this.policy = null
      this.savedPolicy = null
      this.previewResult = null
      this.error = ''
      this.message = ''
      this.drafts = emptyDrafts()
    },
    base() {
      return `/api/repository-snapshots/${encodeURIComponent(this.snapshotId)}/interface-policy`
    },
    normalize(document) {
      const source = document || {}
      const list = (value) => (Array.isArray(value) ? value.map((item) => String(item)) : [])
      return {
        version: source.version || 'interface-policy/v1',
        excluded_segments: list(source.excluded_segments),
        accessor_languages: list(source.accessor_languages),
        object_methods: list(source.object_methods),
        accessor_prefixes: list(source.accessor_prefixes),
        jvm_languages: list(source.jvm_languages),
        python_source_evidence: source.python_source_evidence !== false,
      }
    },
    async load() {
      if (!this.snapshotId) return
      const token = (this._loadToken || 0) + 1
      this._loadToken = token
      this.loading = true
      this.error = ''
      try {
        const data = await this.$api.get(this.base())
        if (token !== this._loadToken) return
        this.meta = {
          config_path: data.config_path,
          exists: data.exists,
          repo_path: data.repo_path,
        }
        this.policy = this.normalize(data.policy)
        this.savedPolicy = JSON.parse(JSON.stringify(this.policy))
      } catch (error) {
        if (token !== this._loadToken) return
        this.error = errorMessage(error, t('加载排除规则失败'))
        this.meta = null
      } finally {
        if (token === this._loadToken) this.loading = false
      }
    },
    markDirty() {
      this.message = ''
    },
    mutation(op) {
      if (!this.policy) return
      op(this.policy)
      this.markDirty()
    },
    addItem(key) {
      const value = String(this.drafts[key] || '').trim()
      if (!value) return
      this.mutation((policy) => {
        if (!policy[key].includes(value)) policy[key].push(value)
        this.drafts = { ...this.drafts, [key]: '' }
      })
    },
    removeItem(key, value) {
      this.mutation((policy) => {
        policy[key] = policy[key].filter((item) => item !== value)
      })
    },
    async resetDefaults() {
      if (this.busy) return
      const snapshotId = this.snapshotId
      this.busy = 'defaults'
      this.error = ''
      this.message = ''
      try {
        const data = await this.$api.get(`${this.base()}/defaults`)
        if (snapshotId !== this.snapshotId) return
        this.policy = this.normalize(data.policy)
        this.message = t('已恢复内置默认，点击保存后生效。')
      } catch (error) {
        this.error = errorMessage(error, t('读取默认配置失败'))
      } finally {
        this.busy = ''
      }
    },
    async preview() {
      if (this.busy || !this.policy) return
      const snapshotId = this.snapshotId
      this.busy = 'preview'
      this.error = ''
      this.message = ''
      try {
        const data = await this.$api.request(this.base(), {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ policy: this.policy, preview: true }),
        })
        if (snapshotId !== this.snapshotId) return
        this.previewResult = data.preview || null
        this.message = t('预览完成，尚未保存。')
      } catch (error) {
        this.error = errorMessage(error, t('预览失败'))
      } finally {
        this.busy = ''
      }
    },
    async save() {
      if (this.busy || !this.policy) return
      const snapshotId = this.snapshotId
      this.busy = 'save'
      this.error = ''
      this.message = ''
      try {
        const data = await this.$api.request(this.base(), {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ policy: this.policy, preview: false }),
        })
        if (snapshotId !== this.snapshotId) return
        this.policy = this.normalize(data.policy)
        this.savedPolicy = JSON.parse(JSON.stringify(this.policy))
        this.meta = { ...(this.meta || {}), config_path: data.config_path, exists: true }
        this.previewResult = data.preview || null
        this.message = t('已保存到仓库；重新分析生成新 Snapshot 后生效。')
        this.$emit('refreshed')
      } catch (error) {
        this.error = errorMessage(error, t('保存失败'))
      } finally {
        this.busy = ''
      }
    },
  },
}
</script>

<style scoped>
.interface-policy { margin: 12px 0; border: 1px solid #e3e7ef; border-radius: 8px; background: #fbfcfe; }
.interface-policy-summary { display: flex; align-items: center; gap: 10px; padding: 10px 14px; cursor: pointer; }
.interface-policy-title { font-weight: 600; color: #252b36; }
.interface-policy-state { padding: 1px 8px; border-radius: 10px; font-size: 11px; }
.interface-policy-state.ok { background: #e7f4ea; color: #256b39; }
.interface-policy-state.warn { background: #fdf0dc; color: #8a5a12; }
.interface-policy-dirty { margin-left: auto; font-size: 11px; color: #b45309; }
.interface-policy-body { padding: 0 14px 14px; display: grid; gap: 10px; }
.interface-policy-hint { margin: 0; color: #67707f; font-size: 12px; line-height: 1.6; }
.interface-policy-error { margin: 0; color: #b42318; font-size: 12px; }
.interface-policy-message { margin: 0; color: #256b39; font-size: 12px; }
.policy-meta { display: flex; flex-wrap: wrap; gap: 18px; font-size: 12px; color: #67707f; }
.policy-meta > div { display: flex; gap: 6px; align-items: center; }
.policy-meta code { background: #eef1f6; padding: 1px 6px; border-radius: 4px; font-size: 11px; }
.policy-meta .ok { color: #256b39; }
.policy-meta .warn { color: #8a5a12; }
.policy-toolbar { display: flex; align-items: center; gap: 8px; }
.policy-dirty { margin-left: auto; font-size: 11px; color: #67707f; }
.policy-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; }
.policy-panel { border: 1px solid #e7ebf2; border-radius: 8px; padding: 10px 12px; background: #fff; }
.policy-panel-heading { display: flex; align-items: baseline; justify-content: space-between; }
.policy-panel-heading h4 { margin: 0; font-size: 13px; color: #252b36; }
.policy-panel-heading span { font-size: 11px; color: #67707f; }
.policy-panel-hint { margin: 4px 0 8px; font-size: 11px; color: var(--ce-muted); line-height: 1.5; }
.policy-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.policy-chip { display: inline-flex; align-items: center; gap: 4px; background: #eef1f6; border-radius: 10px; padding: 1px 4px 1px 8px; font-size: 11px; }
.policy-chip-remove { border: 0; background: transparent; color: #8a5a12; cursor: pointer; font-size: 13px; line-height: 1; padding: 0 2px; }
.policy-add { display: flex; gap: 6px; }
.policy-add input { flex: 1; min-width: 0; padding: 4px 8px; border: 1px solid #dfe4ee; border-radius: 6px; font-size: 12px; }
.policy-toggle { display: flex; align-items: center; gap: 8px; font-size: 12px; color: #3d4655; }
.policy-preview { border-top: 1px dashed #e3e7ef; padding-top: 10px; }
.policy-preview h4 { margin: 0 0 4px; font-size: 13px; color: #252b36; }
.policy-preview p { margin: 0 0 8px; font-size: 12px; color: #47505f; }
.policy-preview-list { margin: 0; padding-left: 16px; max-height: 220px; overflow: auto; display: grid; gap: 3px; }
.policy-preview-list li { font-size: 11px; color: #47505f; }
.policy-preview-list code { background: #eef1f6; border-radius: 4px; padding: 0 5px; }
.policy-preview-list small { margin-left: 6px; color: var(--ce-muted); }
</style>
