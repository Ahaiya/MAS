<script setup>
/**
 * 审核列表。
 *
 * **默认视图＝仅看待审核**：教师进来就是干活的，已定稿的收起来。
 * **异常是叠加标记，不替换主状态**——「已定稿 · 量规已变」必须同时可见。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import { api, attempt, reportError } from '@/lib/api.js'
import { needsRerun, statusBadge } from '@/lib/verdict.js'

const props = defineProps({ task: { type: String, required: true } })
const router = useRouter()

const rows = ref([])
const loading = ref(true)
const filter = ref('pending') // 默认就是该动手的那些
const sortBy = ref('submission')
const selected = ref([])

const FILTERS = [
  { value: 'pending', label: '仅看待审核' },
  { value: 'adjudicated', label: '仅看经过仲裁的' },
  { value: 'rerun', label: '仅看有失败 / 已过期的' },
  { value: 'all', label: '全部' },
]

const decorated = computed(() =>
  rows.value.map((row) => ({ ...row, badge: statusBadge(row), rerun: needsRerun(row) })),
)

const visible = computed(() => {
  const list = decorated.value.filter((row) => {
    if (filter.value === 'all') return true
    if (filter.value === 'adjudicated') return row.flags?.adjudicated
    if (filter.value === 'rerun') return row.rerun
    // 待审核：评过了、还没定稿的
    return row.evaluated > 0 && row.status !== '已定稿'
  })
  return [...list].sort((a, b) =>
    sortBy.value === 'score'
      ? (a.evaluated || 0) - (b.evaluated || 0) || a.submission.localeCompare(b.submission)
      : a.submission.localeCompare(b.submission),
  )
})

async function load() {
  loading.value = true
  rows.value = (await attempt(api.listSubmissions(props.task), [])) ?? []
  loading.value = false
}

/** 「这批需要重跑而不是需要审」——圈上就能一次发起。 */
async function rerunSelected() {
  if (!selected.value.length) return
  try {
    await api.startBatch(props.task, { kind: 'eval', submissions: selected.value, force: true })
    ElMessage.success('已发起重新评价，去「材料与进度」页看进度')
  } catch (error) {
    reportError(error)
  }
}

onMounted(load)
</script>

<template>
  <div class="wb-page">
    <div class="wb-toolbar">
      <el-radio-group v-model="filter" size="small">
        <el-radio-button v-for="item in FILTERS" :key="item.value" :value="item.value">
          {{ item.label }}
        </el-radio-button>
      </el-radio-group>
      <el-select v-model="sortBy" size="small" style="width: 150px">
        <el-option label="按学号" value="submission" />
        <el-option label="按已评数" value="score" />
      </el-select>
      <span class="wb-spacer" />
      <el-button v-if="filter === 'rerun'" size="small" type="primary" :disabled="!selected.length" @click="rerunSelected">
        重新评价选中的 {{ selected.length }} 份
      </el-button>
      <el-button size="small" @click="load">刷新</el-button>
    </div>

    <el-skeleton v-if="loading" :rows="5" animated />
    <el-table
      v-else
      :data="visible"
      size="small"
      @selection-change="selected = $event.map((r) => r.submission)"
      @row-click="(row) => router.push({ name: 'review-detail', params: { task, submission: row.submission } })"
    >
      <el-table-column type="selection" width="44" />
      <el-table-column prop="submission" label="学号" width="150" />
      <el-table-column label="状态" width="360">
        <template #default="{ row }">
          <el-tag :type="row.badge.tone" size="small">{{ row.badge.text }}</el-tag>
          <!-- 叠加标记：不替换主状态，两者同时可见 -->
          <el-tooltip v-for="mark in row.badge.flags" :key="mark.kind" :content="mark.hint" placement="top">
            <el-tag :type="mark.tone" size="small" effect="plain" class="mark">{{ mark.text }}</el-tag>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="已评 / 已审" width="140">
        <template #default="{ row }">
          <span class="wb-hint">{{ row.evaluated }}/{{ row.total_dims }} · {{ row.reviewed }}/{{ row.total_dims }}</span>
        </template>
      </el-table-column>
      <el-table-column>
        <template #default="{ row }">
          <el-button link type="primary" size="small">审核 →</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-empty v-if="!loading && !visible.length" description="这个筛选下没有提交" />
  </div>
</template>

<style scoped>
.mark {
  margin-left: 6px;
}

:deep(.el-table__row) {
  cursor: pointer;
}
</style>
