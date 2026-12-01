import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import Knowledge from '../src/pages/Knowledge.vue'

const TOTAL = 885
const PAGE_SIZE = 50

function commitFixture(index) {
  return {
    sha: `sha-${String(index).padStart(4, '0')}`,
    subject: `feat: change ${index}`,
    author: 'dev',
    committed_at: '2026-11-20T10:00:00Z',
    files: ['src/app.rs'],
    rule_candidate: true,
    ai_candidate: true,
    candidate: true,
    skip_reason: '',
    change_type: 'feature',
    scanned: true,
    stage: 'pending',
    generation_id: '',
    generation_status: '',
    generation_stage: '',
    generation_progress: 0,
    draft_id: '',
    draft_title: '',
    draft_status: '',
    review_status: '',
    rating: null,
    exported_path: '',
    backtest: null,
  }
}

const ALL_COMMITS = Array.from({ length: TOTAL }, (_, index) => commitFixture(index))

function mountWorkbench() {
  const posted = []
  const listing = (offset = 0, limit = PAGE_SIZE) => {
    const page = ALL_COMMITS.slice(offset, offset + limit)
    return {
      member_id: 'member-1',
      repo: '/repo',
      total: TOTAL,
      total_all: TOTAL,
      offset,
      limit,
      returned: page.length,
      has_more: offset + page.length < TOTAL,
      scanned: TOTAL,
      stage: '',
      counts: {
        pending: TOTAL, queued: 0, generating: 0, generated: 0, backtested: 0,
        approved: 0, rejected: 0, exported: 0, skipped: 0, failed: 0,
      },
      progress: { total: TOTAL, processed: 0, active: 0, percent: 0 },
      items: page,
      // The fixed server hands the UI the complete pending list, not one batch.
      pending_shas: ALL_COMMITS.map(item => item.sha),
      pending_total: TOTAL,
      pending_truncated: false,
    }
  }

  const api = {
    get: vi.fn(async (path, query = {}) => {
      if (path === '/api/knowledge') return { adr: { available: false, records: [], violations: [] } }
      if (path === '/api/adr/prompts') return { member_id: 'member-1', kinds: [] }
      if (path === '/api/adr/template') {
        return { member_id: 'member-1', template: null, default_template: '# {{title}}' }
      }
      if (path === '/api/adr/drafts') return { drafts: [] }
      if (path === '/api/adr/generations') return { generations: [] }
      if (path === '/api/adr/backtest-runs') return { items: [], limit: 50, offset: 0 }
      if (path === '/api/adr/agent-settings') return { runner: 'dsh', available_runners: {} }
      if (path === '/api/adr/commits') {
        return listing(Number(query.offset || 0), Number(query.limit || PAGE_SIZE))
      }
      return {}
    }),
    request: vi.fn(async (path, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null
      posted.push({ path, body })
      if (path === '/api/adr/generations/batch') {
        const generations = (body?.commits || []).map((sha, index) => ({
          id: `generation-${index}`,
          batch_id: 'batch-1',
          source_kind: 'commit',
          source_ref: sha,
          status: 'queued',
        }))
        return {
          batch_id: 'batch-1',
          total: generations.length,
          generations,
          progress: {
            total: generations.length, completed: 0, finished: 0, failed: 0,
            skipped: 0, running: 0, queued: generations.length, percent: 0,
          },
        }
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
        $runAsync: async task => task(),
      },
    },
  })
  return { wrapper, api, posted }
}

async function openAdrWorkbench() {
  const context = mountWorkbench()
  await flushPromises()
  context.wrapper.vm.activeSection = 'adr'
  await flushPromises()
  return context
}

describe('ADR select-all pending across pages', () => {
  it('selects every pending commit and submits the full selection', async () => {
    const { wrapper, posted } = await openAdrWorkbench()

    expect(wrapper.find('[data-testid="adr-select-all-pending"]').text()).toContain(String(TOTAL))
    await wrapper.find('[data-testid="adr-select-all-pending"]').trigger('click')
    await flushPromises()

    expect(wrapper.vm.adrSelectedCommitShas).toHaveLength(TOTAL)
    expect(wrapper.vm.adrCommitSelectionNote).toContain(String(TOTAL))
    expect(wrapper.find('[data-testid="adr-batch-generate"]').text()).toContain(String(TOTAL))

    // A table refresh must not shrink the cross-page selection back to page 1.
    await wrapper.find('[data-testid="adr-commit-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.vm.adrSelectedCommitShas).toHaveLength(TOTAL)

    await wrapper.find('[data-testid="adr-batch-generate"]').trigger('click')
    await flushPromises()

    const batch = posted.find(item => item.path === '/api/adr/generations/batch')
    expect(batch).toBeTruthy()
    expect(batch.body.commits).toHaveLength(TOTAL)
    expect(new Set(batch.body.commits).size).toBe(TOTAL)
    // The batch owns the work; the stale selection cannot be queued again.
    expect(wrapper.vm.adrSelectedCommitShas).toHaveLength(0)

    wrapper.unmount()
  })

  it('paging keeps the select-all selection instead of dropping it', async () => {
    const { wrapper } = await openAdrWorkbench()

    await wrapper.find('[data-testid="adr-select-all-pending"]').trigger('click')
    await flushPromises()
    expect(wrapper.vm.adrSelectedCommitShas).toHaveLength(TOTAL)

    await wrapper.find('[data-testid="adr-commit-next"]').trigger('click')
    await flushPromises()

    expect(wrapper.vm.adrCommitPage).toBe(2)
    expect(wrapper.vm.adrSelectedCommitShas).toHaveLength(TOTAL)
    wrapper.unmount()
  })
})
