import { describe, expect, it } from 'vitest'

import { applyScaleChange, describeScaleChange, evenWeights, weightSum } from './rubric.js'

function rubric() {
  return {
    dim_id: 'a1',
    dim_name: 'A1 复杂问题的识别和界定',
    indicator_description: '考察识别关键变量的能力。',
    scale: { min: 1, max: 4, levels: { 4: '优秀', 3: '良好', 2: '合格', 1: '待改进' } },
    dimensions: [
      { code: 'A1-1', name: '观测点一', weight: 0.6, anchors: { 4: '四档', 3: '三档', 2: '二档', 1: '一档' } },
      { code: 'A1-2', name: '观测点二', weight: 0.4, anchors: { 4: '四', 3: '三', 2: '二', 1: '一' } },
    ],
  }
}

describe('档数变化', () => {
  it('改大：说清要给几个观测点各补哪几档', () => {
    const change = describeScaleChange(rubric(), { min: 1, max: 5 })

    expect(change.added).toEqual([5])
    expect(change.removed).toEqual([])
    expect(change.summary).toContain('2 个观测点')
    expect(change.summary).toContain('第 5 档')
    expect(change.losing).toEqual([])
  })

  it('改小：把将被删掉的锚点原文逐条列出来再确认', () => {
    const change = describeScaleChange(rubric(), { min: 1, max: 3 })

    expect(change.removed).toEqual([4])
    // 不能只说「将删除 1 档」——教师要看见丢的是哪几句话
    expect(change.losing).toEqual([
      { code: 'A1-1', rank: 4, kind: 'anchor', text: '四档' },
      { code: 'A1-2', rank: 4, kind: 'anchor', text: '四' },
      { code: null, rank: 4, kind: 'level', text: '优秀' },
    ])
  })

  it('档数没变时不惊动教师', () => {
    const change = describeScaleChange(rubric(), { min: 1, max: 4 })

    expect(change.changed).toBe(false)
    expect(change.losing).toEqual([])
  })

  it('改大后新档位是空的（标红等教师填），旧档一字不动', () => {
    const next = applyScaleChange(rubric(), { min: 1, max: 5 })

    expect(next.scale.max).toBe(5)
    expect(next.scale.levels[5]).toBe('')
    expect(next.dimensions[0].anchors[5]).toBe('')
    expect(next.dimensions[0].anchors[4]).toBe('四档')
  })

  it('改小再改回来，丢掉的文字不会自己回来——所以改小前必须确认', () => {
    const shrunk = applyScaleChange(rubric(), { min: 1, max: 3 })
    const restored = applyScaleChange(shrunk, { min: 1, max: 4 })

    expect(shrunk.dimensions[0].anchors[4]).toBeUndefined()
    expect(restored.dimensions[0].anchors[4]).toBe('')
  })

  it('不改原来那份', () => {
    const original = rubric()
    applyScaleChange(original, { min: 1, max: 5 })

    expect(original.scale.max).toBe(4)
  })
})

describe('权重', () => {
  it('实时和值', () => {
    expect(weightSum(rubric())).toBeCloseTo(1.0)
  })

  it('均分：观测点增删后最常见的操作', () => {
    const next = evenWeights({ ...rubric(), dimensions: [...rubric().dimensions, { code: 'A1-3', name: '三', weight: 0, anchors: {} }] })

    expect(next.dimensions.map((d) => d.weight)).toEqual([0.3333, 0.3333, 0.3334])
    expect(weightSum(next)).toBeCloseTo(1.0)
  })
})
