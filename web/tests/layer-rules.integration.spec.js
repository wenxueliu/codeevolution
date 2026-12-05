import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import LayerRules from '../src/components/LayerRules.vue'
import { setLocale } from '../src/i18n.js'

function mountRules({ get = {}, request = {} } = {}) {
  const api = {
    get: vi.fn(async (path) => (typeof get[path] === 'function' ? get[path]() : get[path] ?? {})),
    request: vi.fn(async (path) => (typeof request[path] === 'function' ? request[path]() : request[path] ?? {})),
  }
  const wrapper = mount(LayerRules, {
    props: { snapshotId: 'snap-1' },
    global: { mocks: { $api: api } },
  })
  return { wrapper, api }
}

const META = {
  snapshot_id: 'snap-1',
  config_path: '/repo/.codeevolution/layers.json',
  exists: true,
  baseline_pairs: 2,
  config: {
    version: 'layers/v1',
    layers: { presentation: ['**/web/**'], domain: ['**/domain/**'] },
    rules: { strict: true, allow: [], ignore: [] },
  },
}

const VIOLATIONS = {
  origin: 'draft',
  new_count: 1,
  baselined: 0,
  groups: [{
    from: 'presentation',
    to: 'domain',
    count: 1,
    items: [{ source_file: 'app/web/orders.py', target_file: 'app/domain/order.py', call_line: 12 }],
  }],
}

const RULES_URL = '/api/repository-snapshots/snap-1/layers'
const CHECK_URL = `${RULES_URL}/check`
const BASELINE_URL = `${RULES_URL}/baseline`
const SOURCE_URL = '/api/repository-snapshots/snap-1/source'

function button(wrapper, label) {
  return wrapper.findAll('button').find((item) => item.text() === label)
}

function savedConfig(api) {
  const call = api.request.mock.calls.filter(([path]) => path === RULES_URL).at(-1)
  return JSON.parse(call[1].body).config
}

afterEach(() => {
  vi.restoreAllMocks()
  setLocale('zh')
})

describe('layer rules inside the layer violations section', () => {
  it('loads the declaration scoped to the current snapshot', async () => {
    const { wrapper, api } = mountRules({ get: { [RULES_URL]: META } })
    await flushPromises()

    expect(api.get).toHaveBeenCalledWith(RULES_URL)
    expect(wrapper.text()).toContain('分层规则')
    expect(wrapper.text()).toContain('仓库声明')
    expect(wrapper.find('[data-testid="layers-layers"]').text()).toContain('**/web/**')
  })

  it('edits layers structurally and saves canonical JSON', async () => {
    const { wrapper, api } = mountRules({
      get: { [RULES_URL]: META },
      request: { [RULES_URL]: { ok: true } },
    })
    await flushPromises()
    const save = () => button(wrapper, '保存')
    expect(save().attributes('disabled')).toBeDefined()

    // Add a glob to the domain layer through the structured editor.
    const domainRow = wrapper.findAll('[data-testid="layer-row"]')[1]
    await domainRow.find('.glob-input').setValue('**/model/**')
    await domainRow.findAll('button').find((item) => item.text() === '添加').trigger('click')
    expect(save().attributes('disabled')).toBeUndefined()

    // Add a new layer with two patterns.
    const addInputs = wrapper.findAll('.layer-add input')
    await addInputs[0].setValue('infrastructure')
    await addInputs[1].setValue('**/infra/**, **/*config.*')
    await button(wrapper, '添加层').trigger('click')

    await save().trigger('click')
    await flushPromises()

    const config = savedConfig(api)
    expect(config.layers.domain).toEqual(['**/domain/**', '**/model/**'])
    expect(config.layers.infrastructure).toEqual(['**/infra/**', '**/*config.*'])
    expect(config.layers.presentation).toEqual(['**/web/**'])
    expect(wrapper.text()).toContain('声明已保存')
  })

  it('cycles a matrix cell through default, allow and deny', async () => {
    const { wrapper, api } = mountRules({
      get: { [RULES_URL]: META },
      request: { [RULES_URL]: { ok: true } },
    })
    await flushPromises()

    const cell = () => wrapper.find('[data-testid="matrix-presentation-domain"]')
    expect(cell().attributes('data-state')).toBe('none')
    await cell().trigger('click')
    expect(cell().attributes('data-state')).toBe('allow')
    await cell().trigger('click')
    expect(cell().attributes('data-state')).toBe('deny')
    await cell().trigger('click')
    expect(cell().attributes('data-state')).toBe('none')

    await cell().trigger('click')
    await button(wrapper, '保存').trigger('click')
    await flushPromises()
    expect(savedConfig(api).rules.allow).toEqual([['presentation', 'domain']])

    // Same-layer cells are inert.
    const sameLayer = wrapper.find('[data-testid="matrix-presentation-presentation"]')
    expect(sameLayer.attributes('data-state')).toBe('same')
    expect(sameLayer.attributes('disabled')).toBeDefined()
  })

  it('renames and deletes layers while keeping rules consistent', async () => {
    const { wrapper, api } = mountRules({
      get: { [RULES_URL]: META },
      request: { [RULES_URL]: { ok: true } },
    })
    await flushPromises()

    await wrapper.find('[data-testid="matrix-presentation-domain"]').trigger('click')
    const presentationRow = wrapper.findAll('[data-testid="layer-row"]')[0]
    await presentationRow.find('.layer-name').setValue('ui')
    await presentationRow.find('.layer-name').trigger('change')
    await button(wrapper, '保存').trigger('click')
    await flushPromises()

    const config = savedConfig(api)
    expect(config.layers.ui).toEqual(['**/web/**'])
    expect(config.layers.presentation).toBeUndefined()
    expect(config.rules.allow).toEqual([['ui', 'domain']])

    // Deleting the layer drops every rule that mentions it.  ``ui`` sorts
    // after ``domain`` because it is not one of the canonical layer names.
    const uiRow = wrapper.findAll('[data-testid="layer-row"]').at(-1)
    await uiRow.findAll('button').find((item) => item.text() === '删除层').trigger('click')
    await button(wrapper, '保存').trigger('click')
    await flushPromises()
    const afterDelete = savedConfig(api)
    expect(afterDelete.layers.ui).toBeUndefined()
    expect(afterDelete.rules.allow).toEqual([])
  })

  it('toggles strict mode and ignored layers', async () => {
    const { wrapper, api } = mountRules({
      get: { [RULES_URL]: META },
      request: { [RULES_URL]: { ok: true } },
    })
    await flushPromises()

    await wrapper.find('.layers-switch input').setValue(false)
    const ignoreChips = wrapper.findAll('.ignore-chip input')
    await ignoreChips[1].setValue(true)
    await button(wrapper, '保存').trigger('click')
    await flushPromises()

    const config = savedConfig(api)
    expect(config.rules.strict).toBe(false)
    expect(config.rules.ignore).toEqual(['domain'])
  })

  it('checks the draft against the snapshot graph and lists violations', async () => {
    const { wrapper } = mountRules({
      get: { [RULES_URL]: META },
      request: { [CHECK_URL]: VIOLATIONS },
    })
    await flushPromises()
    await button(wrapper, '检查').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('1 条新增违规')
    expect(wrapper.text()).toContain('app/web/orders.py:12')
  })

  it('shows the check that saving returns, so no second request is needed', async () => {
    const { wrapper, api } = mountRules({
      get: { [RULES_URL]: META },
      request: {
        [RULES_URL]: {
          ok: true,
          check: {
            origin: '/repo/.codeevolution/layers.json',
            total: 1,
            baselined: 0,
            new_count: 1,
            groups: VIOLATIONS.groups,
          },
        },
      },
    })
    await flushPromises()

    await wrapper.find('[data-testid="matrix-presentation-domain"]').trigger('click')
    await button(wrapper, '保存').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('声明已保存并重新检查：1 条新增违规')
    expect(wrapper.text()).toContain('app/web/orders.py:12')
    expect(api.request.mock.calls.filter(([path]) => path === CHECK_URL)).toHaveLength(0)
  })

  it('allows a violating direction inline and refreshes the check', async () => {
    const { wrapper, api } = mountRules({
      get: { [RULES_URL]: META },
      request: {
        [CHECK_URL]: VIOLATIONS,
        [`${RULES_URL}/check:allow`]: { ...VIOLATIONS, new_count: 0, groups: [] },
      },
    })
    await flushPromises()
    await button(wrapper, '检查').trigger('click')
    await flushPromises()

    // The second check (after allowing) returns no violations.
    api.request.mockImplementation(async (path) => {
      if (path === CHECK_URL) {
        const body = JSON.parse(api.request.mock.calls.at(-1)[1].body)
        return body.config.rules.allow.length
          ? { ...VIOLATIONS, new_count: 0, groups: [] }
          : VIOLATIONS
      }
      return {}
    })
    await wrapper.find('[data-testid="matrix-presentation-domain"]')
    await wrapper.find('[data-testid="allow-presentation-domain"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('已允许 presentation → domain')
    expect(wrapper.text()).toContain('没有新增违规')
    expect(wrapper.find('[data-testid="matrix-presentation-domain"]').attributes('data-state')).toBe('allow')
  })

  it('adds a single violation pair to the baseline', async () => {
    const { wrapper, api } = mountRules({
      get: { [RULES_URL]: META },
      request: {
        [CHECK_URL]: VIOLATIONS,
        [BASELINE_URL]: { ok: true, pairs: 3 },
      },
    })
    await flushPromises()
    await button(wrapper, '检查').trigger('click')
    await flushPromises()

    await wrapper.findAll('button').find((item) => item.text() === '加入基线').trigger('click')
    await flushPromises()

    const call = api.request.mock.calls.find(([path]) => path === BASELINE_URL)
    expect(call[1].method).toBe('POST')
    expect(JSON.parse(call[1].body).pairs).toEqual([['app/web/orders.py', 'app/domain/order.py']])
    expect(wrapper.text()).toContain('已加入基线：3 对')
  })

  it('opens the violating file around its call line', async () => {
    const { wrapper, api } = mountRules({
      get: {
        [RULES_URL]: META,
        [SOURCE_URL]: {
          path: 'app/web/orders.py',
          start_line: 10,
          end_line: 14,
          total_lines: 40,
          content: 'def create_order(:\n    total = 0\n    order = Order()\n    return order',
        },
      },
      request: { [CHECK_URL]: VIOLATIONS },
    })
    await flushPromises()
    await button(wrapper, '检查').trigger('click')
    await flushPromises()

    await wrapper.findAll('button').find((item) => item.text() === '查看源码').trigger('click')
    await flushPromises()

    const call = api.get.mock.calls.find(([path]) => path === SOURCE_URL)
    expect(call[1]).toEqual({ path: 'app/web/orders.py', line: 12, context: 12 })
    const panel = wrapper.find('[data-testid="layers-source"]')
    expect(panel.text()).toContain('app/web/orders.py:12')
    expect(panel.findAll('.source-line')).toHaveLength(4)
    expect(panel.find('.source-line.highlight').text()).toContain('order = Order()')

    await button(wrapper, '关闭源码').trigger('click')
    expect(wrapper.find('[data-testid="layers-source"]').exists()).toBe(false)
  })

  it('reports a source file that is missing from the snapshot manifest', async () => {
    const { wrapper } = mountRules({
      get: {
        [RULES_URL]: META,
        [SOURCE_URL]: () => {
          const error = new Error('source file is not part of this snapshot')
          error.status = 404
          throw error
        },
      },
      request: { [CHECK_URL]: VIOLATIONS },
    })
    await flushPromises()
    await button(wrapper, '检查').trigger('click')
    await flushPromises()
    await wrapper.findAll('button').find((item) => item.text() === '查看源码').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="layers-source"]').text())
      .toContain('该文件不在当前 Snapshot 的源码清单内')
  })

  it('still offers a raw JSON view for hand editing', async () => {
    const { wrapper, api } = mountRules({
      get: { [RULES_URL]: META },
      request: { [RULES_URL]: { ok: true } },
    })
    await flushPromises()

    await wrapper.find('[data-testid="layers-view-json"]').trigger('click')
    const textarea = wrapper.find('textarea')
    expect(textarea.exists()).toBe(true)
    await textarea.setValue(JSON.stringify({ ...META.config, rules: { strict: false } }, null, 2))
    await button(wrapper, '保存').trigger('click')
    await flushPromises()

    expect(savedConfig(api).rules.strict).toBe(false)
  })

  it('blocks a save without any declared layer', async () => {
    const { wrapper, api } = mountRules({ get: { [RULES_URL]: META } })
    await flushPromises()
    await wrapper.find('[data-testid="layers-view-json"]').trigger('click')
    await wrapper.find('textarea').setValue(JSON.stringify({ version: 'layers/v1', layers: {}, rules: {} }))

    await button(wrapper, '保存').trigger('click')
    await flushPromises()

    expect(api.request).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('至少要声明一个层')
  })

  it('translates the structured editor into English', async () => {
    setLocale('en')
    const { wrapper } = mountRules({
      get: { [RULES_URL]: META },
      request: { [CHECK_URL]: VIOLATIONS },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('Layer rules')
    expect(wrapper.text()).toContain('Dependency directions')
    expect(wrapper.find('[data-testid="layers-view-form"]').text()).toBe('Editor')

    await button(wrapper, 'Check').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('View source')
    expect(wrapper.text()).toContain('Allow this direction')
  })
})
