<template>
  <details class="layer-rules" data-testid="layer-rules">
    <summary class="layer-rules-summary">
      <span class="layer-rules-title">{{ t('分层规则') }}</span>
      <span v-if="meta" class="layer-rules-state" :class="meta.exists ? 'ok' : 'warn'">
        {{ meta.exists ? t('仓库声明') : t('内置默认（未声明）') }}
      </span>
      <span v-if="meta" class="layer-rules-count">{{ t('基线 {count} 对', { count: meta.baseline_pairs }) }}</span>
      <span v-if="dirty" class="layer-rules-dirty">{{ t('未保存的修改') }}</span>
    </summary>

    <div class="layer-rules-body">
      <p class="layer-rules-hint">
        {{ t('每个仓库一份声明，保存在该仓库的 .codeevolution/layers.json；保存后重新分析生成新 Snapshot 才会更新上面的违规。') }}
      </p>

      <p v-if="error" class="layer-rules-error" role="alert">{{ error }}</p>
      <p v-else-if="loading && !meta" class="layer-rules-placeholder">{{ t('正在加载分层声明') }}</p>

      <template v-else-if="meta">
        <section class="layers-meta">
          <div><span>{{ t('配置文件') }}</span><code>{{ meta.config_path }}</code></div>
          <div>
            <span>{{ t('状态') }}</span>
            <strong :class="meta.exists ? 'ok' : 'warn'">
              {{ meta.exists ? t('仓库声明') : t('内置默认（未声明）') }}
            </strong>
          </div>
          <div><span>{{ t('基线') }}</span><strong>{{ t('{count} 对', { count: meta.baseline_pairs }) }}</strong></div>
          <div v-if="generated">
            <span>{{ t('覆盖率') }}</span>
            <strong>{{ Math.round((generated.coverage || 0) * 100) }}%</strong>
          </div>
        </section>

        <div class="layers-toolbar">
          <div class="layers-views" role="tablist">
            <button
              type="button"
              role="tab"
              class="view-tab"
              :class="{ active: view === 'form' }"
              :aria-selected="view === 'form'"
              data-testid="layers-view-form"
              @click="view = 'form'"
            >{{ t('结构化') }}</button>
            <button
              type="button"
              role="tab"
              class="view-tab"
              :class="{ active: view === 'json' }"
              :aria-selected="view === 'json'"
              data-testid="layers-view-json"
              @click="view = 'json'"
            >{{ t('JSON') }}</button>
          </div>
          <button class="secondary" type="button" :disabled="!!busy" @click="regenerate">
            {{ busy === 'init' ? t('生成中...') : t('重新生成声明') }}
          </button>
          <button v-if="view === 'json'" class="secondary" type="button" :disabled="!!busy" @click="format">{{ t('格式化') }}</button>
          <button class="secondary" type="button" :disabled="!!busy" @click="check">
            {{ busy === 'check' ? t('检查中...') : t('检查') }}
          </button>
          <button class="secondary" type="button" :disabled="!!busy" @click="acceptBaseline">
            {{ busy === 'baseline' ? t('写入中...') : t('把当前违规写入基线') }}
          </button>
          <button class="primary" type="button" :disabled="!!busy || !dirty" @click="save">
            {{ busy === 'save' ? t('保存中...') : t('保存') }}
          </button>
          <span class="layers-dirty">{{ dirty ? t('未保存的修改') : t('已保存') }}</span>
        </div>

        <p v-if="message" class="layers-message" :class="{ error: messageIsError }" :role="messageIsError ? 'alert' : 'status'">{{ message }}</p>

        <div class="layers-grid">
          <section class="layers-panel">
            <div class="layers-panel-heading">
              <h4>{{ t('分层声明') }}</h4>
              <span v-if="view === 'json'">{{ t('JSON · {count} 行', { count: editorLineCount }) }}</span>
              <span v-else>{{ t('{count} 层 · {pairs} 个方向', { count: layers.length, pairs: declaredPairCount }) }}</span>
            </div>

            <textarea
              v-if="view === 'json'"
              v-model="editor"
              class="layers-editor"
              spellcheck="false"
              :aria-label="t('分层声明')"
            />

            <div v-else class="layers-form">
              <p v-if="!config" class="layers-form-error">{{ t('当前 JSON 无法解析，切回 JSON 视图修正后再使用表单。') }}</p>
              <template v-else>
                <section class="layers-block" data-testid="layers-layers">
                  <h5>{{ t('分层') }}</h5>
                  <p v-if="!layers.length" class="layers-empty">{{ t('没有声明任何分层，先添加一层或从「重新生成声明」开始。') }}</p>
                  <div v-for="layer in layers" :key="layer.name" class="layer-row" data-testid="layer-row">
                    <input
                      class="layer-name"
                      :value="layer.name"
                      :aria-label="t('层名')"
                      @change="renameLayer(layer.name, $event.target.value)"
                    />
                    <div class="layer-globs">
                      <span v-for="glob in layer.globs" :key="glob" class="glob-chip">
                        <code>{{ glob }}</code>
                        <button type="button" :aria-label="t('删除模式')" @click="removeGlob(layer.name, glob)">×</button>
                      </span>
                      <input
                        class="glob-input"
                        :value="globInputs[layer.name] || ''"
                        :placeholder="t('添加模式，例如 **/domain/**')"
                        :aria-label="t('添加模式')"
                        @input="globInputs[layer.name] = $event.target.value"
                        @keydown.enter.prevent="addGlob(layer.name)"
                      />
                      <button class="mini" type="button" @click="addGlob(layer.name)">{{ t('添加') }}</button>
                      <button class="mini danger" type="button" @click="removeLayer(layer.name)">{{ t('删除层') }}</button>
                    </div>
                  </div>
                  <div class="layer-add">
                    <input v-model="newLayerName" :placeholder="t('层名称')" :aria-label="t('层名称')" />
                    <input
                      v-model="newLayerGlobs"
                      :placeholder="t('路径模式，逗号分隔')"
                      :aria-label="t('路径模式')"
                    />
                    <button class="mini" type="button" @click="addLayer">{{ t('添加层') }}</button>
                  </div>
                </section>

                <section class="layers-block" data-testid="layers-rules">
                  <h5>{{ t('规则') }}</h5>
                  <label class="layers-switch">
                    <input type="checkbox" :checked="config.rules.strict !== false" @change="toggleStrict">
                    <span>{{ t('严格模式') }}</span>
                    <small>{{ t('严格模式下，未在「允许」或「禁止」中声明的方向视为违规。') }}</small>
                  </label>
                  <div class="layers-ignore">
                    <span>{{ t('忽略层') }}</span>
                    <label v-for="layer in layers" :key="'ignore-' + layer.name" class="ignore-chip">
                      <input
                        type="checkbox"
                        :checked="ignored.has(layer.name)"
                        @change="toggleIgnore(layer.name)"
                      />
                      {{ layer.name }}
                    </label>
                    <small>{{ t('忽略层不参与方向判定。') }}</small>
                  </div>
                </section>

                <section class="layers-block" data-testid="layers-matrix">
                  <h5>{{ t('依赖方向') }}</h5>
                  <p class="layers-note">{{ t('行 = 来源层，列 = 目标层；点击单元格在「默认 / 允许 / 禁止」之间切换。') }}</p>
                  <div v-if="!layers.length" class="layers-empty">{{ t('先声明分层，才能配置依赖方向。') }}</div>
                  <div v-else class="matrix-wrap">
                    <table class="layers-matrix">
                      <thead>
                        <tr>
                          <th class="corner">{{ t('来源 \\ 目标') }}</th>
                          <th v-for="layer in layers" :key="'col-' + layer.name">{{ layer.name }}</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="row in layers" :key="'row-' + row.name">
                          <th>{{ row.name }}</th>
                          <td v-for="col in layers" :key="row.name + '>' + col.name">
                            <button
                              type="button"
                              class="matrix-cell"
                              :class="[pairState(row.name, col.name), { disabled: row.name === col.name }]"
                              :disabled="row.name === col.name"
                              :title="t('{from} → {to}', { from: row.name, to: col.name })"
                              :data-testid="'matrix-' + row.name + '-' + col.name"
                              :data-state="row.name === col.name ? 'same' : pairState(row.name, col.name)"
                              @click="cyclePair(row.name, col.name)"
                            >{{ pairLabel(row.name, col.name) }}</button>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <p class="layers-legend">
                    <span class="legend allow">{{ t('允许') }}</span>
                    <span class="legend deny">{{ t('禁止') }}</span>
                    <span class="legend none">{{ t('默认') }}</span>
                    <span>{{ t('同层调用不参与判定。') }}</span>
                  </p>
                </section>
              </template>
            </div>
          </section>

          <section class="layers-panel">
            <div class="layers-panel-heading">
              <h4>{{ t('检查结果') }}</h4>
              <span v-if="result">
                {{ t('新增 {count} 条 · 基线 {base} 条', { count: result.new_count, base: result.baselined }) }}
              </span>
            </div>
            <div v-if="!result" class="layers-placeholder">{{ t('点击“检查”查看当前声明的违规结果。') }}</div>
            <div v-else-if="!result.groups.length" class="layers-placeholder ok">
              {{ t('没有新增违规') }}
            </div>
            <div v-else class="layers-violations">
              <div v-for="group in result.groups" :key="group.from + '->' + group.to" class="layers-group">
                <div class="layers-group-heading">
                  <strong>{{ group.from }}</strong> → <strong>{{ group.to }}</strong>
                  <span>{{ t('共 {count} 条', { count: group.count }) }}</span>
                  <button
                    class="mini"
                    type="button"
                    :data-testid="'allow-' + group.from + '-' + group.to"
                    :disabled="!!busy"
                    @click="allowDirection(group.from, group.to)"
                  >{{ t('允许该方向') }}</button>
                  <button class="mini" type="button" :disabled="!!busy" @click="baselinePairs(group.items.map(toPair))">
                    {{ t('全部加入基线') }}
                  </button>
                </div>
                <table>
                  <tbody>
                    <tr v-for="(item, index) in group.items" :key="index">
                      <td><code>{{ item.source_file }}<template v-if="item.call_line">:{{ item.call_line }}</template></code></td>
                      <td class="arrow">→</td>
                      <td><code>{{ item.target_file }}</code></td>
                      <td class="row-actions">
                        <button class="mini" type="button" :disabled="!!busy" @click="baselinePairs([toPair(item)])">{{ t('加入基线') }}</button>
                        <button class="mini" type="button" :disabled="!!busy" @click="openSource(item)">{{ t('查看源码') }}</button>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <section v-if="sourceView" class="layers-source" data-testid="layers-source">
              <div class="layers-source-heading">
                <code>{{ sourceView.path }}<template v-if="sourceView.line">:{{ sourceView.line }}</template></code>
                <span v-if="sourceView.loading">{{ t('正在读取源码…') }}</span>
                <button class="mini" type="button" @click="closeSource">{{ t('关闭源码') }}</button>
              </div>
              <p v-if="sourceView.error" class="layers-source-error">{{ sourceView.error }}</p>
              <div v-else-if="sourceView.data" class="layers-source-code">
                <div
                  v-for="(line, index) in sourceLines"
                  :key="index"
                  class="source-line"
                  :class="{ highlight: sourceView.data.start_line + index === sourceView.line }"
                >
                  <span class="source-line-number">{{ sourceView.data.start_line + index }}</span>
                  <code>{{ line || ' ' }}</code>
                </div>
              </div>
            </section>
          </section>
        </div>
      </template>
    </div>
  </details>
</template>

<script>
import { t } from '../i18n.js'
import { errorMessage } from '../api/errors.js'

const JSON_HEADERS = { 'Content-Type': 'application/json' }

// Canonical rendering order for the layers the product itself names; anything
// else follows alphabetically so a repository can declare its own vocabulary.
const CANONICAL_ORDER = ['presentation', 'application', 'domain', 'infrastructure', 'test']

function sortPairs(pairs) {
  const seen = new Set()
  const rows = []
  for (const pair of pairs || []) {
    if (!Array.isArray(pair) || pair.length !== 2) continue
    const key = `${pair[0]}\u0000${pair[1]}`
    if (seen.has(key)) continue
    seen.add(key)
    rows.push([pair[0], pair[1]])
  }
  return rows.sort((a, b) => (a[0] + '\u0000' + a[1]).localeCompare(b[0] + '\u0000' + b[1]))
}

function sortLayerNames(names) {
  const known = CANONICAL_ORDER.filter((name) => names.includes(name))
  const rest = names.filter((name) => !known.includes(name)).sort()
  return [...known, ...rest]
}

export default {
  props: { snapshotId: { type: String, required: true } },
  data: () => ({
    meta: null,
    editor: '',
    savedEditor: '',
    result: null,
    message: '',
    messageIsError: false,
    error: null,
    loading: false,
    busy: '',
    view: 'form',
    globInputs: {},
    newLayerName: '',
    newLayerGlobs: '',
    sourceView: null,
  }),
  computed: {
    dirty() {
      return this.editor !== this.savedEditor
    },
    editorLineCount() {
      return this.editor ? this.editor.split('\n').length : 0
    },
    generated() {
      return this.config?.generated || null
    },
    config() {
      if (!this.editor) return null
      try {
        const value = JSON.parse(this.editor)
        if (!value || typeof value !== 'object' || Array.isArray(value)) return null
        if (!value.layers || typeof value.layers !== 'object') return null
        return value
      } catch {
        return null
      }
    },
    layers() {
      if (!this.config) return []
      return Object.keys(this.config.layers).map((name) => ({
        name,
        globs: Array.isArray(this.config.layers[name]) ? this.config.layers[name] : [],
      }))
    },
    layerNames() {
      return this.layers.map((layer) => layer.name)
    },
    ignored() {
      return new Set((this.config?.rules?.ignore || []).filter((name) => this.layerNames.includes(name)))
    },
    declaredPairCount() {
      const rules = this.config?.rules || {}
      return (rules.allow?.length || 0) + (rules.deny?.length || 0)
    },
    sourceLines() {
      return (this.sourceView?.data?.content || '').split('\n')
    },
  },
  watch: {
    snapshotId() {
      this.meta = null
      this.result = null
      this.message = ''
      this.error = null
      this.sourceView = null
      this.load()
    },
  },
  created() {
    this.load()
  },
  methods: {
    t,
    base() {
      return `/api/repository-snapshots/${encodeURIComponent(this.snapshotId)}/layers`
    },
    async load() {
      if (!this.snapshotId) return
      const seq = (this._loadSeq || 0) + 1
      this._loadSeq = seq
      const snapshotId = this.snapshotId
      this.loading = true
      this.error = null
      try {
        const data = await this.$api.get(this.base())
        if (seq !== this._loadSeq || snapshotId !== this.snapshotId) return
        this.meta = data
        this.editor = JSON.stringify(data.config, null, 2)
        this.savedEditor = this.editor
        this.result = null
        this.message = ''
        this.messageIsError = false
      } catch (error) {
        if (seq === this._loadSeq) {
          this.error = errorMessage(error, t('分层规则加载失败'))
          this.meta = null
        }
      } finally {
        if (seq === this._loadSeq) this.loading = false
      }
    },
    async regenerate() {
      if (this.busy) return
      this.busy = 'init'
      this.error = null
      this.message = ''
      this.messageIsError = false
      try {
        const data = await this.$api.request(`${this.base()}/init`, { method: 'POST' })
        this.editor = JSON.stringify(data.generated, null, 2)
        this.message = t('生成结果已放入编辑器，确认后点击保存。')
      } catch (error) {
        this.error = errorMessage(error)
      } finally {
        this.busy = ''
      }
    },
    format() {
      const config = this.parseEditor()
      if (config) this.editor = JSON.stringify(config, null, 2)
    },
    parseEditor() {
      try {
        const value = JSON.parse(this.editor)
        if (!value || typeof value !== 'object' || Array.isArray(value)) {
          this.message = t('声明必须是一个 JSON 对象。')
          this.messageIsError = true
          return null
        }
        return value
      } catch (error) {
        this.message = t('JSON 格式错误：{message}', { message: error.message })
        this.messageIsError = true
        return null
      }
    },
    canonicalize(config) {
      const rules = config.rules || {}
      const layers = {}
      for (const name of sortLayerNames(Object.keys(config.layers || {}))) {
        const globs = Array.isArray(config.layers[name]) ? config.layers[name] : []
        layers[name] = [...new Set(globs.filter((glob) => String(glob).trim()))]
      }
      return {
        ...config,
        version: config.version || 'layers/v1',
        layers,
        rules: {
          strict: rules.strict !== false,
          allow: sortPairs(rules.allow).filter(([from, to]) => layers[from] && layers[to]),
          deny: sortPairs(rules.deny).filter(([from, to]) => layers[from] && layers[to]),
          ignore: [...new Set((rules.ignore || []).filter((name) => layers[name]))].sort(),
        },
      }
    },
    mutate(mutator) {
      const config = this.parseEditor()
      if (!config) return null
      const draft = JSON.parse(JSON.stringify(config))
      draft.layers = draft.layers && typeof draft.layers === 'object' ? draft.layers : {}
      draft.rules = { ...(draft.rules || {}) }
      draft.rules.allow = Array.isArray(draft.rules.allow) ? draft.rules.allow : []
      draft.rules.deny = Array.isArray(draft.rules.deny) ? draft.rules.deny : []
      draft.rules.ignore = Array.isArray(draft.rules.ignore) ? draft.rules.ignore : []
      mutator(draft)
      this.editor = JSON.stringify(this.canonicalize(draft), null, 2)
      return draft
    },
    pairState(from, to) {
      const rules = this.config?.rules || {}
      if ((rules.deny || []).some((pair) => pair[0] === from && pair[1] === to)) return 'deny'
      if ((rules.allow || []).some((pair) => pair[0] === from && pair[1] === to)) return 'allow'
      return 'none'
    },
    pairLabel(from, to) {
      if (from === to) return '—'
      const state = this.pairState(from, to)
      if (state === 'allow') return t('允许')
      if (state === 'deny') return t('禁止')
      return t('默认')
    },
    cyclePair(from, to) {
      if (from === to) return
      const state = this.pairState(from, to)
      this.mutate((draft) => {
        draft.rules.allow = draft.rules.allow.filter((pair) => !(pair[0] === from && pair[1] === to))
        draft.rules.deny = draft.rules.deny.filter((pair) => !(pair[0] === from && pair[1] === to))
        if (state === 'none') draft.rules.allow.push([from, to])
        else if (state === 'allow') draft.rules.deny.push([from, to])
      })
    },
    setDirection(from, to, state) {
      this.mutate((draft) => {
        draft.rules.allow = draft.rules.allow.filter((pair) => !(pair[0] === from && pair[1] === to))
        draft.rules.deny = draft.rules.deny.filter((pair) => !(pair[0] === from && pair[1] === to))
        if (state === 'allow') draft.rules.allow.push([from, to])
        if (state === 'deny') draft.rules.deny.push([from, to])
      })
    },
    renameLayer(oldName, rawName) {
      const name = String(rawName || '').trim()
      if (!name || name === oldName) return
      if (this.layerNames.includes(name)) {
        this.message = t('层名重复：{name}', { name })
        this.messageIsError = true
        return
      }
      this.mutate((draft) => {
        const layers = {}
        for (const [key, globs] of Object.entries(draft.layers)) {
          layers[key === oldName ? name : key] = globs
        }
        draft.layers = layers
        for (const key of ['allow', 'deny']) {
          draft.rules[key] = draft.rules[key].map((pair) => pair.map((item) => (item === oldName ? name : item)))
        }
        draft.rules.ignore = draft.rules.ignore.map((item) => (item === oldName ? name : item))
      })
    },
    removeLayer(name) {
      this.mutate((draft) => {
        delete draft.layers[name]
        for (const key of ['allow', 'deny']) {
          draft.rules[key] = draft.rules[key].filter((pair) => !pair.includes(name))
        }
        draft.rules.ignore = draft.rules.ignore.filter((item) => item !== name)
      })
    },
    addLayer() {
      const name = this.newLayerName.trim()
      if (!name) {
        this.message = t('层名不能为空')
        this.messageIsError = true
        return
      }
      if (this.layerNames.includes(name)) {
        this.message = t('层名重复：{name}', { name })
        this.messageIsError = true
        return
      }
      const globs = this.newLayerGlobs.split(',').map((item) => item.trim()).filter(Boolean)
      this.mutate((draft) => {
        draft.layers[name] = globs
      })
      this.newLayerName = ''
      this.newLayerGlobs = ''
      this.message = t('已添加层：{name}', { name })
    },
    addGlob(layer) {
      const glob = (this.globInputs[layer] || '').trim()
      if (!glob) return
      this.mutate((draft) => {
        const current = Array.isArray(draft.layers[layer]) ? draft.layers[layer] : []
        if (!current.includes(glob)) draft.layers[layer] = [...current, glob]
      })
      this.globInputs[layer] = ''
    },
    removeGlob(layer, glob) {
      this.mutate((draft) => {
        draft.layers[layer] = (draft.layers[layer] || []).filter((item) => item !== glob)
      })
    },
    toggleStrict() {
      this.mutate((draft) => {
        draft.rules.strict = !(draft.rules.strict !== false)
      })
    },
    toggleIgnore(name) {
      this.mutate((draft) => {
        const current = new Set(draft.rules.ignore || [])
        if (current.has(name)) current.delete(name)
        else current.add(name)
        draft.rules.ignore = [...current]
      })
    },
    toPair(item) {
      return [item.source_file, item.target_file]
    },
    async save() {
      if (this.busy) return
      const config = this.parseEditor()
      if (!config) return
      if (!Object.keys(config.layers || {}).length) {
        this.message = t('至少要声明一个层。')
        this.messageIsError = true
        return
      }
      const payload = this.canonicalize(config)
      this.busy = 'save'
      this.error = null
      this.message = ''
      this.messageIsError = false
      try {
        const data = await this.$api.request(this.base(), {
          method: 'PUT',
          headers: JSON_HEADERS,
          body: JSON.stringify({ config: payload }),
        })
        this.editor = JSON.stringify(payload, null, 2)
        this.savedEditor = this.editor
        this.meta = { ...this.meta, exists: true }
        if (data.check) {
          this.result = data.check
          this.message = data.check.new_count
            ? t('声明已保存并重新检查：{count} 条新增违规', { count: data.check.new_count })
            : t('声明已保存并重新检查：没有新增违规')
        } else {
          this.message = t('声明已保存。')
        }
        this.messageIsError = false
      } catch (error) {
        this.message = errorMessage(error, t('保存失败'))
        this.messageIsError = true
      } finally {
        this.busy = ''
      }
    },
    async check() {
      const config = this.parseEditor()
      if (!config) return false
      this.busy = 'check'
      this.error = null
      this.message = ''
      this.messageIsError = false
      try {
        this.result = await this.$api.request(`${this.base()}/check`, {
          method: 'POST',
          headers: JSON_HEADERS,
          body: JSON.stringify({ config }),
        })
        this.message = this.result.new_count
          ? t('检查完成：{count} 条新增违规', { count: this.result.new_count })
          : t('没有新增违规')
        this.messageIsError = false
        return true
      } catch (error) {
        this.error = errorMessage(error)
        return false
      } finally {
        this.busy = ''
      }
    },
    async allowDirection(from, to) {
      if (this.busy) return
      this.setDirection(from, to, 'allow')
      if (await this.check()) {
        this.message = t('已允许 {from} → {to}，检查结果已刷新。', { from, to })
        this.messageIsError = false
      }
    },
    async baselinePairs(pairs) {
      if (this.busy) return
      if (!pairs || !pairs.length) return
      const config = this.parseEditor()
      if (!config) return
      this.busy = 'baseline'
      this.error = null
      try {
        const data = await this.$api.request(`${this.base()}/baseline`, {
          method: 'POST',
          headers: JSON_HEADERS,
          body: JSON.stringify({ config, pairs }),
        })
        this.meta = { ...this.meta, baseline_pairs: data.pairs }
        if (await this.check()) {
          this.message = t('已加入基线：{count} 对', { count: data.pairs })
          this.messageIsError = false
        }
      } catch (error) {
        this.error = errorMessage(error)
      } finally {
        this.busy = ''
      }
    },
    async acceptBaseline() {
      if (this.busy) return
      const config = this.parseEditor()
      if (!config) return
      this.busy = 'baseline'
      this.error = null
      this.message = ''
      this.messageIsError = false
      try {
        const data = await this.$api.request(`${this.base()}/baseline`, {
          method: 'POST',
          headers: JSON_HEADERS,
          body: JSON.stringify({ config }),
        })
        this.meta = { ...this.meta, baseline_pairs: data.pairs }
        this.message = t('基线已更新：{count} 对', { count: data.pairs })
        this.result = null
      } catch (error) {
        this.error = errorMessage(error)
      } finally {
        this.busy = ''
      }
    },
    async openSource(item) {
      const path = item.source_file
      const line = item.call_line || 0
      const seq = (this._sourceSeq || 0) + 1
      this._sourceSeq = seq
      this.sourceView = { path, line, loading: true, error: '', data: null }
      try {
        const data = await this.$api.get(
          `/api/repository-snapshots/${encodeURIComponent(this.snapshotId)}/source`,
          { path, line: line || '', context: 12 },
        )
        if (seq !== this._sourceSeq) return
        this.sourceView = { path, line, loading: false, error: '', data }
      } catch (error) {
        if (seq !== this._sourceSeq) return
        this.sourceView = {
          path,
          line,
          loading: false,
          error: error.status === 404 ? t('该文件不在当前 Snapshot 的源码清单内。') : errorMessage(error),
          data: null,
        }
      }
    },
    closeSource() {
      this.sourceView = null
    },
  },
}
</script>

<style>
.layer-rules { margin-top: 18px; border: 1px solid #e7e7eb; border-radius: 8px; background: #fbfbfd; }
.layer-rules-summary { display: flex; align-items: baseline; gap: 10px; padding: 12px 16px; cursor: pointer; font-size: 13px; }
.layer-rules-title { font-weight: 600; color: #333; }
.layer-rules-state { font-size: 12px; }
.layer-rules-state.ok { color: #23764a; }
.layer-rules-state.warn { color: #8a6418; }
.layer-rules-count { color: var(--ce-muted); font-size: 12px; }
.layer-rules-dirty { margin-left: auto; color: #b1481c; font-size: 12px; }
.layer-rules-body { padding: 4px 16px 16px; border-top: 1px solid #eee; }
.layer-rules-hint { margin: 12px 0 14px; color: var(--ce-muted); font-size: 12px; }
.layer-rules-error { margin: 12px 0; padding: 9px 12px; background: #f8d7da; border-radius: 6px; color: #721c24; font-size: 13px; }
.layer-rules-placeholder { padding: 20px 0; color: var(--ce-muted); font-size: 13px; }
.layers-meta { display: flex; gap: 1px; background: #e7e7eb; border: 1px solid #e7e7eb; border-radius: 8px; overflow: hidden; margin-bottom: 14px; }
.layers-meta > div { flex: 1; background: #fff; padding: 12px 14px; min-width: 0; }
.layers-meta > div:first-child { flex: 2.2; }
.layers-meta span { display: block; color: var(--ce-muted); font-size: 11px; margin-bottom: 5px; }
.layers-meta code { display: block; color: #444; font-size: 12px; overflow-wrap: anywhere; }
.layers-meta strong { font-size: 14px; }
.layers-meta .ok { color: #23764a; }
.layers-meta .warn { color: #8a6418; }
.layers-toolbar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 12px; }
.layers-toolbar .primary, .layers-toolbar .secondary { border-radius: 6px; padding: 8px 13px; cursor: pointer; }
.layers-toolbar .primary { border: 0; background: var(--ce-primary); color: #fff; }
.layers-toolbar .primary:hover:not(:disabled) { background: var(--ce-primary-hover); }
.layers-toolbar .secondary { border: 1px solid #cdd2dc; background: #fff; color: #444; }
.layers-toolbar button:disabled { opacity: .5; cursor: not-allowed; }
.layers-views { display: inline-flex; border: 1px solid #cdd2dc; border-radius: 6px; overflow: hidden; }
.layers-views .view-tab { border: 0; background: #fff; color: #555; padding: 8px 12px; cursor: pointer; font-size: 12px; }
.layers-views .view-tab + .view-tab { border-left: 1px solid #cdd2dc; }
.layers-views .view-tab.active { background: var(--ce-primary); color: #fff; }
.layers-dirty { color: var(--ce-muted); font-size: 12px; margin-left: auto; }
.layers-message { margin: 0 0 12px; padding: 9px 12px; background: #eef6f1; border-radius: 6px; color: #23764a; font-size: 13px; overflow-wrap: anywhere; }
.layers-message.error { background: #f8d7da; color: #721c24; }
.layers-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 16px; align-items: start; }
.layers-panel { background: #fff; border: 1px solid #e7e7eb; border-radius: 8px; overflow: hidden; }
.layers-panel-heading { display: flex; justify-content: space-between; align-items: baseline; padding: 14px 16px; border-bottom: 1px solid #eee; }
.layers-panel-heading h4 { margin: 0; font-size: 14px; }
.layers-panel-heading span { color: var(--ce-muted); font-size: 12px; }
.layers-editor { display: block; width: 100%; min-height: 380px; border: 0; padding: 14px 16px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; line-height: 1.6; resize: vertical; outline: none; }
.layers-form { padding: 12px 16px 16px; display: flex; flex-direction: column; gap: 16px; }
.layers-form-error { margin: 0; padding: 9px 12px; background: #f8d7da; border-radius: 6px; color: #721c24; font-size: 12px; }
.layers-block h5 { margin: 0 0 10px; font-size: 13px; color: #333; }
.layers-empty { margin: 0; color: var(--ce-muted); font-size: 12px; }
.layers-note { margin: -4px 0 10px; color: var(--ce-muted); font-size: 12px; }
.layer-row { border: 1px solid #ececf1; border-radius: 7px; padding: 8px 10px; margin-bottom: 8px; background: #fcfcfe; }
.layer-name { width: 100%; border: 1px solid #dfe3ea; border-radius: 5px; padding: 5px 8px; font-size: 12px; font-weight: 600; color: #333; margin-bottom: 6px; }
.layer-globs { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.glob-chip { display: inline-flex; align-items: center; gap: 4px; background: #eef1f7; border-radius: 10px; padding: 2px 4px 2px 8px; }
.glob-chip code { font-size: 11px; color: #444; }
.glob-chip button { border: 0; background: transparent; color: var(--ce-muted); cursor: pointer; font-size: 13px; line-height: 1; }
.glob-chip button:hover { color: #c0392b; }
.glob-input { flex: 1 1 180px; min-width: 140px; border: 1px dashed #cdd2dc; border-radius: 5px; padding: 4px 8px; font-size: 11px; }
.layers-block .mini, .layer-add button { border: 1px solid #cdd2dc; background: #fff; color: #444; border-radius: 5px; padding: 4px 8px; font-size: 11px; cursor: pointer; }
.layers-block .mini.danger { color: #b1481c; border-color: #e6c4b6; }
.layer-add { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px; }
.layer-add input { flex: 1 1 140px; min-width: 110px; border: 1px solid #dfe3ea; border-radius: 5px; padding: 5px 8px; font-size: 12px; }
.layers-switch { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12px; color: #333; cursor: pointer; }
.layers-switch small { color: var(--ce-muted); font-size: 11px; }
.layers-ignore { margin-top: 10px; display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: 12px; color: #555; }
.ignore-chip { display: inline-flex; align-items: center; gap: 4px; }
.layers-ignore small { color: var(--ce-muted); font-size: 11px; }
.matrix-wrap { overflow-x: auto; }
.layers-matrix { border-collapse: collapse; font-size: 12px; }
.layers-matrix th, .layers-matrix td { border: 1px solid #ececf1; padding: 3px; text-align: center; white-space: nowrap; }
.layers-matrix thead th { background: #f7f8fb; color: #444; font-weight: 600; padding: 5px 8px; }
.layers-matrix tbody th { background: #f7f8fb; color: #444; font-weight: 600; padding: 5px 8px; text-align: left; }
.layers-matrix .corner { color: var(--ce-muted); font-weight: 400; }
.matrix-cell { width: 66px; border: 0; border-radius: 4px; padding: 5px 0; font-size: 11px; cursor: pointer; background: #f4f5f8; color: var(--ce-muted); }
.matrix-cell.allow { background: #e3f4e9; color: #23764a; font-weight: 600; }
.matrix-cell.deny { background: #fbe4e4; color: #b3261e; font-weight: 600; }
.matrix-cell.disabled { background: transparent; color: var(--ce-disabled-text); cursor: not-allowed; }
.layers-legend { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 10px 0 0; color: var(--ce-muted); font-size: 11px; }
.layers-legend .legend { padding: 1px 7px; border-radius: 8px; }
.layers-legend .legend.allow { background: #e3f4e9; color: #23764a; }
.layers-legend .legend.deny { background: #fbe4e4; color: #b3261e; }
.layers-legend .legend.none { background: #f4f5f8; color: var(--ce-muted); }
.layers-placeholder { padding: 30px 16px; text-align: center; color: var(--ce-muted); font-size: 13px; }
.layers-placeholder.ok { color: #23764a; }
.layers-violations { max-height: 420px; overflow: auto; padding: 8px 0; }
.layers-group + .layers-group { border-top: 1px solid #eee; margin-top: 6px; padding-top: 6px; }
.layers-group-heading { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; padding: 8px 16px; font-size: 13px; }
.layers-group-heading span { margin-left: auto; color: var(--ce-muted); font-size: 12px; }
.layers-violations table { width: 100%; border-collapse: collapse; font-size: 12px; }
.layers-violations td { padding: 4px 8px; vertical-align: top; }
.layers-violations td:first-child { padding-left: 16px; }
.layers-violations td.arrow { color: var(--ce-muted); width: 16px; padding: 4px 0; }
.layers-violations td.row-actions { white-space: nowrap; text-align: right; }
.layers-violations code { color: #444; overflow-wrap: anywhere; }
.layers-source { border-top: 1px solid #eee; padding: 10px 16px 14px; background: #fbfbfd; }
.layers-source-heading { display: flex; gap: 10px; align-items: baseline; margin-bottom: 8px; }
.layers-source-heading code { font-size: 12px; color: #444; overflow-wrap: anywhere; }
.layers-source-heading span { color: var(--ce-muted); font-size: 12px; }
.layers-source-heading button { margin-left: auto; }
.layers-source-error { margin: 0; color: #b3261e; font-size: 12px; }
.layers-source-code { max-height: 320px; overflow: auto; background: #fff; border: 1px solid #ececf1; border-radius: 6px; padding: 6px 0; }
.source-line { display: flex; gap: 10px; padding: 0 10px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; line-height: 1.6; }
.source-line.highlight { background: #fff8e1; }
.source-line-number { color: var(--ce-muted); min-width: 42px; text-align: right; user-select: none; }
.source-line code { color: #333; white-space: pre-wrap; overflow-wrap: anywhere; }
@media (max-width: 1000px) {
  .layers-grid { grid-template-columns: 1fr; }
  .layers-meta { flex-wrap: wrap; }
}
@media (max-width: 720px) {
  .layer-rules-summary { flex-wrap: wrap; gap: 6px 10px; }
  .layer-rules-body { padding: 0 12px 14px; }
  .layers-meta > div, .layers-meta > div:first-child { flex-basis: 100%; }
  .layers-toolbar button { flex: 1 1 45%; min-height: 38px; }
  .layers-views { flex: 1 1 100%; }
  .layers-views .view-tab { flex: 1; min-height: 38px; }
  .layers-dirty { flex-basis: 100%; margin-left: 0; }
  .layers-editor { min-height: 300px; }
  .layers-violations { max-height: 320px; }
  .layers-group-heading { flex-wrap: wrap; padding: 8px 12px; }
  .layers-violations td:first-child { padding-left: 12px; }
  .layers-form { padding: 10px 12px 14px; }
}
</style>
