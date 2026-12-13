import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import Traceability from '../src/pages/Traceability.vue'
import { setLocale, t } from '../src/i18n.js'

const COMMIT_A = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
const COMMIT_B = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'

const GRAPH = {
  built: true,
  repo: {
    path: '/repo',
    head: COMMIT_B,
    branch: 'main',
    built_at: '2026-12-13T10:00:00+00:00',
    commit_count: 2,
  },
  summary: { commits: 2, requirements: 1, issues: 1, tests: 1, relations: 6 },
  commits: [
    {
      sha: COMMIT_A,
      short_sha: 'aaaaaaaa',
      subject: 'feat(app): add parser',
      author: 'tester',
      committed_at: '2026-12-12T10:00:00+00:00',
      change_type: 'feature',
      scope: 'app',
      files: [{ path: 'app/core.py', change_type: 'A' }],
      requirement_ids: ['REQ-app-01'],
      issue_ids: [],
      test_ids: ['tests/test_core.py::test_parse'],
    },
    {
      sha: COMMIT_B,
      short_sha: 'bbbbbbbb',
      subject: 'fix(app): reject empty input',
      author: 'tester',
      committed_at: '2026-12-13T10:00:00+00:00',
      change_type: 'fix',
      scope: 'app',
      files: [{ path: 'app/core.py', change_type: 'M' }],
      requirement_ids: [],
      issue_ids: ['ISS-app-01'],
      test_ids: ['tests/test_core.py::test_parse'],
    },
  ],
  requirements: [
    {
      id: 'REQ-app-01',
      title: 'add parser',
      scope: 'app',
      confidence: 0.7,
      commit_count: 1,
      file_count: 1,
      code_files: ['app/core.py'],
      commit_ids: [COMMIT_A],
      test_ids: ['tests/test_core.py::test_parse'],
      issue_ids: ['ISS-app-01'],
    },
  ],
  issues: [
    {
      id: 'ISS-app-01',
      title: 'reject empty input',
      scope: 'app',
      confidence: 0.68,
      commit_count: 1,
      file_count: 1,
      code_files: ['app/core.py'],
      commit_ids: [COMMIT_B],
      requirement_ids: ['REQ-app-01'],
      test_ids: ['tests/test_core.py::test_parse'],
    },
  ],
  tests: [
    {
      id: 'tests/test_core.py::test_parse',
      path: 'tests/test_core.py',
      name: 'test_parse',
      kind: 'unit',
      line: 3,
      covered: [{ path: 'app/core.py', confidence: 0.8, method: 'import' }],
      requirement_ids: ['REQ-app-01'],
      issue_ids: ['ISS-app-01'],
      commit_ids: [COMMIT_A, COMMIT_B],
    },
  ],
}

function mountPage(overrides = {}) {
  const graph = overrides.graph || GRAPH
  const api = {
    get: vi.fn(async () => graph),
    request: vi.fn(async () => ({ built: true })),
  }
  const wrapper = mount(Traceability, { global: { mocks: { $api: api } } })
  wrapper.vm.repo = '/repo'
  return { wrapper, api }
}

async function loadPage(overrides = {}) {
  const mounted = mountPage(overrides)
  await mounted.wrapper.vm.load()
  await flushPromises()
  return mounted
}

function tabButton(wrapper, label) {
  return wrapper.findAll('.tabs button').find((item) => item.text().startsWith(label))
}

afterEach(() => {
  setLocale('zh')
  window.localStorage.clear()
  vi.restoreAllMocks()
})

describe('traceability workbench', () => {
  it('shows the inferred graph summary and requirement rows', async () => {
    const { wrapper } = await loadPage()

    expect(wrapper.attributes('data-testid')).toBe('traceability')
    expect(wrapper.find('[data-testid="trace-summary"]').text()).toContain('2')
    const table = wrapper.find('[data-testid="trace-requirements"]')
    expect(table.text()).toContain('REQ-app-01')
    expect(table.text()).toContain('add parser')
    expect(table.text()).toContain('70%')
  })

  it('expands a requirement into commits, files and tests', async () => {
    const { wrapper } = await loadPage()

    await wrapper.find('[data-testid="trace-requirements"] tbody tr.trace-row').trigger('click')
    const detail = wrapper.find('[data-testid="trace-requirements"] tr.detail-row')
    expect(detail.exists()).toBe(true)
    expect(detail.text()).toContain('feat(app): add parser')
    expect(detail.text()).toContain('app/core.py')
    expect(detail.text()).toContain('test_parse')
  })

  it('navigates from an issue to its related requirement', async () => {
    const { wrapper } = await loadPage()
    await tabButton(wrapper, t('问题')).trigger('click')

    const issueTable = wrapper.find('[data-testid="trace-issues"]')
    expect(issueTable.text()).toContain('ISS-app-01')
    await issueTable.find('button.link').trigger('click')

    expect(wrapper.find('[data-testid="trace-requirements"]').text()).toContain('REQ-app-01')
  })

  it('builds the graph through the API and reloads it', async () => {
    const { wrapper, api } = await loadPage()

    await wrapper.find('[data-testid="trace-build"]').trigger('click')
    await flushPromises()

    expect(api.request).toHaveBeenCalled()
    const [path, options] = api.request.mock.calls.at(-1)
    expect(path).toBe('/api/traceability/build')
    expect(options.method).toBe('POST')
    expect(JSON.parse(options.body)).toEqual({ repo: '/repo' })
    expect(api.get).toHaveBeenCalled()
  })

  it('switches the page to English', async () => {
    const { wrapper } = await loadPage()
    setLocale('en')
    await wrapper.vm.$nextTick()

    expect(wrapper.text()).toContain('Commit Traceability')
    expect(wrapper.text()).toContain('Requirements')
  })
})
