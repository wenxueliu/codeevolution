import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import RuleMap from '../src/components/RuleMap.vue'

const MAP = {
  version: 1,
  repository_snapshot_id: 'snap-1',
  summary: {
    interface_count: 3,
    interfaces_with_rules: 2,
    rule_count: 2,
    group_count: 2,
    shared_rule_count: 1,
    coverage: 0.6667,
    integration_count: 1,
    cross_service_integration_count: 1,
  },
  service: {
    rule_count: 2,
    shared_rule_count: 1,
    rules: [
      {
        atom_id: 'a1', text: '订单金额必须大于 0', rule_type: 'validation',
        role: 'shared', groups: ['order'], source_interfaces: ['GET|/order/list|list', 'GET|/order/detail|detail'],
        evidence: [{ method: 'GET', path: '/order/list', handler: 'list', file: 'Order.java', line: 10, lines: [12] }],
      },
      {
        atom_id: 'a2', text: '只有管理员可以取消订单', rule_type: 'authorization',
        role: 'local', groups: ['order'], source_interfaces: ['POST|/order/cancel|cancel'],
        evidence: [{ method: 'POST', path: '/order/cancel', handler: 'cancel', file: 'Order.java', line: 30, lines: [] }],
      },
    ],
  },
  groups: [
    {
      group_key: 'order', interface_count: 2, interfaces_with_rules: 2, rule_count: 2,
      shared_rule_count: 1, coverage: 1,
      interfaces: [
        { interface_key: 'GET|/order/list|list', method: 'GET', path: '/order/list', rule_count: 1 },
        { interface_key: 'POST|/order/cancel|cancel', method: 'POST', path: '/order/cancel', rule_count: 1 },
      ],
      rules: [
        { atom_id: 'a1', text: '订单金额必须大于 0', rule_type: 'validation', role: 'shared',
          groups: ['order'], source_interfaces: ['GET|/order/list|list', 'GET|/order/detail|detail'], evidence: [] },
        { atom_id: 'a2', text: '只有管理员可以取消订单', rule_type: 'authorization', role: 'local',
          groups: ['order'], source_interfaces: ['POST|/order/cancel|cancel'], evidence: [] },
      ],
    },
    {
      group_key: 'user', interface_count: 1, interfaces_with_rules: 0, rule_count: 0,
      shared_rule_count: 0, coverage: 0, interfaces: [], rules: [],
    },
  ],
  interfaces: [],
  interface_surface: {
    summary: { interface_count: 1, interfaces_with_rules: 1, rule_count: 1, group_count: 1, shared_rule_count: 0, coverage: 1 },
    service: {
      rule_count: 1, shared_rule_count: 0,
      rules: [{
        atom_id: 'i1', surface: 'interface', text: 'SDK 调用前必须配置地址', rule_type: 'validation',
        role: 'local', groups: ['pkg.client'], source_interfaces: ['interface:Client'],
        evidence: [{ surface: 'interface', name: 'Client', module: 'pkg.client', file: 'pkg/client.py', line: 3, lines: [9] }],
      }],
    },
    groups: [{
      group_key: 'pkg.client', surface: 'interface', kind: 'module', interface_count: 1,
      interfaces_with_rules: 1, rule_count: 1, shared_rule_count: 0, coverage: 1,
      interfaces: [{ interface_key: 'interface:Client', label: 'Client', kind: 'class', rule_count: 1 }],
      rules: [{
        atom_id: 'i1', surface: 'interface', text: 'SDK 调用前必须配置地址', rule_type: 'validation',
        role: 'local', groups: ['pkg.client'], source_interfaces: ['interface:Client'],
        evidence: [{ surface: 'interface', name: 'Client', module: 'pkg.client', file: 'pkg/client.py', line: 3, lines: [9] }],
      }],
    }],
    entries: [],
  },
  service_all: {
    rule_count: 1, invariant_count: 1, shared_rule_count: 0, local_rule_count: 0,
    group_count: 2, invariant_threshold: 2, coverage: 0.5,
    invariants: [{
      atom_id: 's1', surface: 'api', text: '所有接口必须校验租户', rule_type: 'authorization',
      role: 'invariant', group_count: 2, groups: ['order', 'user'],
      source_interfaces: ['GET|/order/list|list', 'GET|/user/info|info'], evidence: [],
    }],
    rules: [{
      atom_id: 's1', surface: 'api', text: '所有接口必须校验租户', rule_type: 'authorization',
      role: 'invariant', group_count: 2, groups: ['order', 'user'],
      source_interfaces: ['GET|/order/list|list', 'GET|/user/info|info'], evidence: [],
    }],
    groups: [],
  },
  quality: {
    merge_candidates: [{
      candidate_id: 'm1', surface: 'api', group_key: 'order', similarity: 0.91,
      atom_a: { text: '必须提供有效的 snapshot_id', source_interfaces: ['GET|/order/list|list'] },
      atom_b: { text: '必须提供有效的snapshot_id', source_interfaces: ['GET|/order/detail|detail'] },
    }],
    conflicts: [{
      conflict_id: 'c1', surface: 'api', group_key: 'order', kind: 'numeric_bound',
      status: 'open', detail: '`> 0` 与 `< 0` 无法同时满足',
      atom_a: { text: '订单金额必须大于 0', source_interfaces: ['GET|/order/list|list'] },
      atom_b: { text: '订单金额必须小于 0', source_interfaces: ['GET|/order/detail|detail'] },
    }],
    summary: { merge_candidate_count: 1, conflict_count: 1 },
  },
  integrations: {
    total: 1,
    cross_service_count: 1,
    by_kind: [{ kind: 'http', count: 1 }],
    by_target: [{ target: 'member-service', count: 1 }],
    items: [{
      integration_id: 'i1', kind: 'http', scope: 'cross_service', target: 'member-service',
      operation: 'GET /member/{id}', input_or_key: 'userId', result_usage: '校验会员',
      source_interface: 'GET|/order/list|list', method: 'GET', path: '/order/list',
      handler: 'list', file: 'Order.java', line: 10, evidence_lines: [12],
    }],
  },
}

function mountMap(requestImpl) {
  const api = {
    get: vi.fn(async () => MAP),
    request: requestImpl ? vi.fn(requestImpl) : vi.fn(async () => ({ ok: true })),
  }
  const wrapper = mount(RuleMap, {
    props: { snapshotId: 'snap-1' },
    global: { mocks: { $api: api } },
  })
  return { wrapper, api }
}

afterEach(() => { vi.restoreAllMocks() })

describe('business rule map', () => {
  it('renders service metrics and deduplicated rules', async () => {
    const { wrapper, api } = mountMap()
    await flushPromises()

    expect(api.get).toHaveBeenCalledWith('/api/rule-map', { snapshot_id: 'snap-1' })
    expect(wrapper.text()).toContain('67%')
    expect(wrapper.text()).toContain('订单金额必须大于 0')
    expect(wrapper.text()).toContain('共享')
  })

  it('filters rules by resource group and interface', async () => {
    const { wrapper } = mountMap()
    await flushPromises()

    const orderGroup = wrapper.findAll('button.rule-group').find(button => button.text().includes('order'))
    await orderGroup.trigger('click')
    expect(wrapper.text()).toContain('2 个接口')

    const cancelChip = wrapper.findAll('button.rule-interface').find(button => button.text().includes('/order/cancel'))
    await cancelChip.trigger('click')
    expect(wrapper.text()).toContain('只有管理员可以取消订单')
    expect(wrapper.text()).not.toContain('订单金额必须大于 0')
  })

  it('switches to public interface rules and groups by module', async () => {
    const { wrapper } = mountMap()
    await flushPromises()

    const tab = wrapper.findAll('button').find(button => button.text().includes('公开接口规则'))
    await tab.trigger('click')

    expect(wrapper.text()).toContain('SDK 调用前必须配置地址')
    expect(wrapper.text()).toContain('pkg.client')
    expect(wrapper.text()).toContain('Client')
  })

  it('lists conflicts and merge candidates and records a review decision', async () => {
    const { wrapper, api } = mountMap()
    await flushPromises()

    const tab = wrapper.findAll('button').find(button => button.text().includes('质量检查'))
    await tab.trigger('click')
    expect(wrapper.text()).toContain('订单金额必须大于 0')
    expect(wrapper.text()).toContain('相似度 91%')

    const accept = wrapper.findAll('button').find(button => button.text() === '接受差异')
    await accept.trigger('click')
    await flushPromises()

    const call = api.request.mock.calls.find(([path]) => path.includes('/api/rule-map/conflicts/c1'))
    expect(call[1].method).toBe('PATCH')
    expect(JSON.parse(call[1].body).status).toBe('accepted')
    expect(wrapper.text()).toContain('已接受')
  })

  it('shows service-level invariants and synthesizes service rules', async () => {
    const { wrapper } = mountMap(async (path) => {
      if (path.includes('/api/rule-map/service/synthesize')) {
        return {
          service_rules: [{
            statement: '所有接口必须校验租户', kind: 'invariant',
            source_rule_ids: ['s1'], rationale: '两处共享',
          }],
        }
      }
      return { ok: true }
    })
    await flushPromises()

    const tab = wrapper.findAll('button').find(button => button.text().includes('服务级规则'))
    await tab.trigger('click')
    expect(wrapper.text()).toContain('所有接口必须校验租户')
    expect(wrapper.text()).toContain('不变量')

    const synthesize = wrapper.findAll('button').find(button => button.text() === '生成服务级规则')
    await synthesize.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('服务级规则建议')
    expect(wrapper.text()).toContain('两处共享')
  })

  it('shows cross-service integration contracts', async () => {
    const { wrapper } = mountMap()
    await flushPromises()

    const tab = wrapper.findAll('button').find(button => button.text().includes('跨服务集成'))
    await tab.trigger('click')

    expect(wrapper.text()).toContain('member-service')
    expect(wrapper.text()).toContain('GET /member/{id}')
    expect(wrapper.text()).toContain('跨服务')
  })
})
