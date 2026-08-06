import { describe, expect, it } from 'vitest'

import { buildManifest } from './manifest.js'

/** 模拟 webkitdirectory 选出来的文件：内层目录名＝学号。 */
function file(relativePath, size = 10) {
  return { name: relativePath.split('/').pop(), webkitRelativePath: relativePath, size }
}

describe('上传确认清单', () => {
  it('按内层目录名分组成提交', () => {
    const manifest = buildManifest([
      file('作业包/2025213289/报告.pdf'),
      file('作业包/2025213289/幻灯片.pptx'),
      file('作业包/2025213184/报告.pdf'),
    ])

    expect(manifest.submissions.map((s) => s.submission)).toEqual(['2025213184', '2025213289'])
    // 文件名按中文（拼音）排序：报告 b… 在 幻灯片 h… 前面
    expect(manifest.submissions[1].files.map((f) => f.name)).toEqual(['报告.pdf', '幻灯片.pptx'])
  })

  it('忽略垃圾文件并报数——忽略要可见，不静默', () => {
    const manifest = buildManifest([
      file('作业包/2025213289/报告.pdf'),
      file('作业包/__MACOSX/2025213289/._报告.pdf'),
      file('作业包/2025213289/.DS_Store'),
    ])

    expect(manifest.ignored).toBe(2)
    expect(manifest.submissions).toHaveLength(1)
    expect(manifest.submissions[0].files).toHaveLength(1)
  })

  it('同名文件在开跑前就标出来', () => {
    // parse_submission 会拒绝它：raw 按文件名落盘，同名会互相覆盖，
    // 得到「同一个文件被读了两遍」的包而编号照样连续、看不出问题。
    const manifest = buildManifest([
      file('作业包/2025213289/报告.pdf'),
      file('作业包/2025213289/附件/报告.pdf'),
    ])

    expect(manifest.submissions[0].problems).toContainEqual(
      expect.objectContaining({ kind: 'duplicate-filename' }),
    )
    expect(manifest.blocked).toBe(true)
  })

  it('学号非法要拦住——它会被拼进三处目录路径', () => {
    const manifest = buildManifest([file('作业包/学生 甲/报告.pdf')])

    expect(manifest.submissions[0].problems[0].kind).toBe('invalid-id')
    expect(manifest.blocked).toBe(true)
  })

  it('改掉非法学号之后清单就不再拦', () => {
    const manifest = buildManifest([file('作业包/学生 甲/报告.pdf')])
    const fixed = renameSubmission(manifest, '学生 甲', '2025213289')

    expect(fixed.submissions[0].problems).toEqual([])
    expect(fixed.blocked).toBe(false)
  })

  it('已存在于本任务下的学号只提示、不拦——追加还是覆盖由教师决定', () => {
    const manifest = buildManifest([file('作业包/2025213289/报告.pdf')], {
      existing: ['2025213289'],
    })

    expect(manifest.submissions[0].problems[0].kind).toBe('already-exists')
    expect(manifest.blocked).toBe(false)
  })

  it('剔除一份提交后它不再参与', () => {
    const manifest = buildManifest([
      file('作业包/2025213289/报告.pdf'),
      file('作业包/坏 学号/报告.pdf'),
    ])

    const kept = dropSubmission(manifest, '坏 学号')

    expect(kept.submissions.map((s) => s.submission)).toEqual(['2025213289'])
    expect(kept.blocked).toBe(false)
  })

  it('单层目录（直接选中一份提交的文件夹）也认得出学号', () => {
    const manifest = buildManifest([file('2025213289/报告.pdf')])

    expect(manifest.submissions[0].submission).toBe('2025213289')
  })
})

// 这两个动作在清单上就地发生（教师可改学号、可剔除），所以和 buildManifest 同一个模块
import { dropSubmission, renameSubmission } from './manifest.js'
