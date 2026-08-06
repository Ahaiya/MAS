<script setup>
/**
 * 批次进度。**进度按条目现算**（后端也不另存汇总计数），失败逐条可见。
 *
 * 中断（进程重启留下的）与中止（教师主动的）分开显示：对教师是不同的两件事，
 * 前者要重新发起，后者是他自己按的。
 */
import { computed } from 'vue'

const props = defineProps({ batch: { type: Object, required: true } })
defineEmits(['cancel', 'select-failed'])

const STATUS_TEXT = {
  running: '进行中',
  done: '已完成',
  canceled: '已中止',
  interrupted: '被中断（进程重启过，没有自动续跑）',
}

const progress = computed(() => props.batch.progress ?? {})
const finished = computed(
  () => (progress.value.done ?? 0) + (progress.value.failed ?? 0) + (progress.value.skipped ?? 0),
)
const percent = computed(() =>
  progress.value.total ? Math.round((finished.value / progress.value.total) * 100) : 0,
)
const failedItems = computed(() => (props.batch.items ?? []).filter((item) => item.state === 'failed'))

/** 按提交分组：教师关心的是「这个人跑完了几个指标」，不是一条条任务。 */
const bySubmission = computed(() => {
  const groups = new Map()
  for (const item of props.batch.items ?? []) {
    if (!groups.has(item.submission)) groups.set(item.submission, [])
    groups.get(item.submission).push(item)
  }
  return [...groups.entries()].map(([submission, items]) => ({
    submission,
    done: items.filter((i) => i.state === 'done' || i.state === 'skipped').length,
    failed: items.filter((i) => i.state === 'failed').length,
    total: items.length,
  }))
})
</script>

<template>
  <el-card class="batch" shadow="never">
    <div class="wb-toolbar">
      <strong>{{ batch.kind === 'parse' ? '解析' : '评价' }}批次</strong>
      <el-tag size="small" :type="batch.status === 'running' ? 'primary' : batch.status === 'done' ? 'success' : 'warning'">
        {{ STATUS_TEXT[batch.status] ?? batch.status }}
      </el-tag>
      <span class="wb-hint">
        并发上限 {{ batch.options?.max_workers }}（这就是同时在飞的任务数，不是它的倍数）
      </span>
      <span class="wb-spacer" />
      <el-button v-if="failedItems.length" size="small" @click="$emit('select-failed')">
        圈选失败的 {{ failedItems.length }} 条重新发起
      </el-button>
      <el-button v-if="batch.status === 'running'" size="small" type="danger" plain @click="$emit('cancel')">
        中止
      </el-button>
    </div>

    <el-progress :percentage="percent" :status="progress.failed ? 'exception' : undefined" />
    <div class="wb-hint">
      完成 {{ progress.done ?? 0 }} · 跳过 {{ progress.skipped ?? 0 }}（已有产物）·
      失败 {{ progress.failed ?? 0 }} · 共 {{ progress.total ?? 0 }}
    </div>

    <el-table :data="bySubmission" size="small" max-height="220" style="margin-top: 12px">
      <el-table-column prop="submission" label="学号" width="140" />
      <el-table-column label="进度" width="120">
        <template #default="{ row }">{{ row.done }}/{{ row.total }}</template>
      </el-table-column>
      <el-table-column label="失败">
        <template #default="{ row }">
          <span v-if="row.failed" class="failed">{{ row.failed }} 条</span>
          <span v-else class="wb-hint">—</span>
        </template>
      </el-table-column>
    </el-table>

    <el-collapse v-if="failedItems.length" style="margin-top: 8px">
      <el-collapse-item :title="`失败的 ${failedItems.length} 条（原因逐条在案）`">
        <div v-for="item in failedItems" :key="`${item.submission}-${item.dim}`" class="failure">
          <strong>{{ item.submission }}{{ item.dim ? ` / ${item.dim}` : '' }}</strong>
          <div class="wb-hint">{{ item.error }}</div>
        </div>
      </el-collapse-item>
    </el-collapse>
  </el-card>
</template>

<style scoped>
.batch {
  margin-top: var(--wb-gap);
}

.failed {
  color: var(--el-color-danger);
}

.failure {
  margin-bottom: 8px;
}
</style>
