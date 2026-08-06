/**
 * 界面上「这个分是怎么来的」与「这份提交现在什么状态」的措辞。
 *
 * 措辞集中在这里而不是散在模板里，因为其中一条是**会说谎的**：
 * `source: consensus` **不等于双链一致**。`src/agents/reconcile.py:70` 在未触发
 * 仲裁时直接取评委一的分——真实数据里 2025213289 的 A1-3 就是评委一 4、评委二 3
 * 却标 consensus。界面必须据实说「未达仲裁阈值 · 采信评委一」。
 */

/**
 * @param {string} source `feedback.json` 的 `source` 字段
 * @param {number[]} chainScores 两条链各自的分（拿不到就传空数组）
 */
export function describeSource(source, chainScores = []) {
  if (source === 'adjudicated') {
    return { label: '经仲裁', tone: 'ok', hint: '双链分歧触发了仲裁，这个分是仲裁者看完双方证据后判的。' }
  }
  const [first, second] = chainScores
  if (chainScores.length < 2) {
    // 老格式产物（键 dimension_id、分数嵌在对象里）在这里筛不出链。
    // 那就说「读不到」，不能顺手安一个结论——那是在编。
    return {
      label: '双链数据读不到',
      tone: 'warn',
      hint: 'rater_chains.json 缺失或是重构前的老格式，无法判断两位评委是否同分。重新评价一次即可。',
    }
  }
  if (first === second) {
    return { label: '双链同分', tone: 'ok', hint: '两位评委各自独立打出了同一个分。' }
  }
  // 分歧存在但没到仲裁阈值——这时候取的就是评委一的分，别说成「一致」。
  return {
    label: '未达仲裁阈值 · 采信评委一',
    tone: 'warn',
    hint: '两位评委给的分不同，但差距没达到仲裁阈值，系统直接采信了评委一。这类分值得重点复核。',
  }
}

/** 主状态里带进度分数的那两个：不带分数的「评价中」在 7 个里完成 3 个时是在撒谎。 */
const PROGRESS_STATUSES = {
  评价中: (row) => `评价中 ${row.evaluated}/${row.total_dims}`,
  审核中: (row) => `审核中 ${row.reviewed}/${row.total_dims}`,
}

const STATUS_TONE = {
  待解析: 'info',
  已解析: 'info',
  评价中: 'primary',
  待审核: 'warning',
  审核中: 'primary',
  已定稿: 'success',
}

/**
 * 一个主状态 + 若干**叠加**标记。异常不替换主状态：
 *「已定稿 · 结果已过期」必须能同时显示，否则定稿会把过期这件事盖掉，
 * 而这恰恰是教师最需要看见的组合。
 */
export function statusBadge(row) {
  const flags = row.flags ?? {}
  const marks = []

  if ((flags.stale_rubric_dims ?? []).length) {
    marks.push({
      kind: 'stale-rubric',
      text: `量规已变 ${flags.stale_rubric_dims.length}`,
      tone: 'danger',
      hint: '这些二级指标的结果是旧量规跑出来的，需要重跑。',
    })
  }
  if ((flags.stale_review_dims ?? []).length) {
    marks.push({
      kind: 'stale-review',
      text: `改判已失效 ${flags.stale_review_dims.length}`,
      tone: 'danger',
      hint: '重跑过了，分数变了，你在这些二级指标上的改判要重新确认。',
    })
  }
  if (flags.failed_codes) {
    marks.push({
      kind: 'failed',
      text: `评价部分失败 ${flags.failed_codes}`,
      tone: 'danger',
      hint: '有观测点没评出来（模型报错/超时/证据越界）。重新发起评价会补跑它们。',
    })
  }
  if ((flags.broken_rubric_dims ?? []).length) {
    marks.push({
      kind: 'broken-rubric',
      text: `量规读不出来 ${flags.broken_rubric_dims.length}`,
      tone: 'danger',
      hint: '这些量规文件当前是坏的，先去「量规」页修好它。',
    })
  }
  if ((flags.unreadable_artifacts ?? []).length) {
    marks.push({
      kind: 'unreadable',
      text: `产物读不出来 ${flags.unreadable_artifacts.length}`,
      tone: 'danger',
      hint: '有产物文件不是合法 JSON（多半是跑到一半被打断），重新评价即可。',
    })
  }
  if (flags.adjudicated) {
    marks.push({
      kind: 'adjudicated',
      text: '经仲裁',
      tone: 'warning',
      hint: '有观测点是仲裁出来的分，值得重点复核。',
    })
  }

  const render = PROGRESS_STATUSES[row.status]
  return {
    text: render ? render(row) : row.status,
    tone: STATUS_TONE[row.status] ?? 'info',
    flags: marks,
  }
}

/** 列表筛选：这份提交是不是「需要重跑」而不是「需要审」。 */
export function needsRerun(row) {
  const flags = row.flags ?? {}
  return Boolean(
    flags.failed_codes ||
      (flags.stale_rubric_dims ?? []).length ||
      (flags.stale_review_dims ?? []).length,
  )
}
