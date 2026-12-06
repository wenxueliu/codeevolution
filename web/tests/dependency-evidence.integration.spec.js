import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import Knowledge from '../src/pages/Knowledge.vue'
import { setLocale } from '../src/i18n.js'

const REPORT = {
  api_contract: { endpoint_count: 0, endpoints: [] },
  module_topology: { module_count: 0 },
  core_entities: [],
  layer_violations: { violation_count: 0 },
  config_consumption: { files: [] },
  external_dependencies: {
    version: 2,
    categories: 2,
    total_dependencies: 2,
    sources: { code: 4, config: 6, manifest: 2, compose: 0 },
    config_files: 3,
    manifest_files: 1,
    by_category: [
      {
        category: 'database',
        dependency_count: 1,
        dependencies: [
          {
            label: 'MySQL',
            file_count: 2,
            files: ['src/main/resources/application.yml', 'pom.xml'],
            sources: { config: 2, manifest: 1 },
            config_keys: ['spring.datasource.url', 'spring.datasource.driver-class-name'],
            artifacts: ['com.mysql:mysql-connector-j 8.0.33'],
            evidence: [
              { source: 'config', file: 'src/main/resources/application.yml', line: 5, detail: 'spring.datasource.url = jdbc:mysql://db:3306/payments', key: 'spring.datasource.url' },
              { source: 'manifest', file: 'pom.xml', line: 6, detail: 'com.mysql:mysql-connector-j 8.0.33' },
            ],
          },
        ],
      },
      {
        category: 'cache',
        dependency_count: 1,
        dependencies: [
          {
            label: 'Redis',
            file_count: 2,
            files: ['src/main/resources/application.yml', 'src/main/java/RedisConfig.java'],
            sources: { code: 3, config: 1 },
            config_keys: ['spring.redis.host'],
            artifacts: [],
            evidence: [
              { source: 'config', file: 'src/main/resources/application.yml', line: 7, detail: 'spring.redis.host = ***', key: 'spring.redis.host' },
              { source: 'code', file: 'src/main/java/RedisConfig.java', line: 3, detail: 'org.springframework.data.redis.core.RedisTemplate' },
            ],
          },
        ],
      },
    ],
  },
}

function mountKnowledge() {
  const api = { get: vi.fn(async (path) => (path === '/api/knowledge' ? REPORT : {})) }
  return mount(Knowledge, {
    props: { repoName: 'payment-service' },
    global: {
      mocks: {
        $api: api,
        $route: { query: { snapshot_id: 'snap-1' } },
        $runAsync: async (task) => task(),
      },
    },
  })
}

async function openDependencies(wrapper) {
  const button = wrapper.findAll('.section-nav button').find(item =>
    ['外部依赖', 'External dependency'].some(label => item.text().includes(label)))
  expect(button).toBeTruthy()
  await button.trigger('click')
  await flushPromises()
}

afterEach(() => { vi.restoreAllMocks(); setLocale('zh') })

describe('external dependency evidence', () => {
  it('shows where each dependency was discovered, not just a file count', async () => {
    const wrapper = mountKnowledge()
    await flushPromises()
    await openDependencies(wrapper)

    const hint = wrapper.find('[data-testid="dependency-source-hint"]').text()
    expect(hint).toContain('4')
    expect(hint).toContain('6')
    expect(hint).toContain('2')

    const rows = wrapper.findAll('[data-testid="dependency-row"]')
    expect(rows).toHaveLength(2)

    const mysql = rows[0].text()
    expect(mysql).toContain('MySQL')
    expect(mysql).toContain('spring.datasource.url')
    expect(mysql).toContain('com.mysql:mysql-connector-j')
    expect(mysql).toContain('src/main/resources/application.yml:5')
    expect(mysql).not.toContain('prod-pass')

    const redis = rows[1].text()
    expect(redis).toContain('Redis')
    expect(redis).toContain('src/main/java/RedisConfig.java:3')
    expect(redis).toContain('spring.redis.host')

    const badges = rows[0].findAll('.dependency-source').map(badge => badge.text())
    expect(badges).toEqual(['配置', '构建清单'])
  })

  it('renders the dependency evidence labels in English too', async () => {
    setLocale('en')
    const wrapper = mountKnowledge()
    await flushPromises()
    await openDependencies(wrapper)

    expect(wrapper.text()).toContain('Evidence source')
    expect(wrapper.text()).toContain('Config key / dependency coordinate')
    expect(wrapper.text()).toContain('Evidence location')
  })
})
