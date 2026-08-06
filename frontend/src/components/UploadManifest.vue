<script setup>
/**
 * 上传确认清单：选文件夹 → 就地核对 → 确认后才真正上传。
 *
 * **开跑前就拦住**：学号非法、同名文件（`parse_submission` 会拒绝它，等跑起来才炸
 * 教师已经等了半天）。忽略掉的垃圾文件要**报数**，不静默。
 */
import { computed, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { api, reportError } from '@/lib/api.js'
import { buildManifest, dropSubmission, renameSubmission } from '@/lib/manifest.js'

const props = defineProps({
  task: { type: String, required: true },
  existing: { type: Array, default: () => [] },
})
const emit = defineEmits(['uploaded'])

const manifest = ref(null)
const uploading = ref(false)
const input = ref(null)
const editing = ref({})

const blocked = computed(() => manifest.value?.blocked ?? false)

function pick() {
  input.value.click()
}

function onFiles(event) {
  const files = [...event.target.files]
  manifest.value = files.length ? buildManifest(files, { existing: props.existing }) : null
  event.target.value = '' // 同一个文件夹能重选
}

function rename(from) {
  const to = (editing.value[from] ?? '').trim()
  if (!to || to === from) return
  manifest.value = renameSubmission(manifest.value, from, to, { existing: props.existing })
  delete editing.value[from]
}

function drop(submission) {
  manifest.value = dropSubmission(manifest.value, submission)
}

function severity(entry) {
  if (entry.problems.some((p) => p.kind !== 'already-exists')) return 'danger'
  return entry.problems.length ? 'warning' : ''
}

async function upload() {
  // 覆盖是不可逆的：原来那份材料找不回来。**不替教师决定**，问一次。
  const existing = manifest.value.submissions.filter((entry) =>
    entry.problems.some((problem) => problem.kind === 'already-exists'),
  )
  let replaceExisting = false
  if (existing.length) {
    try {
      await ElMessageBox.confirm(
        `这 ${existing.length} 份提交（${existing.map((e) => e.submission).join('、')}）在本任务下已经有材料了。` +
          '继续会用新文件覆盖同名的那些，原来那份找不回来。确认它们是同一个人的新版材料吗？',
        '要覆盖已有材料',
        { type: 'warning', confirmButtonText: '确认覆盖', cancelButtonText: '先剔除这几份' },
      )
      replaceExisting = true
    } catch {
      return
    }
  }

  uploading.value = true
  let done = 0
  try {
    for (const entry of manifest.value.submissions) {
      const isExisting = entry.problems.some((problem) => problem.kind === 'already-exists')
      await api.upload(props.task, entry.submission, entry.files, isExisting && replaceExisting)
      done += 1
    }
    ElMessage.success(`已上传 ${done} 份提交的材料`)
    manifest.value = null
    emit('uploaded')
  } catch (error) {
    reportError(error)
    if (done) ElMessage.warning(`前 ${done} 份已经传上去了，修好问题再传剩下的即可（同名会要求确认覆盖）。`)
  } finally {
    uploading.value = false
  }
}
</script>

<template>
  <div>
    <div class="wb-toolbar">
      <h3 class="wb-section-title" style="margin: 0">上传材料</h3>
      <el-button @click="pick">选择作业文件夹</el-button>
      <span class="wb-hint">内层目录名就是学号：<code>作业包/2025213289/报告.pdf</code></span>
      <input ref="input" type="file" webkitdirectory multiple hidden @change="onFiles" />
    </div>

    <template v-if="manifest">
      <div class="wb-toolbar">
        <el-tag size="small">识别到 {{ manifest.submissions.length }} 份提交</el-tag>
        <el-tag v-if="manifest.ignored" size="small" type="info">
          忽略了 {{ manifest.ignored }} 个文件（__MACOSX / .DS_Store / 隐藏文件）
        </el-tag>
        <el-tag v-if="blocked" size="small" type="danger">有问题必须先改，否则跑起来会失败</el-tag>
        <span class="wb-spacer" />
        <el-button @click="manifest = null">整包重来</el-button>
        <el-button type="primary" :disabled="blocked || !manifest.submissions.length" :loading="uploading" @click="upload">
          确认上传
        </el-button>
      </div>

      <el-table :data="manifest.submissions" size="small" max-height="360" :row-class-name="({ row }) => severity(row)">
        <el-table-column label="学号" width="220">
          <template #default="{ row }">
            <el-input
              v-if="editing[row.submission] !== undefined"
              v-model="editing[row.submission]"
              size="small"
              @keyup.enter="rename(row.submission)"
              @blur="rename(row.submission)"
            />
            <span v-else class="id" @click="editing[row.submission] = row.submission">
              {{ row.submission }} <el-button link size="small">改</el-button>
            </span>
          </template>
        </el-table-column>
        <el-table-column label="文件" width="90">
          <template #default="{ row }">{{ row.files.length }} 个</template>
        </el-table-column>
        <el-table-column label="文件名">
          <template #default="{ row }">
            <span class="wb-hint">{{ row.files.map((f) => f.name).join('、') }}</span>
          </template>
        </el-table-column>
        <el-table-column label="问题" width="360">
          <template #default="{ row }">
            <div v-for="problem in row.problems" :key="problem.kind" class="problem">
              {{ problem.message }}
            </div>
          </template>
        </el-table-column>
        <el-table-column width="70">
          <template #default="{ row }">
            <el-button link type="danger" size="small" @click="drop(row.submission)">剔除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </template>
  </div>
</template>

<style scoped>
.id {
  cursor: pointer;
}

.problem {
  color: var(--el-color-danger);
  font-size: 12px;
  line-height: 1.6;
}

:deep(.el-table .warning) {
  --el-table-tr-bg-color: var(--el-color-warning-light-9);
}

:deep(.el-table .danger) {
  --el-table-tr-bg-color: var(--el-color-danger-light-9);
}
</style>
