import { afterEach, describe, expect, it } from 'vitest'

import { locale, setLocale, t } from '../src/i18n.js'

afterEach(() => {
  setLocale('zh')
  window.localStorage.clear()
})

describe('web internationalization', () => {
  it('uses Chinese by default and supports interpolated messages', () => {
    setLocale('zh')
    expect(t('Graph View')).toBe('图谱视图')
    expect(t('选择 {name}', { name: 'mall' })).toBe('选择 mall')
  })

  it('switches the core navigation and page vocabulary to English', () => {
    setLocale('en')
    expect(locale.value).toBe('en')
    expect(t('知识中心')).toBe('Knowledge Center')
    expect(t('打开导航菜单')).toBe('Open navigation menu')
    expect(t('创建当前 View')).toBe('Create current view')
    expect(t('共 {count} 条', { count: 3 })).toBe('3 total')
  })

  it('translates the ADR backtest feedback messages', () => {
    setLocale('en')
    expect(t('回测失败：{message}', { message: 'boom' })).toBe('Backtest failed: boom')
    expect(t('回测结论')).toBe('Backtest verdict')
    expect(t('置信度')).toBe('Confidence')
    expect(t('批量回测（{count}）', { count: 2 })).toBe('Batch backtest (2)')
    expect(t('批量回测进度')).toBe('Batch backtest progress')
    expect(t('取消全部')).toBe('Cancel all')
    expect(t('回测完成：{verdict} · 置信度 {percent}%', { verdict: 'Consistent', percent: 88 }))
      .toBe('Backtest finished: Consistent · confidence 88%')
    expect(t('该提交还没有 ADR 草稿，无法回测。请先在操作列点击「生成」，生成成功后再运行回测。'))
      .toContain('Click "Generate"')

    setLocale('zh')
    expect(t('回测中...')).toBe('回测中...')
    expect(t('正在回测，请稍候...')).toBe('正在回测，请稍候...')
  })

  it('translates the agent backtest vocabulary', () => {
    setLocale('en')
    expect(t('回测 Agent')).toBe('Backtest agent')
    expect(t('取消回测')).toBe('Cancel backtest')
    expect(t('查看日志')).toBe('View log')
    expect(t('改用提示词回测')).toBe('Use prompt backtest')
    expect(t('Agent 回测中（{seconds}s）... · {status}', { seconds: 3, status: t('排队中') }))
      .toBe('Agent backtest running (3s)... · Queued')
    expect(t('回测已取消：{message}', { message: 'x' })).toBe('Backtest cancelled: x')

    setLocale('zh')
    expect(t('校验中')).toBe('校验中')
    expect(t('保存 Agent 设置')).toBe('保存 Agent 设置')
  })

  it('translates the structured layer editor', () => {
    setLocale('en')
    expect(t('结构化')).toBe('Editor')
    expect(t('依赖方向')).toBe('Dependency directions')
    expect(t('允许')).toBe('Allow')
    expect(t('禁止')).toBe('Deny')
    expect(t('默认')).toBe('Default')
    expect(t('严格模式')).toBe('Strict mode')
    expect(t('忽略层')).toBe('Ignored layers')
    expect(t('添加层')).toBe('Add layer')
    expect(t('删除层')).toBe('Delete layer')
    expect(t('查看源码')).toBe('View source')
    expect(t('加入基线')).toBe('Baseline')
    expect(t('允许该方向')).toBe('Allow this direction')
    expect(t('{count} 层 · {pairs} 个方向', { count: 2, pairs: 3 })).toBe('2 layer(s) · 3 direction(s)')
    expect(t('声明已保存并重新检查：{count} 条新增违规', { count: 4 }))
      .toBe('Declaration saved and re-checked: 4 new violation(s)')
    expect(t('已加入基线：{count} 对', { count: 2 })).toBe('Added to baseline: 2 pair(s)')

    setLocale('zh')
    expect(t('结构化')).toBe('结构化')
    expect(t('依赖方向')).toBe('依赖方向')
  })

  it('persists the selected locale for the next browser session', () => {
    setLocale('en')
    expect(window.localStorage.getItem('codeevolution:locale')).toBe('en')
  })
})
