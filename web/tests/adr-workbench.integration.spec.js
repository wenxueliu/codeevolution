import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import Knowledge from '../src/pages/Knowledge.vue'

const BACKTEST = {
  status: 'ready', verdict: 'partial', confidence: 0.66,
  reasons: ['代码里仍保留旧的 Node 网关入口', 'Rust 网关已经承接主流量'],
  evidence: [{ path: 'src/gateway/main.rs', line: 12, note: 'Rust 网关启动入口' }],
  recommendation: '删除旧 Node 网关入口后再把状态改为 accepted。',
  error_message: '', duration_ms: 840, created_at: '2026-11-25T00:00:00Z',
}

function draftFixture(overrides = {}) {
  return {
    id: 'd1', title: '测试 ADR', slug: 'test-adr', status: 'proposed',
    review_status: 'pending', rating: null, review_comment: '', reviewed_at: null,
    markdown: '# 测试 ADR\n', exported_path: '', created_at: '2026-11-25T00:00:00Z',
    source_kind: 'text', source_ref: 'abc', backtest: { verdict: 'partial', confidence: 0.66, status: 'ready' },
    ...overrides,
  }
}

const GENERATION = {
  id: 'g1', status: 'succeeded', stage: 'draft_ready', progress: 100,
  source_kind: 'text', source_ref: 'abc', source_payload: { text: { text: '决定' } },
  source_digest: 'sha256:s', prompt_id: '', prompt_version: 0, prompt_digest: 'sha256:p',
  prompt_text: 'text {{text}}', prompt_rendered: 'text 决定', model: 'fake-model',
  raw_response: '{"is_decision": true}', parsed: { is_decision: true }, error_message: '',
  skip_reason: '', draft_id: 'd1', duration_ms: 12, created_at: '2026-11-25T00:00:00Z',
}

function commitItems() {
  return [
    {
      sha: 'sha-feat', subject: 'feat: add payment gateway', author: 'alice',
      committed_at: '2026-11-20T10:00:00Z', files: ['src/gateway.rs', 'src/router.rs'],
      rule_candidate: true, ai_candidate: true, candidate: true, skip_reason: '',
      change_type: 'feature', scanned: true, stage: 'pending',
      generation_id: '', generation_status: '', generation_stage: '', generation_progress: 0,
      draft_id: '', draft_title: '', draft_status: '', review_status: '', rating: null, exported_path: '',
      backtest: null,
    },
    {
      sha: 'sha-docs', subject: 'docs: update readme', author: 'bob',
      committed_at: '2026-11-19T10:00:00Z', files: ['README.md'],
      rule_candidate: false, ai_candidate: false, candidate: false,
      skip_reason: '仅修改文档、测试或 lockfile', change_type: 'docs', scanned: true, stage: 'skipped',
      generation_id: '', generation_status: '', generation_stage: '', generation_progress: 0,
      draft_id: '', draft_title: '', draft_status: '', review_status: '', rating: null, exported_path: '',
      backtest: null,
    },
    {
      sha: 'sha-pending', subject: 'chore: wire config', author: 'carol',
      committed_at: '2026-11-18T10:00:00Z', files: ['config/app.yaml'],
      rule_candidate: true, ai_candidate: null, candidate: true, skip_reason: '',
      change_type: '', scanned: false, stage: 'pending',
      generation_id: '', generation_status: '', generation_stage: '', generation_progress: 0,
      draft_id: '', draft_title: '', draft_status: '', review_status: '', rating: null, exported_path: '',
      backtest: null,
    },
    {
      sha: 'sha-generated', subject: 'feat: add retry budget', author: 'dave',
      committed_at: '2026-11-17T10:00:00Z', files: ['src/retry.rs'],
      rule_candidate: true, ai_candidate: true, candidate: true, skip_reason: '',
      change_type: 'feature', scanned: true, stage: 'generated',
      generation_id: 'g1', generation_status: 'succeeded', generation_stage: 'draft_ready',
      generation_progress: 100, draft_id: 'd1', draft_title: '测试 ADR', draft_status: 'proposed',
      review_status: 'pending', rating: null, exported_path: '',
      backtest: null,
    },
  ]
}

const COMMIT_COUNTS = {
  pending: 2, queued: 0, generating: 0, generated: 1, backtested: 0,
  approved: 0, rejected: 0, exported: 0, skipped: 1, failed: 0,
}

const COMMIT_PROGRESS = { total: 4, processed: 1, active: 0, percent: 25 }

const AGENT_SETTINGS = {
  runner: 'dsh', command: '', timeout_seconds: 600, idle_timeout_seconds: 180,
  max_concurrency: 2, fallback_to_prompt: true, write_report: true,
  available_runners: { dsh: true, claude: false, codex: false, custom: true },
  cli: 'codeevolution',
}

function agentRunFixture(overrides = {}) {
  return {
    id: 'run-1', draft_id: 'd1', status: 'queued', mode: 'agent', runner: 'dsh',
    error_message: '', duration_ms: 0, report_path: '',
    started_at: '2026-11-25T03:00:00Z', finished_at: '', cancel_requested: false,
    ...overrides,
  }
}

function mountKnowledge() {
  const posted = []
  let drafts = [draftFixture()]
  let template = {
    member_id: 'member-1', template: null,
    default_template: '# {{title}}\n\n## Context\n\n{{context}}\n',
    template_digest: 'sha256:default', template_version: 0,
  }
  const agent = {
    settings: { ...AGENT_SETTINGS },
    run: null,
    pollResponses: [],
  }
  // What the server still reports as queued/running when the workbench opens
  // again (a reload, another tab, or the CLI started the work).
  const resume = { generations: [], runs: [] }
  const commitState = { active: 0 }
  // Batch backtest polls: each GET consumes one queued response.
  const batchBacktest = { id: 'batch-bt-1', pollResponses: [], current: null }

  const commitListing = () => ({
    member_id: 'member-1', repo: '/repo', total: 4, total_all: 4, offset: 0, limit: 50,
    returned: 4, has_more: false, scanned: 2, stage: '',
    counts: { ...COMMIT_COUNTS },
    progress: { ...COMMIT_PROGRESS, active: commitState.active },
    items: commitItems(),
  })

  const api = {
    get: vi.fn(async (path, query = {}) => {
      if (path === '/api/knowledge') {
        return { adr: { available: false, records: [], violations: [] } }
      }
      if (path === '/api/adr/prompts') {
        return {
          member_id: 'member-1',
          kinds: [
            { source_kind: 'commit', prompt: null, default_prompt: 'commit {{diff}}', prompt_digest: 'sha256:a' },
            { source_kind: 'file', prompt: null, default_prompt: 'file {{content}}', prompt_digest: 'sha256:b' },
            { source_kind: 'text', prompt: null, default_prompt: 'text {{text}}', prompt_digest: 'sha256:c' },
            { source_kind: 'triage', prompt: null, default_prompt: 'triage {{commits}}', prompt_digest: 'sha256:d' },
            { source_kind: 'backtest', prompt: null, default_prompt: 'backtest {{adr}}', prompt_digest: 'sha256:e' },
          ],
        }
      }
      if (path === '/api/adr/commits') {
        const listing = commitListing()
        const stage = query.stage || ''
        const items = stage ? listing.items.filter(item => item.stage === stage) : listing.items
        const offset = Number(query.offset || 0)
        const limit = Number(query.limit || 50)
        return {
          ...listing,
          stage,
          total: items.length,
          total_all: listing.items.length,
          offset,
          limit,
          returned: items.slice(offset, offset + limit).length,
          items: items.slice(offset, offset + limit),
        }
      }
      if (path === '/api/adr/template') return template
      if (path === '/api/adr/drafts') return { drafts }
      if (path === '/api/adr/generations') return { generations: resume.generations }
      if (path === '/api/adr/backtest-runs') return { items: resume.runs, limit: 50, offset: 0 }
      if (path === '/api/adr/batches/batch-1') {
        return {
          batch_id: 'batch-1',
          counts: { queued: 1, running: 1, succeeded: 1, skipped: 0, failed: 0 },
          progress: {
            total: 3, completed: 1, finished: 2, failed: 0, skipped: 0,
            running: 1, queued: 1, percent: 67,
          },
          generations: [
            { id: 'batch-gen-0', status: 'running', source_kind: 'commit', source_ref: 'sha-feat' },
            { id: 'batch-gen-1', status: 'queued', source_kind: 'commit', source_ref: 'sha-pending' },
            { id: 'batch-gen-2', status: 'succeeded', source_kind: 'commit', source_ref: 'sha-generated' },
          ],
        }
      }
      if (path === '/api/adr/drafts/d1') {
        return { draft: drafts[0], generation: GENERATION, backtest: BACKTEST }
      }
      if (path === '/api/adr/generations/g1') {
        return { generation: { ...GENERATION, status: 'running', stage: 'calling_model', progress: 40 } }
      }
      if (path === '/api/adr/generations/g2') {
        return { generation: GENERATION, draft: drafts[0] }
      }
      if (path === '/api/adr/agent-settings') return agent.settings
      if (path === `/api/adr/backtest-runs/batches/${batchBacktest.id}`) {
        const step = batchBacktest.pollResponses.shift()
        if (step) batchBacktest.current = step
        return batchBacktest.current || {
          batch_id: batchBacktest.id, counts: {},
          progress: { total: 0, finished: 0, percent: 100 }, items: [],
        }
      }
      if (path.startsWith('/api/adr/backtest-runs/')) {
        const step = agent.pollResponses.shift() || {}
        return {
          run: { ...(agent.run || agentRunFixture()), ...(step.run || {}) },
          backtest: step.backtest ?? null,
          draft: drafts[0],
          log: step.log || '',
        }
      }
      return { rules: [] }
    }),
    request: vi.fn(async (path, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null
      posted.push({ path, body, method: options.method || 'GET' })
      if (path === '/api/adr/backtest-runs/batch') {
        const runs = (body?.draft_ids || []).map((draftId, index) => ({
          id: `btrun-${index}`, draft_id: draftId, status: 'queued',
          mode: 'agent', batch_id: batchBacktest.id,
        }))
        return { batch_id: batchBacktest.id, runs, skipped: [] }
      }
      if (path.startsWith('/api/adr/backtest-runs/btrun-') && path.endsWith('/cancel')) {
        return { run: { id: path.split('/')[4], status: 'cancelled', error_message: '已取消' } }
      }
      if (path === '/api/adr/backtest-runs') {
        if (!agent.run || !['queued', 'running', 'validating'].includes(agent.run.status)) {
          agent.run = agentRunFixture({ draft_id: body?.draft_id || 'd1', mode: body?.mode || 'agent' })
        }
        return { run: agent.run }
      }
      if (path === `/api/adr/backtest-runs/${agent.run?.id || 'run-1'}/cancel`) {
        agent.run = { ...(agent.run || agentRunFixture()), status: 'cancelled', error_message: '已取消', cancel_requested: true }
        return { run: agent.run }
      }
      if (path === '/api/adr/agent-settings') {
        agent.settings = { ...agent.settings, ...body }
        return agent.settings
      }
      if (path === '/api/adr/generations') {
        return { generation: { id: 'g2', status: 'running', stage: 'calling_model', progress: 10, source_kind: body?.source?.kind } }
      }
      if (path === '/api/adr/generations/batch') {
        const generations = (body?.commits || []).map((sha, index) => ({
          id: `batch-gen-${index}`, status: 'queued', source_kind: 'commit', source_ref: sha,
        }))
        return { batch_id: 'batch-1', total: generations.length, generations }
      }
      if (path === '/api/adr/drafts/d1/review') {
        const status = body?.action === 'approve' ? 'accepted' : 'rejected'
        const reviewStatus = body?.action === 'approve' ? 'approved' : 'rejected'
        drafts[0] = {
          ...drafts[0], status, review_status: reviewStatus,
          rating: body?.rating ?? drafts[0].rating,
          review_comment: body?.comment || '',
          reviewed_at: '2026-11-25T01:00:00Z',
          markdown: '# 测试 ADR\n\nstatus: ' + status + '\n',
        }
        return { draft: drafts[0], backtest: BACKTEST }
      }
      if (path === '/api/adr/drafts/d1/backtest') {
        drafts[0] = { ...drafts[0], backtest: { verdict: 'partial', confidence: 0.66, status: 'ready' } }
        return { backtest: BACKTEST }
      }
      if (path === '/api/adr/drafts/d1') {
        const revision = (drafts[0].revision || 1) + 1
        const revisions = [
          {
            id: `rev-${revision}`, revision, markdown: body?.markdown || '',
            title: body?.title || drafts[0].title, editor: body?.editor || '',
            note: body?.note || '', created_at: '2026-11-25T02:00:00Z',
          },
          ...(drafts[0].revisions || []),
        ]
        drafts[0] = {
          ...drafts[0], revision, markdown: body?.markdown || drafts[0].markdown,
          title: body?.title || drafts[0].title, editor: body?.editor || '',
          status: 'proposed', review_status: 'pending', rating: null,
          review_comment: '', reviewed_at: null, reviewer: '', revisions,
        }
        return { draft: drafts[0], revisions, backtest: null }
      }
      if (path === '/api/adr/drafts/d1/export') {
        drafts[0] = { ...drafts[0], exported_path: 'docs/adr/0001-test-adr.md' }
        return { relative_path: 'docs/adr/0001-test-adr.md', path: '/repo/docs/adr/0001-test-adr.md' }
      }
      if (path === '/api/adr/template') {
        template = {
          ...template,
          template: {
            id: 't1', version: 1, template_text: body?.template_text || '',
            template_digest: 'sha256:custom',
          },
          template_digest: 'sha256:custom', template_version: 1,
        }
        return template
      }
      return {}
    }),
    delete: vi.fn(async () => ({ deleted: true })),
  }

  const wrapper = mount(Knowledge, {
    props: { repoName: 'shop' },
    global: {
      mocks: {
        $api: api,
        $route: { query: { snapshot_id: 'snapshot-1' } },
        $runAsync: async (task) => task(),
      },
    },
  })
  return { wrapper, api, posted, agent, resume, commitState, batchBacktest, drafts: () => drafts }
}

async function openWorkbench() {
  const context = mountKnowledge()
  await flushPromises()
  context.wrapper.vm.activeSection = 'adr'
  await flushPromises()
  return context
}

describe('ADR workbench integration', () => {
  it('renders the commit table and batch generates selected candidates', async () => {
    const { wrapper, posted } = await openWorkbench()

    expect(wrapper.find('[data-testid="adr-commit-table"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('feat: add payment gateway')
    expect(wrapper.vm.adrCommitFilterCandidates).toBe(true)
    expect(wrapper.vm.adrCommitCandidateCount).toBe(3)

    // The default filter hides skipped commits; turn it off to inspect them.
    await wrapper.find('[data-testid="adr-commit-filter"]').setValue(false)
    await flushPromises()

    const skipped = wrapper.find('[data-testid="adr-commit-select-sha-docs"]')
    expect(skipped.exists()).toBe(true)
    expect(skipped.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('仅修改文档、测试或 lockfile')
    expect(wrapper.text()).toContain('待 AI 分诊')

    const candidate = wrapper.find('[data-testid="adr-commit-select-sha-feat"]')
    expect(candidate.attributes('disabled')).toBeUndefined()
    await candidate.setValue(true)
    await wrapper.find('[data-testid="adr-batch-generate"]').trigger('click')
    await flushPromises()

    const batch = posted.find(item => item.path === '/api/adr/generations/batch')
    expect(batch).toBeTruthy()
    expect(batch.body).toMatchObject({ snapshot_id: 'snapshot-1', commits: ['sha-feat'] })
    wrapper.unmount()
  })

  it('renders lifecycle progress and filters commits by stage server-side', async () => {
    const { wrapper, api } = await openWorkbench()

    // Whole-history progress is visible and independent from the current page.
    const progress = wrapper.find('[data-testid="adr-commit-progress"]')
    expect(progress.exists()).toBe(true)
    expect(progress.text()).toContain('ADR 提取进展')
    expect(progress.text()).toContain('已处理 1/4（25%）')
    expect(wrapper.vm.adrCommitsTotalAll).toBe(4)
    expect(wrapper.vm.adrCommits.every(item => typeof item.stage === 'string')).toBe(true)
    expect(wrapper.vm.adrCommitStageText({ stage: 'generating', generation_progress: 40 })).toBe('生成中 40%')
    expect(wrapper.find('[data-testid="adr-commit-stage-sha-generated"]').text()).toContain('待校验')

    // The 待校验 chip asks the server for that stage only.
    await wrapper.find('[data-testid="adr-stage-filter-generated"]').trigger('click')
    await flushPromises()

    const commitCalls = api.get.mock.calls.filter(([path]) => path === '/api/adr/commits')
    expect(commitCalls.at(-1)[1]).toMatchObject({ snapshot_id: 'snapshot-1', stage: 'generated' })
    expect(wrapper.vm.adrStageFilter).toBe('generated')
    expect(wrapper.find('[data-testid="adr-commit-row-sha-generated"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="adr-commit-stage-sha-generated"]').text()).toContain('待校验')
    expect(wrapper.find('[data-testid="adr-commit-row-sha-feat"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="adr-commit-row-sha-docs"]').exists()).toBe(false)

    // Selecting 全部 clears the filter and requests the unfiltered list again.
    await wrapper.find('[data-testid="adr-stage-filter-all"]').trigger('click')
    await flushPromises()
    expect(wrapper.vm.adrStageFilter).toBe('')
    expect(wrapper.find('[data-testid="adr-commit-row-sha-feat"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('pages through every commit while progress stays global', async () => {
    const { wrapper, api } = await openWorkbench()

    wrapper.vm.adrCommitPageSize = 2
    await wrapper.vm.resetAdrCommitPaging()
    await flushPromises()

    expect(wrapper.vm.adrCommitPage).toBe(1)
    expect(wrapper.vm.adrCommitPageCount).toBe(2)
    expect(wrapper.find('[data-testid="adr-commit-pager"]').text()).toContain('第 1 / 2 页')
    expect(wrapper.find('[data-testid="adr-commit-row-sha-feat"]').exists()).toBe(true)

    await wrapper.find('[data-testid="adr-commit-next"]').trigger('click')
    await flushPromises()

    expect(wrapper.vm.adrCommitPage).toBe(2)
    expect(wrapper.find('[data-testid="adr-commit-row-sha-feat"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="adr-commit-row-sha-pending"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="adr-commit-progress"]').text()).toContain('已处理 1/4（25%）')
    const calls = api.get.mock.calls.filter(([path]) => path === '/api/adr/commits')
    expect(calls.at(-1)[1]).toMatchObject({ snapshot_id: 'snapshot-1', offset: 2, limit: 2 })

    // Changing the page size rewinds to the first page with the new size.
    await wrapper.find('[data-testid="adr-commit-page-size"]').setValue('100')
    await flushPromises()
    expect(wrapper.vm.adrCommitPageSize).toBe(100)
    expect(wrapper.vm.adrCommitPage).toBe(1)
    expect(wrapper.vm.adrCommitPageCount).toBe(1)
    wrapper.unmount()
  })

  it('shows how many selected commits finished executing', async () => {
    const { wrapper } = await openWorkbench()
    wrapper.vm.adrBatchId = 'batch-1'
    wrapper.vm.adrBatch = {
      batch_id: 'batch-1',
      counts: { queued: 0, running: 1, succeeded: 2, skipped: 0, failed: 0 },
      progress: {
        total: 3, completed: 2, failed: 0, skipped: 0,
        running: 1, queued: 0, percent: 67,
      },
    }
    await flushPromises()

    const progress = wrapper.find('[data-testid="adr-batch-progress"]')
    expect(progress.exists()).toBe(true)
    expect(progress.text()).toContain('批量生成进度（已选 3 个提交）')
    expect(progress.text()).toContain('已完成 2/3（67%）')
    expect(wrapper.vm.adrBatchProgress).toMatchObject({ total: 3, completed: 2, percent: 67 })
    wrapper.unmount()
  })

  it('keeps row actions aligned with the commit stage', async () => {
    const { wrapper } = await openWorkbench()

    // pending → 生成 enabled; 回测 stays clickable so the click can explain
    // that a draft must be generated first (no silent dead button).
    expect(wrapper.find('[data-testid="adr-commit-generate-sha-feat"]').attributes('disabled')).toBeUndefined()
    const pendingBacktest = wrapper.find('[data-testid="adr-commit-backtest-sha-feat"]')
    expect(pendingBacktest.attributes('disabled')).toBeUndefined()
    expect(pendingBacktest.attributes('title')).toContain('需先生成 ADR 草稿')

    // generated → 回测 enabled, 生成 disabled.
    expect(wrapper.find('[data-testid="adr-commit-generate-sha-generated"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="adr-commit-backtest-sha-generated"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-testid="adr-commit-review-sha-generated"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="adr-commit-export-sha-generated"]').attributes('disabled')).toBeDefined()

    // 查看/编辑/删除 only appear on rows that already own a draft.
    expect(wrapper.find('[data-testid="adr-commit-view-sha-generated"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="adr-commit-edit-sha-generated"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-testid="adr-commit-delete-sha-generated"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="adr-commit-edit-sha-feat"]').exists()).toBe(false)

    // Untriaged rule candidates are labelled as such instead of "AI verdict".
    expect(wrapper.find('[data-testid="adr-commit-row-sha-feat"]').text()).toContain('候选')
    expect(wrapper.find('[data-testid="adr-commit-row-sha-pending"]').text()).toContain('规则候选')
    expect(wrapper.find('[data-testid="adr-commit-row-sha-pending"]').text()).toContain('待 AI 分诊')
    wrapper.unmount()
  })

  it('answers a backtest click with guidance when the commit has no draft', async () => {
    const { wrapper, api } = await openWorkbench()

    await wrapper.find('[data-testid="adr-commit-backtest-sha-feat"]').trigger('click')
    await flushPromises()

    expect(api.request.mock.calls.filter(([path]) => String(path).includes('/backtest'))).toHaveLength(0)
    const notice = wrapper.find('[data-testid="adr-commit-backtest-notice"]')
    expect(notice.exists()).toBe(true)
    expect(notice.text()).toContain('请先在操作列点击「生成」')
    wrapper.unmount()
  })

  it('starts an agent run, polls progress and shows the verdict without reloading', async () => {
    const { wrapper, posted, agent } = await openWorkbench()

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      await wrapper.find('[data-testid="adr-commit-backtest-sha-generated"]').trigger('click')
      await flushPromises()

      const create = posted.find(item => item.path === '/api/adr/backtest-runs')
      expect(create).toBeTruthy()
      expect(create.method).toBe('POST')
      expect(create.body).toMatchObject({ draft_id: 'd1', mode: 'agent' })
      const rowButton = wrapper.find('[data-testid="adr-commit-backtest-sha-generated"]')
      expect(rowButton.text()).toContain('回测中...')
      expect(rowButton.attributes('disabled')).toBeDefined()
      const notice = wrapper.find('[data-testid="adr-commit-backtest-notice"]')
      expect(notice.text()).toContain('Agent 回测中')
      expect(notice.find('[data-testid="adr-agent-cancel"]').exists()).toBe(true)

      // First poll: the run is running and returns a log tail.
      agent.pollResponses.push({ run: { status: 'running' }, log: 'agent: reading src/gateway/main.rs\n' })
      await vi.advanceTimersByTimeAsync(1500)
      await flushPromises()
      expect(wrapper.find('[data-testid="adr-commit-backtest-notice"]').text()).toContain('Agent 回测中')

      await wrapper.find('[data-testid="adr-agent-log-toggle"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="adr-agent-log"]').text()).toContain('reading src/gateway/main.rs')

      // Second poll: the run succeeds and carries the canonical backtest.
      agent.pollResponses.push({ run: { status: 'succeeded' }, backtest: BACKTEST, log: 'done\n' })
      await vi.advanceTimersByTimeAsync(1500)
      await flushPromises()

      const finished = wrapper.find('[data-testid="adr-commit-backtest-notice"]')
      expect(finished.classes()).toContain('success')
      expect(finished.text()).toContain('回测完成：部分一致 · 置信度 66%')
      expect(wrapper.find('[data-testid="adr-commit-backtest-sha-generated"]').text()).toBe('回测')
      expect(wrapper.vm.adrAgentRun).toBeNull()
    } finally {
      vi.useRealTimers()
      wrapper.unmount()
    }
  })

  it('surfaces a failed agent run and offers the prompt fallback', async () => {
    const { wrapper, posted, agent } = await openWorkbench()

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      await wrapper.find('[data-testid="adr-commit-backtest-sha-generated"]').trigger('click')
      await flushPromises()
      agent.pollResponses.push({
        run: { status: 'failed', error_message: 'Agent 退出码 1' },
        log: 'boom\n',
      })
      await vi.advanceTimersByTimeAsync(1500)
      await flushPromises()

      const notice = wrapper.find('[data-testid="adr-commit-backtest-notice"]')
      expect(notice.classes()).toContain('error')
      expect(notice.text()).toContain('回测失败')
      expect(notice.text()).toContain('Agent 退出码 1')
      expect(notice.find('[data-testid="adr-agent-log-toggle"]').exists()).toBe(true)
      const fallback = notice.find('[data-testid="adr-agent-fallback"]')
      expect(fallback.exists()).toBe(true)
      expect(fallback.text()).toContain('改用提示词回测')

      await fallback.trigger('click')
      await flushPromises()
      expect(posted.some(item => item.path === '/api/adr/drafts/d1/backtest' && item.method === 'POST')).toBe(true)
    } finally {
      vi.useRealTimers()
      wrapper.unmount()
    }
  })

  it('cancels an agent run and shows a cancelled notice', async () => {
    const { wrapper, posted } = await openWorkbench()

    await wrapper.find('[data-testid="adr-commit-backtest-sha-generated"]').trigger('click')
    await flushPromises()

    const cancel = wrapper.find('[data-testid="adr-agent-cancel"]')
    expect(cancel.exists()).toBe(true)
    expect(cancel.text()).toContain('取消回测')
    await cancel.trigger('click')
    await flushPromises()

    const cancelCall = posted.find(item => item.path === '/api/adr/backtest-runs/run-1/cancel')
    expect(cancelCall).toBeTruthy()
    expect(cancelCall.method).toBe('POST')
    const notice = wrapper.find('[data-testid="adr-commit-backtest-notice"]')
    expect(notice.classes()).toContain('error')
    expect(notice.text()).toContain('回测已取消')
    expect(wrapper.find('[data-testid="adr-commit-backtest-sha-generated"]').text()).toBe('回测')
    wrapper.unmount()
  })

  it('starts agent runs from the draft row and the detail rail', async () => {
    const { wrapper, posted } = await openWorkbench()

    await wrapper.find('[data-testid="adr-draft-backtest-d1"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-draft-backtest-notice"]').text()).toContain('Agent 回测中')

    // Cancel so the next draft may start its own run.
    await wrapper.find('[data-testid="adr-agent-cancel"]').trigger('click')
    await flushPromises()
    await wrapper.vm.openAdrDraft({ id: 'd1' })
    await flushPromises()
    await wrapper.find('[data-testid="adr-detail-backtest-run"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="adr-detail-backtest-notice"]').text()).toContain('Agent 回测中')
    expect(wrapper.find('[data-testid="adr-detail-backtest-run"]').text()).toContain('回测中...')
    expect(posted.filter(item => item.path === '/api/adr/backtest-runs')).toHaveLength(2)
    wrapper.unmount()
  })

  it('saves the agent backtest settings with PUT', async () => {
    const { wrapper, posted, agent } = await openWorkbench()

    expect(wrapper.find('[data-testid="adr-agent-settings"]').exists()).toBe(true)
    expect(wrapper.vm.adrAgentSettingsForm.runner).toBe('dsh')
    expect(wrapper.vm.adrAgentRunnerOptions.find(option => option.value === 'dsh').label).toContain('可用')

    await wrapper.find('[data-testid="adr-agent-runner"]').setValue('custom')
    await flushPromises()
    await wrapper.find('[data-testid="adr-agent-command"]').setValue('my-agent --task {task_file}')
    await wrapper.find('[data-testid="adr-agent-timeout"]').setValue('900')
    await wrapper.find('[data-testid="adr-agent-fallback-to-prompt"]').setValue(false)
    await wrapper.find('[data-testid="adr-agent-write-report"]').setValue(false)
    await wrapper.find('[data-testid="adr-agent-native-tools"]').setValue(false)
    await wrapper.find('[data-testid="adr-agent-save"]').trigger('click')
    await flushPromises()

    const saved = posted.find(item => item.path === '/api/adr/agent-settings')
    expect(saved).toBeTruthy()
    expect(saved.method).toBe('PUT')
    expect(saved.body).toMatchObject({
      runner: 'custom',
      command: 'my-agent --task {task_file}',
      timeout_seconds: 900,
      fallback_to_prompt: false,
      write_report: false,
      native_tools: false,
    })
    expect(agent.settings.runner).toBe('custom')
    expect(wrapper.find('[data-testid="adr-agent-settings-notice"]').text()).toContain('已保存回测 Agent 设置')
    wrapper.unmount()
  })

  it('shows the generation skip reason on a skipped commit row', async () => {
    const { wrapper } = await openWorkbench()
    const reason = '单纯的功能扩展，未涉及架构层面的改变'

    wrapper.vm.adrCommits = wrapper.vm.adrCommits.map(item => (
      item.sha === 'sha-generated'
        ? {
            ...item, stage: 'skipped', generation_status: 'skipped',
            generation_stage: 'not_a_decision', generation_skip_reason: reason,
            draft_id: '', draft_title: '', review_status: '',
          }
        : item
    ))
    await flushPromises()

    const row = wrapper.find('[data-testid="adr-commit-row-sha-generated"]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain(reason)
    expect(row.text()).not.toContain('待 AI 分诊')
    expect(wrapper.find('[data-testid="adr-commit-stage-sha-generated"]').text()).toContain('跳过')
    wrapper.unmount()
  })

  it('edits and deletes a commit draft from the row actions', async () => {
    const { wrapper, api } = await openWorkbench()

    await wrapper.find('[data-testid="adr-commit-edit-sha-generated"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-detail"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="adr-editor"]').exists()).toBe(true)

    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    await wrapper.find('[data-testid="adr-commit-delete-sha-generated"]').trigger('click')
    await flushPromises()
    expect(api.delete).toHaveBeenCalledWith('/api/adr/drafts/d1')
    expect(wrapper.find('[data-testid="adr-detail"]').exists()).toBe(false)
    confirm.mockRestore()
    wrapper.unmount()
  })

  it('shows the backtest verdict and confidence inline in both tables', async () => {
    const { wrapper } = await openWorkbench()

    // The commit table carries the two columns instead of hiding the result in a notice.
    const commitHeaders = wrapper.find('[data-testid="adr-commit-table"] thead').text()
    expect(commitHeaders).toContain('回测结论')
    expect(commitHeaders).toContain('置信度')

    // Rows without a backtest stay explicit rather than ambiguous.
    expect(wrapper.find('[data-testid="adr-commit-backtest-verdict-sha-feat"]').text()).toBe('-')
    expect(wrapper.find('[data-testid="adr-commit-backtest-confidence-sha-feat"]').text()).toBe('-')

    const generated = wrapper.vm.adrCommits.find(item => item.sha === 'sha-generated')
    generated.backtest = { verdict: 'partial', confidence: 0.66, status: 'ready' }
    await flushPromises()

    expect(wrapper.find('[data-testid="adr-commit-backtest-verdict-sha-generated"]').text()).toBe('部分一致')
    expect(wrapper.find('[data-testid="adr-commit-backtest-confidence-sha-generated"]').text()).toContain('66%')
    // The confidence column mirrors the value in the badge title, so both stay consistent.
    expect(wrapper.find('[data-testid="adr-commit-backtest-verdict-sha-generated"] span').classes())
      .toContain('partial')

    // The other-source draft list splits the old combined cell into the same two columns.
    const draftTable = wrapper.find('[data-testid="adr-other-drafts-table"]')
    expect(draftTable.find('thead').text()).toContain('回测结论')
    expect(draftTable.find('thead').text()).toContain('置信度')
    expect(wrapper.find('[data-testid="adr-draft-backtest-verdict-d1"]').text()).toBe('部分一致')
    expect(wrapper.find('[data-testid="adr-draft-backtest-confidence-d1"]').text()).toContain('66%')

    wrapper.vm.adrDrafts = [draftFixture({ backtest: null })]
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-draft-backtest-verdict-d1"]').text()).toBe('-')
    expect(wrapper.find('[data-testid="adr-draft-backtest-confidence-d1"]').text()).toBe('-')

    wrapper.vm.adrDrafts = [draftFixture({ backtest: { verdict: '', confidence: null, status: 'failed' } })]
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-draft-backtest-verdict-d1"]').text()).toBe('回测失败')
    expect(wrapper.find('[data-testid="adr-draft-backtest-confidence-d1"]').text()).toBe('-')
    wrapper.unmount()
  })

  it('batch backtests the selected commits and tracks the batch progress', async () => {
    const { wrapper, posted, batchBacktest } = await openWorkbench()

    // Nothing selected (or no draft behind the selection) means nothing to run.
    expect(wrapper.find('[data-testid="adr-batch-backtest"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-testid="adr-commit-select-sha-generated"]').setValue(true)
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-batch-backtest"]').text()).toContain('批量回测（1）')

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      batchBacktest.pollResponses.push({
        counts: { queued: 0, running: 1 },
        progress: { total: 1, finished: 0, percent: 0 },
        items: [{ run_id: 'btrun-0', draft_id: 'd1', draft_title: '测试 ADR', status: 'running' }],
      })
      await wrapper.find('[data-testid="adr-batch-backtest"]').trigger('click')
      await flushPromises()

      const create = posted.find(item => item.path === '/api/adr/backtest-runs/batch')
      expect(create.body).toMatchObject({ draft_ids: ['d1'] })

      const card = wrapper.find('[data-testid="adr-batch-backtest-progress"]')
      expect(card.exists()).toBe(true)
      expect(card.text()).toContain('批量回测进度')
      expect(card.text()).toContain('已完成 0/1（0%）')
      expect(card.find('[data-testid="adr-batch-backtest-table"]').text()).toContain('回测中')
      expect(card.find('[data-testid="adr-batch-backtest-cancel"]').exists()).toBe(true)

      batchBacktest.pollResponses.push({
        counts: { succeeded: 1 },
        progress: { total: 1, finished: 1, percent: 100 },
        items: [{
          run_id: 'btrun-0', draft_id: 'd1', draft_title: '测试 ADR',
          status: 'succeeded', verdict: 'partial', confidence: 0.66,
        }],
      })
      await vi.advanceTimersByTimeAsync(2000)
      await flushPromises()

      expect(card.text()).toContain('已完成 1/1（100%）')
      expect(card.find('[data-testid="adr-batch-backtest-table"]').text()).toContain('部分一致')
      expect(card.find('[data-testid="adr-batch-backtest-table"]').text()).toContain('66%')
      expect(card.find('[data-testid="adr-batch-backtest-cancel"]').exists()).toBe(false)
      expect(card.find('[data-testid="adr-batch-backtest-close"]').exists()).toBe(true)

      // Closing the card keeps the results in the tables.
      await card.find('[data-testid="adr-batch-backtest-close"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="adr-batch-backtest-progress"]').exists()).toBe(false)
    } finally {
      vi.useRealTimers()
      wrapper.unmount()
    }
  })

  it('batch backtests the selected drafts and cancels the batch', async () => {
    const { wrapper, posted, batchBacktest } = await openWorkbench()

    expect(wrapper.find('[data-testid="adr-draft-batch-backtest"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-testid="adr-draft-select-d1"]').setValue(true)
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-draft-batch-backtest"]').text()).toContain('批量回测（1）')

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      batchBacktest.pollResponses.push({
        counts: { running: 1 },
        progress: { total: 1, finished: 0, percent: 0 },
        items: [{ run_id: 'btrun-0', draft_id: 'd1', draft_title: '测试 ADR', status: 'running' }],
      })
      await wrapper.find('[data-testid="adr-draft-batch-backtest"]').trigger('click')
      await flushPromises()
      expect(posted.find(item => item.path === '/api/adr/backtest-runs/batch').body)
        .toMatchObject({ draft_ids: ['d1'] })

      const card = wrapper.find('[data-testid="adr-batch-backtest-progress"]')
      const cancel = card.find('[data-testid="adr-batch-backtest-cancel"]')
      expect(cancel.exists()).toBe(true)

      batchBacktest.pollResponses.push({
        counts: { cancelled: 1 },
        progress: { total: 1, finished: 1, percent: 100 },
        items: [{ run_id: 'btrun-0', draft_id: 'd1', draft_title: '测试 ADR', status: 'cancelled' }],
      })
      await cancel.trigger('click')
      await flushPromises()

      expect(posted.some(item => item.path === '/api/adr/backtest-runs/btrun-0/cancel')).toBe(true)
      expect(card.text()).toContain('已完成 1/1（100%）')
      expect(card.find('[data-testid="adr-batch-backtest-table"]').text()).toContain('已取消')
      expect(card.find('[data-testid="adr-batch-backtest-close"]').exists()).toBe(true)
    } finally {
      vi.useRealTimers()
      wrapper.unmount()
    }
  })

  it('lists only non-commit drafts in the other-source card', async () => {
    const { wrapper } = await openWorkbench()

    // The fixture draft is text-sourced, so the card is visible.
    expect(wrapper.find('[data-testid="adr-other-drafts"]').exists()).toBe(true)
    expect(wrapper.vm.adrOtherDrafts.map(draft => draft.id)).toEqual(['d1'])

    wrapper.vm.adrDrafts = [draftFixture({ id: 'd-commit', source_kind: 'commit' })]
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-other-drafts"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('approves a draft and enables export', async () => {
    const { wrapper, posted } = await openWorkbench()

    expect(wrapper.find('[data-testid="adr-draft-export-d1"]').attributes('disabled')).toBeDefined()

    await wrapper.vm.openAdrDraft({ id: 'd1' })
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-detail"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="adr-detail-backtest"]').exists()).toBe(true)

    await wrapper.find('[data-testid="adr-review-approve"]').trigger('click')
    await flushPromises()

    const review = posted.find(item => item.path === '/api/adr/drafts/d1/review')
    expect(review).toBeTruthy()
    expect(review.body).toMatchObject({ action: 'approve' })
    expect(wrapper.text()).toContain('已通过')

    const exportButton = wrapper.find('[data-testid="adr-draft-export-d1"]')
    expect(exportButton.exists()).toBe(true)
    expect(exportButton.attributes('disabled')).toBeUndefined()

    await exportButton.trigger('click')
    await flushPromises()
    expect(posted.some(item => item.path === '/api/adr/drafts/d1/export')).toBe(true)
    expect(wrapper.text()).toContain('docs/adr/0001-test-adr.md')
    wrapper.unmount()
  })

  it('saves an edited draft as a new revision and resets review', async () => {
    const { wrapper, posted } = await openWorkbench()

    await wrapper.vm.openAdrDraft({ id: 'd1' })
    await flushPromises()
    await wrapper.find('[data-testid="adr-detail-edit"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="adr-editor"]').exists()).toBe(true)
    await wrapper.find('[data-testid="adr-edit-markdown"]').setValue('# 测试 ADR\n\n## Context\n\n精修后的内容\n')
    await wrapper.find('[data-testid="adr-edit-title"]').setValue('测试 ADR（精修）')
    await wrapper.find('[data-testid="adr-edit-editor"]').setValue('bob')
    await wrapper.find('[data-testid="adr-edit-note"]').setValue('精简')
    await wrapper.find('[data-testid="adr-edit-save"]').trigger('click')
    await flushPromises()

    const saved = posted.find(item => item.path === '/api/adr/drafts/d1')
    expect(saved).toBeTruthy()
    expect(saved.body).toMatchObject({
      markdown: '# 测试 ADR\n\n## Context\n\n精修后的内容\n',
      title: '测试 ADR（精修）',
      editor: 'bob',
      note: '精简',
    })
    expect(wrapper.text()).toContain('已保存为版本 v2')
    expect(wrapper.find('[data-testid="adr-editor"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="adr-revisions"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('版本历史')

    await wrapper.vm.exportAdrDraft({ id: 'd1' })
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-draft-edit-d1"]').attributes('disabled')).toBeDefined()

    await wrapper.find('[data-testid="adr-review-reviewer"]').setValue('alice')
    await wrapper.find('[data-testid="adr-review-approve"]').trigger('click')
    await flushPromises()
    const review = posted.find(item => item.path === '/api/adr/drafts/d1/review')
    expect(review.body).toMatchObject({ action: 'approve', reviewer: 'alice' })
    wrapper.unmount()
  })

  it('saves the MADR output template for the service', async () => {
    const { wrapper, posted } = await openWorkbench()

    expect(wrapper.find('[data-testid="adr-template-settings"]').exists()).toBe(true)
    const textarea = wrapper.find('[data-testid="adr-template-textarea"]')
    expect(textarea.element.value).toContain('{{title}}')
    expect(wrapper.text()).toContain('{{options_detail}}')

    const custom = '# {{title}}\n\n## Context\n\n{{context}}\n\n## Decision\n\n{{outcome}}\n'
    await textarea.setValue(custom)
    await wrapper.find('[data-testid="adr-template-save"]').trigger('click')
    await flushPromises()

    const saved = posted.find(item => item.path === '/api/adr/template')
    expect(saved).toBeTruthy()
    expect(saved.body).toMatchObject({ snapshot_id: 'snapshot-1', template_text: custom })
    expect(wrapper.text()).toContain('已保存输出模板')
    wrapper.unmount()
  })

  it('generates from text and shows the debug mapping', async () => {
    const { wrapper, posted } = await openWorkbench()

    await wrapper.find('[data-testid="adr-tab-text"]').trigger('click')
    await wrapper.find('[data-testid="adr-text-input"]').setValue('把 ADR 生成放到后台线程池')
    await flushPromises()

    await wrapper.find('[data-testid="adr-generate-submit"]').trigger('click')
    await flushPromises()

    const generation = posted.find(item => item.path === '/api/adr/generations')
    expect(generation).toBeTruthy()
    expect(generation.body).toMatchObject({
      snapshot_id: 'snapshot-1',
      source: { kind: 'text', text: '把 ADR 生成放到后台线程池' },
    })

    // The API mock reports the generation as running; point it at a finished one and refresh.
    wrapper.vm.adrGeneration = { id: 'g2', status: 'running' }
    await wrapper.vm.refreshAdrGeneration()
    await flushPromises()
    expect(wrapper.text()).toContain('测试 ADR')

    await wrapper.vm.openAdrDraft({ id: 'd1' })
    await flushPromises()
    expect(wrapper.find('[data-testid="adr-detail"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('调试映射')
    expect(wrapper.html()).toContain('text {{text}}')
    wrapper.unmount()
  })

  it('exposes five prompt kinds and the template panel', async () => {
    const { wrapper } = await openWorkbench()

    expect(wrapper.find('[data-testid="adr-prompt-settings"]').exists()).toBe(true)
    expect(wrapper.vm.adrPromptTabs.map(tab => tab.key)).toEqual(['commit', 'file', 'text', 'triage', 'backtest'])
    expect(wrapper.vm.adrPromptText).toContain('{{diff}}')
    expect(wrapper.find('[data-testid="adr-template-textarea"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('resumes an in-flight generation after re-entering the workbench', async () => {
    const context = mountKnowledge()
    context.resume.generations = [{
      id: 'g-restored', status: 'running', stage: 'calling_model', progress: 40,
      source_kind: 'text', source_ref: '决定', batch_id: '',
    }]
    await flushPromises()
    context.wrapper.vm.activeSection = 'adr'
    await flushPromises()

    // The task itself keeps running server-side; re-entry re-attaches the poll.
    expect(context.wrapper.vm.adrGeneration?.id).toBe('g-restored')
    expect(context.wrapper.vm.adrActiveGeneration).toBe(true)
    expect(context.wrapper.vm.adrPollTimer).toBeTruthy()
    const progress = context.wrapper.find('[data-testid="adr-generation-progress"]')
    expect(progress.exists()).toBe(true)
    expect(progress.text()).toContain('40%')
    context.wrapper.unmount()
  })

  it('reattaches to a running batch after re-entering the workbench', async () => {
    const context = mountKnowledge()
    context.resume.generations = [{
      id: 'batch-gen-0', status: 'running', batch_id: 'batch-1',
      source_kind: 'commit', source_ref: 'sha-feat',
    }]
    await flushPromises()
    context.wrapper.vm.activeSection = 'adr'
    await flushPromises()

    expect(context.wrapper.vm.adrBatchId).toBe('batch-1')
    expect(context.wrapper.vm.adrBatchActive).toBe(true)
    expect(context.wrapper.vm.adrBatchPollTimer).toBeTruthy()
    const batch = context.wrapper.find('[data-testid="adr-batch-progress"]')
    expect(batch.exists()).toBe(true)
    expect(batch.text()).toContain('已完成 2/3（67%）')
    context.wrapper.unmount()
  })

  it('reattaches to a running agent backtest with its original elapsed time', async () => {
    const context = mountKnowledge()
    const startedAt = new Date(Date.now() - 120000).toISOString()
    context.resume.runs = [{
      id: 'run-restored', draft_id: 'd1', status: 'running', mode: 'agent',
      started_at: startedAt, created_at: startedAt,
      draft_source_kind: 'text', draft_title: '测试 ADR',
    }]
    context.agent.run = context.resume.runs[0]
    await flushPromises()
    context.wrapper.vm.activeSection = 'adr'
    await flushPromises()

    expect(context.wrapper.vm.adrAgentRun?.id).toBe('run-restored')
    expect(context.wrapper.vm.adrAgentActive).toBe(true)
    expect(context.wrapper.vm.adrAgentElapsed).toBeGreaterThanOrEqual(119)
    expect(context.wrapper.vm.adrAgentPollTimer).toBeTruthy()
    const notice = context.wrapper.find('[data-testid="adr-draft-backtest-notice"]')
    expect(notice.exists()).toBe(true)
    expect(notice.text()).toContain('回测中')
    context.wrapper.unmount()
  })

  it('polls the commit table while queued work remains and stops when it settles', async () => {
    const context = await openWorkbench()
    expect(context.wrapper.vm.adrCommitPollTimer).toBeFalsy()

    // Work started elsewhere (another tab, the CLI) still shows up as active.
    context.commitState.active = 1
    await context.wrapper.vm.loadAdrCommits()
    expect(context.wrapper.vm.adrHasActiveCommits).toBe(true)
    expect(context.wrapper.vm.adrCommitPollTimer).toBeTruthy()

    context.commitState.active = 0
    await context.wrapper.vm.loadAdrCommits()
    expect(context.wrapper.vm.adrHasActiveCommits).toBe(false)
    expect(context.wrapper.vm.adrCommitPollTimer).toBeNull()
    context.wrapper.unmount()
  })

  it('leaves an already-active poll alone when re-entering', async () => {
    const context = await openWorkbench()
    context.commitState.active = 1
    await context.wrapper.vm.loadAdrCommits()
    const existing = context.wrapper.vm.adrCommitPollTimer
    expect(existing).toBeTruthy()

    await context.wrapper.vm.resumeAdrTasks()
    expect(context.wrapper.vm.adrCommitPollTimer).toBe(existing)
    context.wrapper.unmount()
  })
})
