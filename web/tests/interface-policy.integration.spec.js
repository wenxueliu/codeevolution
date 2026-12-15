import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import InterfacePolicy from '../src/components/InterfacePolicy.vue'
import { setLocale, t } from '../src/i18n.js'

const POLICY_URL = '/api/repository-snapshots/snap-1/interface-policy'
const DEFAULTS_URL = `${POLICY_URL}/defaults`

const POLICY = {
  version: 'interface-policy/v1',
  excluded_segments: ['tests', 'docs'],
  accessor_languages: ['java'],
  object_methods: ['toString', 'equals', 'hashCode'],
  accessor_prefixes: ['get', 'set'],
  jvm_languages: ['java'],
  python_source_evidence: true,
}

function mountPolicy({ policy = POLICY, exists = true, request } = {}) {
  const api = {
    get: vi.fn(async (path) => {
      if (path === POLICY_URL) {
        return { config_path: '/repo/.codeevolution/interface.json', exists, policy }
      }
      if (path === DEFAULTS_URL) return { policy: POLICY }
      return {}
    }),
    request: vi.fn(request || (async () => ({ saved: true, config_path: '/repo/.codeevolution/interface.json', policy: POLICY }))),
  }
  const wrapper = mount(InterfacePolicy, {
    props: { snapshotId: 'snap-1' },
    global: { mocks: { $api: api } },
  })
  return { wrapper, api }
}

function button(wrapper, label) {
  return wrapper.findAll('button').find((item) => item.text() === label)
}

afterEach(() => {
  vi.restoreAllMocks()
  setLocale('zh')
})

describe('interface exclusion policy', () => {
  it('shows the declared rules and their source', async () => {
    const { wrapper } = mountPolicy()
    await flushPromises()

    expect(wrapper.attributes('data-testid')).toBe('interface-policy')
    expect(wrapper.text()).toContain(t('仓库声明'))
    expect(wrapper.find('[data-testid="policy-excluded_segments"]').text()).toContain('tests')
    expect(wrapper.find('[data-testid="policy-object_methods"]').text()).toContain('hashCode')
  })

  it('previews a draft without saving it', async () => {
    const { wrapper, api } = mountPolicy({
      request: async () => ({ saved: false, preview: { entry_count: 7, file_count: 3, entries: [], truncated: false } }),
    })
    await flushPromises()
    await button(wrapper, t('预览影响')).trigger('click')
    await flushPromises()

    const [, init] = api.request.mock.calls.at(-1)
    const body = JSON.parse(init.body)
    expect(body.preview).toBe(true)
    expect(wrapper.text()).toContain(t('预览完成，尚未保存。'))
  })

  it('adds and removes a rule token before saving', async () => {
    const { wrapper, api } = mountPolicy()
    await flushPromises()

    const input = wrapper.find('[data-testid="policy-input-excluded_segments"]')
    await input.setValue('vendor')
    await wrapper.find('[data-testid="policy-excluded_segments"] form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-testid="policy-excluded_segments"]').text()).toContain('vendor')

    const save = button(wrapper, t('保存'))
    expect(save.attributes('disabled')).toBeUndefined()
    await save.trigger('click')
    await flushPromises()

    const [, init] = api.request.mock.calls.at(-1)
    const body = JSON.parse(init.body)
    expect(body.preview).toBe(false)
    expect(body.policy.excluded_segments).toContain('vendor')
    expect(wrapper.text()).toContain(t('已保存到仓库；重新分析生成新 Snapshot 后生效。'))
  })

  it('restores the built-in defaults on demand', async () => {
    const { wrapper } = mountPolicy({ policy: { ...POLICY, excluded_segments: [] } })
    await flushPromises()
    await button(wrapper, t('恢复内置默认')).trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="policy-excluded_segments"]').text()).toContain('tests')
    expect(wrapper.text()).toContain(t('已恢复内置默认，点击保存后生效。'))
  })
})
