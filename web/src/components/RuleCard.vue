<template>
  <article class="rule-card" :class="[`rule-type-${typeClass}`, { shared: rule.role === 'shared' }]">
    <header class="rule-card-head">
      <span class="rule-type-badge">{{ t(rule.rule_type || 'business') }}</span>
      <span v-if="rule.role === 'shared'" class="rule-role shared">{{ t('共享') }}</span>
      <span v-else class="rule-role">{{ t('本地') }}</span>
      <span v-if="showGroups && rule.groups?.length" class="rule-groups">{{ rule.groups.join(' · ') }}</span>
    </header>
    <p class="rule-text">{{ rule.text }}</p>
    <dl v-if="rule.condition || rule.failure_mode" class="rule-facts">
      <div v-if="rule.condition"><dt>{{ t('条件') }}</dt><dd><code>{{ rule.condition }}</code></dd></div>
      <div v-if="rule.failure_mode"><dt>{{ t('失败模式') }}</dt><dd>{{ rule.failure_mode }}</dd></div>
    </dl>
    <details v-if="rule.evidence?.length" class="rule-evidence">
      <summary>{{ t('证据与来源（{count}）', { count: rule.evidence.length }) }}</summary>
      <div v-for="(item, index) in rule.evidence" :key="index" class="rule-evidence-row">
        <div>
          <code v-if="item.surface === 'interface'">{{ item.name }}<template v-if="item.method"> · {{ item.method }}</template></code>
          <code v-else>{{ item.method }} {{ item.path }}</code>
          <span class="rule-handler">{{ item.handler || item.module }}</span>
        </div>
        <small>
          {{ item.file }}:{{ item.line }}
          <template v-if="item.lines?.length"> · {{ t('源码行') }} {{ item.lines.join(', ') }}</template>
        </small>
      </div>
    </details>
  </article>
</template>

<script>
import { t } from '../i18n.js'

export default {
  name: 'RuleCard',
  props: {
    rule: { type: Object, required: true },
    showGroups: { type: Boolean, default: false },
  },
  methods: { t },
  computed: {
    typeClass() {
      const value = String(this.rule.rule_type || 'business').toLowerCase()
      return ['validation', 'authorization', 'workflow', 'calculation', 'transformation',
        'consistency', 'contract'].includes(value) ? value : 'business'
    },
  },
}
</script>

<style scoped>
.rule-card { border: 1px solid #e2e5eb; border-radius: 8px; padding: 12px 14px; background: #fff; }
.rule-card.shared { border-color: #b9d1f5; background: #fbfdff; }
.rule-type-validation .rule-type-badge { background: #eef4fd; color: #1f5fb8; }
.rule-type-authorization .rule-type-badge { background: #fdecef; color: #b8324a; }
.rule-type-workflow .rule-type-badge { background: #f1eefb; color: #5b3fb5; }
.rule-type-calculation .rule-type-badge { background: #e8f7ed; color: #23764a; }
.rule-type-transformation .rule-type-badge { background: #fdf2e9; color: #8a5a00; }
.rule-type-consistency .rule-type-badge { background: #fff1e6; color: #8a4b12; }
.rule-type-contract .rule-type-badge { background: #e6f6f8; color: #126b78; }
.rule-card-head { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
.rule-type-badge { padding: 1px 7px; border-radius: 10px; background: #eef1f6; color: #55637a; font-size: 11px; }
.rule-role { font-size: 11px; color: var(--ce-muted); }
.rule-role.shared { color: #1f5fb8; font-weight: 600; }
.rule-groups { margin-left: auto; color: var(--ce-muted); font-size: 11px; }
.rule-text { margin: 0 0 8px; color: #252b36; font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; }
.rule-facts { margin: 0 0 8px; display: grid; gap: 4px; font-size: 12px; }
.rule-facts div { display: flex; gap: 8px; }
.rule-facts dt { color: var(--ce-muted); min-width: 56px; }
.rule-facts dd { margin: 0; color: #4d5665; }
.rule-facts code { background: #f4f6fa; padding: 1px 4px; border-radius: 3px; }
.rule-evidence { border-top: 1px dashed #e6e9ef; padding-top: 8px; }
.rule-evidence summary { cursor: pointer; color: #1f5fb8; font-size: 12px; }
.rule-evidence-row { display: flex; flex-direction: column; gap: 2px; padding: 6px 0 0 10px; }
.rule-evidence-row code { font-size: 12px; color: #252b36; overflow-wrap: anywhere; }
.rule-handler { margin-left: 8px; color: var(--ce-muted); font-size: 11px; overflow-wrap: anywhere; min-width: 0; }
.rule-evidence-row small { color: var(--ce-muted); font-size: 11px; }
</style>
