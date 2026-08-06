/**
 * 上传确认清单：在**浏览器端**算。
 *
 * `webkitdirectory` 上传时浏览器拿得到每个文件的相对路径，所以「识别到哪些提交、
 * 哪些异常、忽略了几个」在这边就能算出来，省掉服务端的暂存区与「暂存了但没确认」
 * 这种中间态。服务端仍会独立复核一遍——前端的清单只是引导。
 *
 * **内层目录名＝学号**。异常分两级：`blocked` 的（学号非法、同名文件）开跑前就拦住；
 * 只提示的（学号已存在）由教师决定追加还是覆盖。
 */

// 与后端 `workbench/paths.py` 的 SAFE_ID 保持一致。写死在这里是有意的：
// 它只是引导，判定的唯一来源仍是后端入口。
const SAFE_ID = /^[A-Za-z0-9_-]+$/

const IGNORED_NAMES = new Set(['.DS_Store', 'Thumbs.db'])
const IGNORED_DIRS = new Set(['__MACOSX'])

// 这两类必须在开跑前拦住；`already-exists` 只提示。
const BLOCKING_PROBLEMS = new Set(['invalid-id', 'duplicate-filename'])

function isIgnored(relativePath) {
  const parts = relativePath.split('/')
  const name = parts[parts.length - 1]
  return (
    IGNORED_NAMES.has(name) ||
    name.startsWith('.') ||
    parts.some((part) => IGNORED_DIRS.has(part)) ||
    parts.slice(0, -1).some((part) => part.startsWith('.'))
  )
}

/**
 * 从相对路径里取学号：**紧挨着文件的那一层目录之上**的最外层不算，
 * 取的是「作业包/<学号>/……」里的 <学号>。只选中一份提交的文件夹时路径是
 * 「<学号>/报告.pdf」，此时第一段就是学号。
 */
function submissionOf(relativePath) {
  const parts = relativePath.split('/')
  if (parts.length <= 1) return ''
  return parts.length === 2 ? parts[0] : parts[1]
}

function problemsFor(submission, files, existing) {
  const problems = []
  if (!SAFE_ID.test(submission)) {
    problems.push({
      kind: 'invalid-id',
      message: `学号「${submission}」不合法：只允许字母、数字、下划线与连字符。它会被拼进 configs/、packages/、artifacts/ 三处目录名。`,
    })
  }

  const seen = new Map()
  for (const file of files) seen.set(file.name, (seen.get(file.name) ?? 0) + 1)
  const duplicates = [...seen.entries()].filter(([, count]) => count > 1).map(([name]) => name)
  if (duplicates.length) {
    problems.push({
      kind: 'duplicate-filename',
      message: `有同名文件：${duplicates.join('、')}。解析原件按文件名落盘，同名会互相覆盖——请先改名。`,
    })
  }

  if (existing.includes(submission)) {
    problems.push({
      kind: 'already-exists',
      message: '本任务下已经有这个学号了。继续会追加/覆盖同名文件，请确认是不是同一个人。',
    })
  }
  return problems
}

/** 只重算 `blocked`；`ignored` 由调用方带过来（它是文件层面的事，与提交无关）。 */
function recount(submissions) {
  return {
    submissions,
    blocked: submissions.some((entry) =>
      entry.problems.some((problem) => BLOCKING_PROBLEMS.has(problem.kind)),
    ),
  }
}

/**
 * @param {Array<{name: string, webkitRelativePath: string, size: number}>} files
 * @param {{existing?: string[]}} options 本任务下已有的学号，用来提示重复
 */
export function buildManifest(files, { existing = [] } = {}) {
  const kept = files.filter((file) => !isIgnored(file.webkitRelativePath || file.name))
  const ignored = files.length - kept.length

  const grouped = new Map()
  for (const file of kept) {
    const submission = submissionOf(file.webkitRelativePath || file.name)
    if (!grouped.has(submission)) grouped.set(submission, [])
    grouped.get(submission).push(file)
  }

  const submissions = [...grouped.entries()]
    .map(([submission, entries]) => ({
      submission,
      files: [...entries].sort((a, b) => a.name.localeCompare(b.name, 'zh')),
      problems: problemsFor(submission, entries, existing),
    }))
    .sort((a, b) => a.submission.localeCompare(b.submission, 'zh'))

  return { ...recount(submissions), ignored }
}

/** 教师就地改学号（清单上最常见的修法）。返回新清单，不改原来那份。 */
export function renameSubmission(manifest, from, to, { existing = [] } = {}) {
  const submissions = manifest.submissions.map((entry) =>
    entry.submission === from
      ? { ...entry, submission: to, problems: problemsFor(to, entry.files, existing) }
      : entry,
  )
  return { ...recount(submissions), ignored: manifest.ignored }
}

/** 剔除某份提交（整包重来之外的另一条出路）。 */
export function dropSubmission(manifest, submission) {
  const submissions = manifest.submissions.filter((entry) => entry.submission !== submission)
  return { ...recount(submissions), ignored: manifest.ignored }
}
