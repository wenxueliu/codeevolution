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
    expect(t('回测完成：{verdict} · 置信度 {percent}%', { verdict: 'Consistent', percent: 88 }))
      .toBe('Backtest finished: Consistent · confidence 88%')
    expect(t('该提交还没有 ADR 草稿，无法回测。请先在操作列点击「生成」，生成成功后再运行回测。'))
      .toContain('Click "Generate"')

    setLocale('zh')
    expect(t('回测中...')).toBe('回测中...')
    expect(t('正在回测，请稍候...')).toBe('正在回测，请稍候...')
  })

  it('persists the selected locale for the next browser session', () => {
    setLocale('en')
    expect(window.localStorage.getItem('codeevolution:locale')).toBe('en')
  })
})
