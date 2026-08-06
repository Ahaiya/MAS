/**
 * 量规编辑器的纯逻辑：档数变化的影响、权重。
 *
 * **档数跟着 `scale.min/max` 走，不写死 4 档**。改档数是连锁变更：改大，每个观测点
 * 都凭空多出一档空锚点；改小，每个观测点第 N 档的文字会被删掉。后者必须把**将丢失的
 * 原文逐条列出来**再确认——只说「将删除 1 档」，教师看不见丢的是哪几句话。
 *
 * 这里全是纯函数，一律返回新对象、不改传进来的那份（编辑器里同一份量规会被反复试改）。
 * 校验规则一条也不在这里写：判定的唯一来源是后端的 `validate_rubric()`。
 */

/** 档位从高到低（界面上也是这个顺序：先看优秀档）。 */
export function ranksOf(scale) {
  const ranks = []
  for (let rank = Number(scale.max); rank >= Number(scale.min); rank -= 1) ranks.push(rank)
  return ranks
}

/**
 * 档数变化的影响。`losing` 是将被删掉的**原文逐条**（观测点锚点 + 档位标签）。
 */
export function describeScaleChange(rubric, nextScale) {
  const before = new Set(ranksOf(rubric.scale))
  const after = new Set(ranksOf(nextScale))
  const added = [...after].filter((rank) => !before.has(rank)).sort((a, b) => a - b)
  const removed = [...before].filter((rank) => !after.has(rank)).sort((a, b) => a - b)

  const losing = []
  for (const rank of removed) {
    for (const point of rubric.dimensions) {
      const text = point.anchors?.[rank]
      if (text) losing.push({ code: point.code, rank, kind: 'anchor', text })
    }
    const label = rubric.scale.levels?.[rank]
    if (label) losing.push({ code: null, rank, kind: 'level', text: label })
  }

  const count = rubric.dimensions.length
  const parts = []
  if (added.length) parts.push(`将为 ${count} 个观测点各新增第 ${added.join('、')} 档（空的，要逐条补写）`)
  if (removed.length) parts.push(`将删除第 ${removed.join('、')} 档，连同下面 ${losing.length} 段已写好的文字`)

  return {
    changed: added.length > 0 || removed.length > 0,
    added,
    removed,
    losing,
    summary: parts.join('；'),
  }
}

/** 应用新档数：旧档一字不动，新档留空（界面标红等教师填）。 */
export function applyScaleChange(rubric, nextScale) {
  const ranks = ranksOf(nextScale)
  const remap = (source) =>
    Object.fromEntries(ranks.map((rank) => [rank, source?.[rank] ?? '']))

  return {
    ...rubric,
    scale: { ...nextScale, levels: remap(rubric.scale.levels) },
    dimensions: rubric.dimensions.map((point) => ({ ...point, anchors: remap(point.anchors) })),
  }
}

export function weightSum(rubric) {
  return rubric.dimensions.reduce((total, point) => total + Number(point.weight || 0), 0)
}

/**
 * 均分权重。末位吃掉除不尽的余数——否则和会差 0.0001，而后端要求和为 1.0
 *（容差 1e-6），教师会看着一个「已经均分了」的表单被拒绝。
 */
export function evenWeights(rubric) {
  const count = rubric.dimensions.length
  if (!count) return rubric
  const each = Math.floor((1 / count) * 10000) / 10000
  const last = Math.round((1 - each * (count - 1)) * 10000) / 10000
  return {
    ...rubric,
    dimensions: rubric.dimensions.map((point, index) => ({
      ...point,
      weight: index === count - 1 ? last : each,
    })),
  }
}

/** 新建量规的空白起点。档位与锚点都留空，结构由代码保证与校验同步。 */
export function blankRubric(dimId) {
  return {
    dim_id: dimId,
    dim_name: '',
    indicator_description: '',
    scale: { min: 1, max: 4, levels: { 4: '', 3: '', 2: '', 1: '' } },
    dimensions: [],
  }
}

/** 新的观测点：档位跟当前量表走，不写死。 */
export function blankPoint(rubric, code) {
  return {
    code,
    name: '',
    weight: 0,
    anchors: Object.fromEntries(ranksOf(rubric.scale).map((rank) => [rank, ''])),
  }
}
