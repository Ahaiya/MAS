import { describe, expect, it } from 'vitest'

import { describeSource, statusBadge } from './verdict.js'

describe('最终分的来源文案', () => {
  it('双链同分才叫「双链同分」', () => {
    const verdict = describeSource('consensus', [4, 4])

    expect(verdict.label).toBe('双链同分')
    expect(verdict.tone).toBe('ok')
  })

  it('未触发仲裁但两位评委不同分：说实话，不叫「双链一致」', () => {
    // reconcile.py:70 在未触发仲裁时**直接取评委一的分**。真实数据里
    // 2025213289 的 A1-3 就是评委一 4、评委二 3 却标 consensus。
    const verdict = describeSource('consensus', [4, 3])

    expect(verdict.label).toBe('未达仲裁阈值 · 采信评委一')
    expect(verdict.tone).toBe('warn')
    expect(verdict.label).not.toContain('一致')
  })

  it('经仲裁的照实说', () => {
    expect(describeSource('adjudicated', [4, 2]).label).toBe('经仲裁')
  })

  it('拿不到双链数据时说「读不到」，不顺手安一个结论', () => {
    // 老格式产物（键 dimension_id、分数嵌在对象里）在这里筛不出链。
    // 安一个「未达仲裁阈值」上去，就是在编。
    const verdict = describeSource('consensus', [])

    expect(verdict.label).toBe('双链数据读不到')
    expect(verdict.tone).toBe('warn')
  })

  it('只拿到一条链也算读不到', () => {
    expect(describeSource('consensus', [4]).label).toBe('双链数据读不到')
  })
})

describe('列表徽标', () => {
  const row = (extra) => ({
    status: '待审核',
    evaluated: 7,
    reviewed: 0,
    total_dims: 7,
    flags: { adjudicated: false, failed_codes: 0, stale_rubric_dims: [], stale_review_dims: [] },
    ...extra,
  })

  it('评价中要带进度分数——不带分数的「评价中」在 7 个里完成 3 个时是在撒谎', () => {
    const badge = statusBadge(row({ status: '评价中', evaluated: 3 }))

    expect(badge.text).toBe('评价中 3/7')
  })

  it('审核中带的是已审的份数', () => {
    expect(statusBadge(row({ status: '审核中', reviewed: 4 })).text).toBe('审核中 4/7')
  })

  it('其余状态不硬凑分数', () => {
    expect(statusBadge(row({ status: '待解析', evaluated: 0 })).text).toBe('待解析')
  })

  it('异常是叠加标记，不替换主状态', () => {
    const badge = statusBadge(
      row({ status: '已定稿', flags: { ...row().flags, stale_rubric_dims: ['a1'] } }),
    )

    // 「已定稿 · 结果已过期」必须同时可见——用异常替换主状态的话，
    // 定稿会把过期这件事盖掉，而这恰恰是教师最需要看见的组合。
    expect(badge.text).toBe('已定稿')
    expect(badge.flags.map((f) => f.text)).toEqual(['量规已变 1'])
  })

  it('两种过期的文案分开：量规变了要重跑，分数变了要重新确认改判', () => {
    const badge = statusBadge(
      row({
        flags: { ...row().flags, stale_rubric_dims: ['a1'], stale_review_dims: ['a3'] },
      }),
    )

    expect(badge.flags.map((f) => f.text)).toEqual(['量规已变 1', '改判已失效 1'])
    expect(badge.flags[0].hint).toContain('重跑')
    expect(badge.flags[1].hint).toContain('重新确认')
  })

  it('部分失败与仲裁各自成标', () => {
    const badge = statusBadge(
      row({ flags: { ...row().flags, failed_codes: 2, adjudicated: true } }),
    )

    expect(badge.flags.map((f) => f.text)).toEqual(['评价部分失败 2', '经仲裁'])
  })
})
