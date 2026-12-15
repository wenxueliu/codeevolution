import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import Home from '../src/pages/Home.vue'
import Snapshots from '../src/pages/Snapshots.vue'
import { setLocale } from '../src/i18n.js'

const RouterLink = {
  props: ['to'],
  template: '<a :href="typeof to === \'string\' ? to : \'/route\'"><slot /></a>',
}

function mountPage(component, responses = {}, route = { query: {} }) {
  const api = {
    get: vi.fn(async (path) => {
      const response = typeof responses[path] === 'function' ? responses[path]() : responses[path]
      if (response instanceof Error) throw response
      return response ?? {}
    }),
    delete: vi.fn(async () => ({ ok: true })),
    request: vi.fn(async (path, options) => {
      const response = typeof responses[path] === 'function' ? responses[path](options) : responses[path]
      if (response instanceof Error) throw response
      return response ?? {}
    }),
  }
  const wrapper = mount(component, {
    global: {
      components: { RouterLink },
      mixins: [{ data: () => ({ loading: false, error: null }) }],
      mocks: { $api: api, $router: { push: vi.fn() }, $route: route, $runAsync: async (task) => task() },
    },
  })
  return { wrapper, api }
}

beforeEach(() => setLocale('zh'))
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  window.sessionStorage.clear()
})

describe('web console hardening', () => {
  it('shows the failed attempt reason and retries only that repository', async () => {
    const { wrapper, api } = mountPage(Home, {
      '/api/scopes': { scopes: [{ id: 'scope-mall', name: 'mall' }] },
      '/api/scopes/scope-mall/members': {
        members: [{
          id: 'member-api', display_name: 'api', registered_path: '/work/api',
          index_state: 'ready', snapshot: null,
          last_attempt: { status: 'failed', stage: 'analyzing', error_message: 'worker crashed' },
        }],
      },
      '/api/analysis-runs': { run: { id: 'run-1' } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('worker crashed')
    const retry = wrapper.find('.retry-link')
    expect(retry.exists()).toBe(true)
    await retry.trigger('click')
    await flushPromises()

    expect(api.request).toHaveBeenCalledWith('/api/analysis-runs', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ member_ids: ['member-api'] }),
    }))
  })

  it('polls while a member is queued and stops after the run finishes', async () => {
    vi.useFakeTimers()
    let attempt = { status: 'running', stage: 'analyzing', error_message: '' }
    const scopeCalls = () => api.get.mock.calls.filter(([path]) => path === '/api/scopes').length
    const { wrapper, api } = mountPage(Home, {
      '/api/scopes': () => ({ scopes: [{ id: 'scope-mall', name: 'mall' }] }),
      '/api/scopes/scope-mall/members': () => ({
        members: [{
          id: 'member-api', display_name: 'api', registered_path: '/work/api',
          index_state: 'ready', snapshot: null, last_attempt: attempt,
        }],
      }),
    })
    await vi.advanceTimersByTimeAsync(0)
    await nextTick()
    expect(scopeCalls()).toBe(1)
    expect(wrapper.text()).toContain('分析中')

    attempt = { status: 'completed', stage: 'finished', error_message: '' }
    await vi.advanceTimersByTimeAsync(4000)
    await nextTick()
    expect(scopeCalls()).toBe(2)
    expect(wrapper.text()).not.toContain('分析中')

    await vi.advanceTimersByTimeAsync(12000)
    await nextTick()
    expect(scopeCalls()).toBe(2)
  })

  it('keeps the Snapshots page usable when one repository snapshot lookup fails', async () => {
    const { wrapper } = mountPage(Snapshots, {
      '/api/scopes': { scopes: [{ id: 'scope-mall', name: 'mall' }] },
      '/api/scopes/scope-mall/members': {
        members: [
          { id: 'member-api', display_name: 'api', current_snapshot_id: null },
          { id: 'member-web', display_name: 'web', current_snapshot_id: null },
        ],
      },
      '/api/repository-members/member-api/snapshots': new Error('snapshot lookup failed'),
      '/api/repository-members/member-web/snapshots': { items: [] },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('api')
    expect(wrapper.text()).toContain('web')
    expect(wrapper.text()).toContain('快照状态读取失败')
    expect(wrapper.text()).not.toContain('快照加载失败')
  })
})

describe('localized document title', () => {
  it('follows the selected language', () => {
    setLocale('en')
    expect(document.title).toContain('Repository Evolution Analysis')
    setLocale('zh')
    expect(document.title).toContain('代码仓功能演进分析')
  })
})
