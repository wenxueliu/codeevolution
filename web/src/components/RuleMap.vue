<template>
  <div class="rule-map" data-testid="rule-map">
    <UiState v-if="loading" kind="loading" :title="t('正在加载业务规则地图')" />
    <UiState v-else-if="error" kind="error" :title="t('加载规则地图失败')" :message="error" :action-label="t('重试')" @action="load" />
    <UiState v-else-if="map && !hasRules" kind="empty" :title="t('暂无规则')" :message="t('该 Snapshot 还没有可聚合的接口业务规则。请先在「API 契约」中生成端点解释。')" />
    <template v-else-if="map">
      <p v-if="actionError" class="rule-action-error" role="alert">{{ actionError }}</p>
      <div v-if="mode !== 'service'" class="rule-metrics">
        <div class="metric">{{ surfaceSummary.interface_count || 0 }} <small>{{ mode === 'interface' ? t('个公开接口') : t('个接口') }}</small></div>
        <div class="metric">{{ surfaceSummary.interfaces_with_rules || 0 }} <small>{{ t('个有规则') }}</small></div>
        <div class="metric">{{ Math.round((surfaceSummary.coverage || 0) * 100) }}% <small>{{ t('覆盖率') }}</small></div>
        <div class="metric">{{ surfaceSummary.group_count || 0 }} <small>{{ mode === 'interface' ? t('个模块') : t('个分组') }}</small></div>
        <div class="metric">{{ surfaceSummary.rule_count || 0 }} <small>{{ t('条规则') }}</small></div>
        <div class="metric">{{ surfaceSummary.shared_rule_count || 0 }} <small>{{ t('条共享') }}</small></div>
      </div>

      <div class="rule-toolbar">
        <div class="rule-tabs" role="tablist">
          <button type="button" role="tab" :aria-selected="mode === 'api' ? 'true' : 'false'" :class="{ active: mode === 'api' }" @click="switchMode('api')">{{ t('服务规则') }}</button>
          <button type="button" role="tab" :aria-selected="mode === 'interface' ? 'true' : 'false'" :class="{ active: mode === 'interface' }" @click="switchMode('interface')">{{ t('公开接口规则') }} ({{ interfaceSummary.rule_count || 0 }})</button>
          <button type="button" role="tab" :aria-selected="mode === 'service' ? 'true' : 'false'" :class="{ active: mode === 'service' }" @click="switchMode('service')">{{ t('服务级规则') }} ({{ serviceAll.invariant_count || 0 }})</button>
          <button type="button" role="tab" :aria-selected="mode === 'integration' ? 'true' : 'false'" :class="{ active: mode === 'integration' }" @click="switchMode('integration')">{{ t('跨服务集成') }} ({{ summary.integration_count || 0 }})</button>
          <button type="button" role="tab" :aria-selected="mode === 'quality' ? 'true' : 'false'" :class="{ active: mode === 'quality' }" @click="switchMode('quality')">{{ t('质量检查') }} ({{ qualityCount }})</button>
        </div>
        <label v-if="mode !== 'service'" class="rule-search">
          <input v-model.trim="search" type="search" :aria-label="t('搜索规则、分组或接口')" :placeholder="t('搜索规则、分组或接口')" />
        </label>
        <label v-if="mode === 'api' || mode === 'interface'" class="rule-select">
          <select v-model="typeFilter" :aria-label="t('类型')">
            <option value="">{{ t('全部类型') }}</option>
            <option v-for="type in ruleTypes" :key="type" :value="type">{{ t(type) }}</option>
          </select>
        </label>
        <label v-if="mode === 'api' || mode === 'interface'" class="rule-check">
          <input v-model="sharedOnly" type="checkbox" /> {{ t('仅共享规则') }}
        </label>
        <label v-if="mode === 'quality'" class="rule-select">
          <select v-model="surfaceFilter" :aria-label="t('类型')">
            <option value="">{{ t('全部面') }}</option>
            <option value="api">{{ t('API') }}</option>
            <option value="interface">{{ t('公开接口') }}</option>
          </select>
        </label>
        <button type="button" class="secondary sm" :disabled="savingMap" @click="saveMap">{{ savingMap ? t('保存中...') : t('保存规则集') }}</button>
        <span v-if="savedDigest" class="rule-saved">{{ t('已保存 {digest}', { digest: savedDigest.slice(0, 8) }) }}</span>
        <button type="button" class="secondary sm" :disabled="exporting" @click="exportMap">{{ t('导出规则地图') }}</button>
      </div>

      <div v-if="mode === 'api' || mode === 'interface'" class="rule-columns">
        <aside class="rule-groups">
          <button type="button" class="rule-group" :class="{ active: !selectedGroup }" @click="selectGroup('')">
            <span>{{ t('全部规则') }}</span><small>{{ surfaceSummary.rule_count || 0 }}</small>
          </button>
          <button v-for="group in surfaceGroups" :key="group.group_key" type="button" class="rule-group" :class="{ active: selectedGroup === group.group_key }" @click="selectGroup(group.group_key)">
            <span>{{ group.group_key }}</span><small>{{ group.rule_count }}</small>
          </button>
        </aside>

        <section class="rule-list">
          <div class="rule-list-head">
            <div>
              <h3>{{ selectedGroup || (mode === 'interface' ? t('公开接口规则（按模块汇总）') : t('服务级规则（去重汇总）')) }}</h3>
              <p v-if="selectedGroup && activeGroup">
                {{ t('{count} 个接口', { count: activeGroup.interface_count }) }} · {{ t('覆盖率') }} {{ Math.round((activeGroup.coverage || 0) * 100) }}%
              </p>
            </div>
            <span>{{ visibleRules.length }} {{ t('条') }}</span>
          </div>

          <div v-if="selectedGroup && groupInterfaces.length" class="rule-interfaces">
            <button v-for="item in groupInterfaces" :key="item.interface_key" type="button" class="rule-interface" :class="{ active: selectedInterface === item.interface_key }" @click="selectInterface(item.interface_key)">
              <code>{{ item.label || (item.method ? `${item.method} ${item.path}` : item.name) }}</code><small>{{ item.rule_count }}</small>
            </button>
            <button v-if="selectedInterface" type="button" class="rule-interface clear" @click="selectInterface('')">{{ t('清除接口筛选') }}</button>
          </div>

          <div v-if="visibleRules.length" class="rule-cards">
            <RuleCard v-for="rule in visibleRules" :key="rule.atom_id" :rule="rule" :show-groups="!selectedGroup" />
          </div>
          <UiState v-else kind="empty" :title="t('暂无规则')" :message="t('该分组暂无规则')" />
        </section>
      </div>

      <template v-else-if="mode === 'service'">
        <div class="service-summary">
          <span class="integration-chip">{{ t('规则数量') }} {{ serviceAll.rule_count || 0 }}</span>
          <span class="integration-chip">{{ t('不变量') }} {{ serviceAll.invariant_count || 0 }}</span>
          <span class="integration-chip">{{ t('共享') }} {{ serviceAll.shared_rule_count || 0 }}</span>
          <span class="integration-chip">{{ t('本地') }} {{ serviceAll.local_rule_count || 0 }}</span>
          <span class="integration-chip">{{ t('分组数') }} {{ serviceAll.group_count || 0 }}</span>
          <span class="quality-hint">{{ t('不变量阈值：出现在至少 {count} 个分组', { count: serviceAll.invariant_threshold || 2 }) }}</span>
          <button type="button" class="secondary sm" :disabled="synthesizingService" @click="synthesizeService">{{ synthesizingService ? t('生成中...') : t('生成服务级规则') }}</button>
        </div>
        <div v-if="serviceSynthesis" class="service-synthesis">
          <h3>{{ t('服务级规则建议') }}</h3>
          <article v-for="(rule, index) in serviceSynthesis.service_rules || []" :key="index" class="quality-card">
            <header>
              <span class="quality-kind">{{ rule.kind === 'invariant' ? t('不变量') : t('能力规则') }}</span>
              <span class="quality-group">{{ t('来源规则') }} {{ (rule.source_rule_ids || []).length }}</span>
            </header>
            <p class="rule-text">{{ rule.statement }}</p>
            <p v-if="rule.rationale" class="quality-hint">{{ rule.rationale }}</p>
          </article>
        </div>
        <div v-if="serviceRules.length" class="rule-cards">
          <RuleCard v-for="rule in serviceRules" :key="rule.atom_id" :rule="rule" show-groups />
        </div>
        <UiState v-else kind="empty" :title="t('暂无服务级规则')" :message="t('先生成接口规则，再汇总为服务级规则。')" />
      </template>

      <template v-else-if="mode === 'integration'">
        <div class="integration-summary">
          <span class="integration-chip cross">{{ t('跨服务') }} {{ summary.cross_service_integration_count || 0 }}</span>
          <span v-for="kind in integrationKinds" :key="kind.kind" class="integration-chip">{{ kindLabel(kind.kind) }} {{ kind.count }}</span>
          <label class="rule-select">
            <select v-model="kindFilter" :aria-label="t('类型')">
              <option value="">{{ t('全部类型') }}</option>
              <option v-for="kind in integrationKinds" :key="kind.kind" :value="kind.kind">{{ kind.kind }} · {{ kindLabel(kind.kind) }}</option>
            </select>
          </label>
        </div>
        <div v-if="visibleIntegrations.length" class="integration-grid">
          <article v-for="item in visibleIntegrations" :key="item.integration_id" class="integration-card" :class="item.scope">
            <header>
              <span class="integration-kind">{{ item.kind }}</span>
              <span class="integration-scope">{{ item.scope === 'cross_service' ? t('跨服务') : t('资源集成') }}</span>
              <code class="integration-target">{{ item.target }}</code>
            </header>
            <dl>
              <div v-if="item.operation"><dt>{{ t('操作') }}</dt><dd><code>{{ item.operation }}</code></dd></div>
              <div v-if="item.input_or_key"><dt>{{ t('输入/Key') }}</dt><dd>{{ item.input_or_key }}</dd></div>
              <div v-if="item.result_usage"><dt>{{ t('结果用途') }}</dt><dd>{{ item.result_usage }}</dd></div>
            </dl>
            <footer>
              <code>{{ item.method }} {{ item.path }}</code>
              <span>{{ item.handler }}</span>
              <small>{{ item.file }}:{{ item.line }}<template v-if="item.evidence_lines?.length"> · {{ t('源码行') }} {{ item.evidence_lines.join(', ') }}</template></small>
            </footer>
          </article>
        </div>
        <UiState v-else kind="empty" :title="t('暂无规则')" :message="t('没有匹配的集成契约')" />
      </template>

      <template v-else>
        <div class="quality-summary">
          <span class="integration-chip">{{ t('冲突') }} {{ visibleConflicts.length }}</span>
          <span class="integration-chip">{{ t('合并候选') }} {{ visibleCandidates.length }}</span>
          <span class="quality-hint">{{ t('合并候选仅提示，不自动合并；冲突需人工确认。') }}</span>
        </div>

        <section class="quality-section">
          <h3>{{ t('规则冲突') }}</h3>
          <div v-if="visibleConflicts.length" class="quality-list">
            <article v-for="conflict in visibleConflicts" :key="conflict.conflict_id" class="quality-card conflict">
              <header>
                <span class="quality-kind">{{ conflictKindLabel(conflict.kind) }}</span>
                <span class="quality-status" :class="'status-' + conflict.status">{{ conflictStatusLabel(conflict.status) }}</span>
                <span class="quality-group">{{ conflict.group_key }}</span>
              </header>
              <div class="quality-pair">
                <div><small>{{ t('规则 A') }}</small><p>{{ conflict.atom_a?.text }}</p><code>{{ sourceLabel(conflict.atom_a) }}</code></div>
                <div><small>{{ t('规则 B') }}</small><p>{{ conflict.atom_b?.text }}</p><code>{{ sourceLabel(conflict.atom_b) }}</code></div>
              </div>
              <p class="quality-detail">{{ conflict.detail }}</p>
              <div class="quality-actions">
                <button v-if="conflict.status !== 'accepted'" type="button" class="secondary sm" :disabled="updatingConflicts[conflict.conflict_id]" @click="updateConflict(conflict, 'accepted')">{{ t('接受差异') }}</button>
                <button v-if="conflict.status !== 'resolved'" type="button" class="secondary sm" :disabled="updatingConflicts[conflict.conflict_id]" @click="updateConflict(conflict, 'resolved')">{{ t('标记已解决') }}</button>
                <button v-if="conflict.status !== 'open'" type="button" class="secondary sm" :disabled="updatingConflicts[conflict.conflict_id]" @click="updateConflict(conflict, 'open')">{{ t('重新打开') }}</button>
              </div>
            </article>
          </div>
          <UiState v-else kind="empty" :title="t('暂无冲突')" :message="t('当前规则集没有检测到矛盾规则')" />
        </section>

        <section class="quality-section">
          <h3>{{ t('合并候选') }}</h3>
          <div v-if="visibleCandidates.length" class="quality-list">
            <article v-for="candidate in visibleCandidates" :key="candidate.candidate_id" class="quality-card candidate">
              <header>
                <span class="quality-kind">{{ t('相似度') }} {{ Math.round((candidate.similarity || 0) * 100) }}%</span>
                <span class="quality-group">{{ candidate.group_key }}</span>
              </header>
              <div class="quality-pair">
                <div><small>{{ t('规则 A') }}</small><p>{{ candidate.atom_a?.text }}</p></div>
                <div><small>{{ t('规则 B') }}</small><p>{{ candidate.atom_b?.text }}</p></div>
              </div>
              <p class="quality-hint">{{ t('仅提示，不自动合并') }}</p>
              <div class="quality-actions">
                <button type="button" class="secondary sm" :disabled="mergingCandidates[candidate.candidate_id]" @click="mergeCandidate(candidate)">{{ mergingCandidates[candidate.candidate_id] ? t('合并中...') : t('生成合并建议') }}</button>
              </div>
              <div v-if="mergeResults[candidate.candidate_id]" class="merge-result">
                <p v-if="mergeResults[candidate.candidate_id].merged_text"><b>{{ t('合并建议') }}</b> {{ mergeResults[candidate.candidate_id].merged_text }}</p>
                <p v-else class="quality-detail">{{ t('不可合并（语义不同）') }}</p>
                <small v-if="mergeResults[candidate.candidate_id].rationale">{{ mergeResults[candidate.candidate_id].rationale }}</small>
              </div>
              <p v-if="mergeErrors[candidate.candidate_id]" class="quality-detail">{{ mergeErrors[candidate.candidate_id] }}</p>
            </article>
          </div>
          <UiState v-else kind="empty" :title="t('暂无合并候选')" :message="t('当前规则集没有高相似度规则对')" />
        </section>
      </template>
    </template>
  </div>
</template>

<script>
import { t } from '../i18n.js'
import { errorMessage } from '../api/errors.js'
import RuleCard from './RuleCard.vue'
import UiState from './UiState.vue'

export default {
  name: 'RuleMap',
  components: { RuleCard, UiState },
  props: {
    snapshotId: { type: String, required: true },
    repoName: { type: String, default: '' },
  },
  data() {
    return {
      map: null,
      loading: false,
      error: '',
      actionError: '',
      mode: 'api',
      selectedGroup: '',
      selectedInterface: '',
      search: '',
      typeFilter: '',
      kindFilter: '',
      surfaceFilter: '',
      sharedOnly: false,
      exporting: false,
      updatingConflicts: {}, mergingCandidates: {}, mergeResults: {}, mergeErrors: {},
      savingMap: false, savedDigest: '', synthesizingService: false, serviceSynthesis: null,
    }
  },
  computed: {
    summary() { return this.map?.summary || {} },
    serviceAll() { return this.map?.service_all || {} },
    serviceRules() { return this.serviceAll.rules || [] },
    interfaceSurface() { return this.map?.interface_surface || {} },
    interfaceSummary() { return this.interfaceSurface.summary || {} },
    surfaceSummary() { return this.mode === 'interface' ? this.interfaceSummary : this.summary },
    surfaceGroups() { return this.mode === 'interface' ? this.interfaceSurface.groups || [] : this.map?.groups || [] },
    surfaceRules() { return this.mode === 'interface' ? this.interfaceSurface.service?.rules || [] : this.map?.service?.rules || [] },
    activeGroup() { return this.surfaceGroups.find(group => group.group_key === this.selectedGroup) || null },
    groupInterfaces() { return this.activeGroup?.interfaces || [] },
    ruleTypes() { return [...new Set(this.surfaceRules.map(rule => rule.rule_type).filter(Boolean))].sort() },
    baseRules() {
      if (!this.selectedGroup) return this.surfaceRules
      return this.surfaceRules.filter(rule => (rule.groups || []).includes(this.selectedGroup))
    },
    visibleRules() { return this.baseRules.filter(rule => this.matchesRule(rule)) },
    integrationItems() { return this.map?.integrations?.items || [] },
    integrationKinds() { return this.map?.integrations?.by_kind || [] },
    visibleIntegrations() { return this.integrationItems.filter(item => this.matchesIntegration(item)) },
    qualityConflicts() { return this.map?.quality?.conflicts || [] },
    qualityCandidates() { return this.map?.quality?.merge_candidates || [] },
    visibleConflicts() { return this.qualityConflicts.filter(item => this.matchesQuality(item)) },
    visibleCandidates() { return this.qualityCandidates.filter(item => this.matchesQuality(item)) },
    qualityCount() { return (this.qualityConflicts.length || 0) + (this.qualityCandidates.length || 0) },
    hasRules() {
      return (this.summary.rule_count || 0) > 0
        || (this.interfaceSummary.rule_count || 0) > 0
        || (this.summary.integration_count || 0) > 0
        || (this.serviceAll.rule_count || 0) > 0
        || this.qualityCount > 0
    },
  },
  watch: {
    snapshotId() { this.load() },
  },
  mounted() { this.load() },
  methods: {
    t,
    async load() {
      if (!this.snapshotId) return
      const seq = (this._loadSeq || 0) + 1
      this._loadSeq = seq
      const snapshotId = this.snapshotId
      this.loading = true
      this.error = ''
      this.actionError = ''
      this.savedDigest = ''
      this.serviceSynthesis = null
      this.mergeResults = {}
      this.mergeErrors = {}
      this.selectedGroup = ''
      this.selectedInterface = ''
      try {
        const map = await this.$api.get('/api/rule-map', { snapshot_id: snapshotId })
        if (seq !== this._loadSeq || snapshotId !== this.snapshotId) return
        this.map = map
      } catch (err) {
        if (seq === this._loadSeq) this.error = errorMessage(err, this.t('加载规则地图失败'))
      } finally {
        if (seq === this._loadSeq) this.loading = false
      }
    },
    switchMode(mode) {
      if (this.mode === mode) return
      this.mode = mode
      this.selectedGroup = ''
      this.selectedInterface = ''
      this.typeFilter = ''
      this.sharedOnly = false
    },
    selectGroup(key) {
      this.selectedGroup = this.selectedGroup === key ? '' : key
      this.selectedInterface = ''
    },
    selectInterface(key) {
      this.selectedInterface = this.selectedInterface === key ? '' : key
    },
    matchesRule(rule) {
      if (this.typeFilter && rule.rule_type !== this.typeFilter) return false
      if (this.sharedOnly && rule.role !== 'shared') return false
      if (this.selectedInterface && !(rule.source_interfaces || []).includes(this.selectedInterface)) return false
      const query = this.search.trim().toLowerCase()
      if (!query) return true
      return [rule.text, rule.rule_type, rule.condition, rule.failure_mode,
        ...(rule.groups || []), ...(rule.source_interfaces || [])]
        .some(value => String(value || '').toLowerCase().includes(query))
    },
    matchesIntegration(item) {
      if (this.kindFilter && item.kind !== this.kindFilter) return false
      const query = this.search.trim().toLowerCase()
      if (!query) return true
      return [item.target, item.operation, item.input_or_key, item.result_usage,
        item.method, item.path, item.handler]
        .some(value => String(value || '').toLowerCase().includes(query))
    },
    matchesQuality(item) {
      if (this.surfaceFilter && item.surface !== this.surfaceFilter) return false
      const query = this.search.trim().toLowerCase()
      if (!query) return true
      return [item.kind, item.group_key, item.detail, item.atom_a?.text, item.atom_b?.text,
        item.atom_a?.source_interfaces?.join(' '), item.atom_b?.source_interfaces?.join(' ')]
        .some(value => String(value || '').toLowerCase().includes(query))
    },
    sourceLabel(rule) {
      const key = (rule?.source_interfaces || [])[0] || ''
      return key.startsWith('interface:') ? key.slice('interface:'.length) : key
    },
    conflictKindLabel(kind) {
      return {
        numeric_bound: this.t('数值边界'),
        negation: this.t('否定'),
        failure_mode: this.t('失败模式'),
        state_transition: this.t('状态迁移'),
      }[kind] || kind
    },
    conflictStatusLabel(status) {
      return {
        open: this.t('待确认'),
        accepted: this.t('已接受'),
        resolved: this.t('已解决'),
      }[status] || status
    },
    async synthesizeService() {
      if (this.synthesizingService) return
      this.synthesizingService = true
      this.actionError = ''
      try {
        this.serviceSynthesis = await this.$api.request('/api/rule-map/service/synthesize?surface=all', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repository_snapshot_id: this.snapshotId }),
        })
      } catch (err) {
        this.actionError = errorMessage(err, this.t('生成服务级规则失败'))
      } finally {
        this.synthesizingService = false
      }
    },
    async saveMap() {
      if (this.savingMap) return
      this.savingMap = true
      this.actionError = ''
      try {
        const data = await this.$api.request('/api/rule-map/snapshot', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repository_snapshot_id: this.snapshotId }),
        })
        this.savedDigest = data.digest || ''
      } catch (err) {
        this.actionError = errorMessage(err, this.t('保存规则集失败'))
      } finally {
        this.savingMap = false
      }
    },
    async mergeCandidate(candidate) {
      const id = candidate.candidate_id
      this.mergingCandidates = { ...this.mergingCandidates, [id]: true }
      this.mergeErrors = { ...this.mergeErrors, [id]: '' }
      try {
        const data = await this.$api.request(`/api/rule-map/merge-candidates/${encodeURIComponent(id)}/merge`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repository_snapshot_id: this.snapshotId }),
        })
        this.mergeResults = { ...this.mergeResults, [id]: data }
      } catch (err) {
        this.mergeErrors = {
          ...this.mergeErrors,
          [id]: errorMessage(err, this.t('合并失败')),
        }
      } finally {
        this.mergingCandidates = { ...this.mergingCandidates, [id]: false }
      }
    },
    async updateConflict(conflict, status) {
      this.updatingConflicts = { ...this.updatingConflicts, [conflict.conflict_id]: true }
      try {
        await this.$api.request(`/api/rule-map/conflicts/${encodeURIComponent(conflict.conflict_id)}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repository_snapshot_id: this.snapshotId, status }),
        })
        conflict.status = status
        this.map = { ...this.map }
      } catch (err) {
        this.actionError = errorMessage(err, this.t('更新冲突状态失败'))
      } finally {
        this.updatingConflicts = { ...this.updatingConflicts, [conflict.conflict_id]: false }
      }
    },
    kindLabel(kind) {
      if (['http', 'rpc', 'message'].includes(kind)) return this.t('HTTP / RPC / 消息')
      if (['database', 'cache', 'file'].includes(kind)) return this.t('数据库 / 缓存 / 文件')
      return this.t('外部 / 其他')
    },
    exportMap() {
      if (!this.map) return
      this.exporting = true
      try {
        const blob = new Blob([JSON.stringify(this.map, null, 2)], { type: 'application/json' })
        const url = URL.createObjectURL(blob)
        const link = document.createElement('a')
        link.href = url
        link.download = `rule-map-${this.snapshotId}.json`
        link.click()
        URL.revokeObjectURL(url)
      } finally {
        this.exporting = false
      }
    },
  },
}
</script>

<style scoped>
.rule-map { display: grid; gap: 14px; }
.rule-metrics { display: flex; flex-wrap: wrap; gap: 18px; }
.rule-metrics .metric { margin-bottom: 0; }
.rule-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 10px 0; border-top: 1px solid #eef0f4; border-bottom: 1px solid #eef0f4; }
.rule-tabs { display: flex; flex-wrap: wrap; gap: 4px; }
.rule-tabs button { border: 1px solid #dfe3ea; background: #fff; color: #4d5665; border-radius: 6px; padding: 6px 10px; font-size: 12px; cursor: pointer; }
.rule-tabs button.active { border-color: var(--ce-accent); color: var(--ce-primary-text); background: #fff0f2; }
.rule-search { flex: 1 1 180px; min-width: 160px; }
.rule-search input { width: 100%; border: 1px solid #dfe3ea; border-radius: 6px; padding: 6px 8px; font-size: 12px; }
.rule-select select { border: 1px solid #dfe3ea; border-radius: 6px; padding: 6px 8px; font-size: 12px; background: #fff; }
.rule-check { display: flex; align-items: center; gap: 5px; color: #4d5665; font-size: 12px; }
.rule-saved { color: #1f7a3d; font-size: 11px; }
.rule-columns { display: grid; grid-template-columns: 220px minmax(0, 1fr); gap: 16px; align-items: start; }
.rule-groups { display: grid; gap: 4px; border: 1px solid #eef0f4; border-radius: 8px; padding: 8px; background: #fafbfd; }
.rule-group { display: flex; align-items: center; justify-content: space-between; gap: 8px; border: 1px solid transparent; background: transparent; border-radius: 6px; padding: 7px 9px; cursor: pointer; color: #4d5665; font-size: 12px; text-align: left; }
.rule-group:hover { background: #f1f4f9; }
.rule-group.active { border-color: #e94560; background: #fff0f2; color: #c82d48; }
.rule-group small { color: var(--ce-muted); }
.rule-list { min-width: 0; display: grid; gap: 10px; }
.rule-list-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.rule-list-head h3 { margin: 0; font-size: 14px; color: #252b36; }
.rule-list-head p { margin: 3px 0 0; color: var(--ce-muted); font-size: 12px; }
.rule-list-head > span { color: var(--ce-muted); font-size: 12px; }
.rule-interfaces { display: flex; flex-wrap: wrap; gap: 6px; }
.rule-interface { display: flex; align-items: center; gap: 6px; border: 1px solid #dfe3ea; background: #fff; border-radius: 14px; padding: 3px 9px; cursor: pointer; font-size: 11px; color: #4d5665; }
.rule-interface.active { border-color: #e94560; color: #c82d48; background: #fff0f2; }
.rule-interface.clear { border-style: dashed; }
.rule-interface small { color: var(--ce-muted); }
.rule-cards { display: grid; gap: 8px; }
.integration-summary, .quality-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.integration-chip { border-radius: 12px; background: #eef1f6; color: #55637a; padding: 3px 9px; font-size: 11px; }
.integration-chip.cross { background: #fff0f2; color: #c82d48; }
.integration-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 10px; }
.integration-card { border: 1px solid #e2e5eb; border-radius: 8px; padding: 12px; background: #fff; display: grid; gap: 8px; }
.integration-card.cross_service { border-color: var(--ce-accent); background: #fff7f8; }
.integration-card header { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.integration-kind { font-size: 11px; text-transform: uppercase; background: #eef1f6; color: #55637a; border-radius: 3px; padding: 1px 5px; }
.integration-scope { font-size: 11px; color: #c82d48; }
.integration-target { margin-left: auto; font-size: 12px; color: #252b36; word-break: break-all; }
.integration-card dl { margin: 0; display: grid; gap: 3px; font-size: 12px; }
.integration-card dl div { display: flex; gap: 8px; }
.integration-card dt { color: var(--ce-muted); min-width: 62px; }
.integration-card dd { margin: 0; color: #4d5665; }
.integration-card footer { border-top: 1px dashed #e6e9ef; padding-top: 6px; display: flex; flex-wrap: wrap; gap: 6px; font-size: 11px; color: var(--ce-muted); }
.integration-card footer code { color: #4d5665; }
.quality-hint { color: var(--ce-muted); font-size: 12px; }
.service-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.service-synthesis { border: 1px dashed #dfe3ea; border-radius: 8px; padding: 10px; display: grid; gap: 8px; }
.service-synthesis h3 { margin: 0; font-size: 14px; color: #252b36; }
.quality-section { display: grid; gap: 8px; }
.quality-section h3 { margin: 4px 0 0; font-size: 14px; color: #252b36; }
.quality-list { display: grid; gap: 8px; }
.quality-card { border: 1px solid #e2e5eb; border-radius: 8px; padding: 12px; background: #fff; display: grid; gap: 8px; }
.quality-card.conflict { border-color: #d1435b; background: #fff7f8; }
.quality-card.candidate { border-color: #b0791f; background: #fffaf0; }
.quality-card header { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.quality-kind { font-size: 11px; background: #eef1f6; color: #55637a; border-radius: 3px; padding: 1px 6px; }
.quality-status { font-size: 11px; border-radius: 9px; padding: 1px 7px; background: #fff3e0; color: #8a5a00; }
.quality-status.status-accepted { background: #e6f4ea; color: #1f7a3d; }
.quality-status.status-resolved { background: #e8eefc; color: #2f4f9e; }
.quality-group { margin-left: auto; color: var(--ce-muted); font-size: 11px; }
.quality-pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.quality-pair div { border: 1px dashed #e6e9ef; border-radius: 6px; padding: 8px; display: grid; gap: 4px; }
.quality-pair small { color: var(--ce-muted); font-size: 11px; }
.quality-pair p { margin: 0; color: #252b36; font-size: 13px; line-height: 1.55; }
.quality-pair code { color: var(--ce-muted); font-size: 11px; word-break: break-all; }
.quality-detail { margin: 0; color: #8d2437; font-size: 12px; }
.quality-actions { display: flex; gap: 6px; flex-wrap: wrap; }
.merge-result { border: 1px dashed #dfe3ea; border-radius: 6px; padding: 8px; display: grid; gap: 4px; }
.merge-result p { margin: 0; font-size: 13px; color: #252b36; }
.merge-result small { color: var(--ce-muted); font-size: 11px; }
.rule-action-error { margin: 0 0 12px; padding: 9px 12px; border: 1px solid #efc4cb; border-radius: 6px; background: #fff4f5; color: #8d2437; font-size: 12px; overflow-wrap: anywhere; }
@media (max-width: 900px) {
  .rule-columns { grid-template-columns: minmax(0, 1fr); }
  .rule-groups { grid-auto-flow: column; grid-auto-columns: max-content; overflow-x: auto; }
}
</style>
