<script setup>
/**
 * 量规页：左侧一列二级指标，右侧编辑器。
 *
 * **新建给两个入口**：空白表单、从现有量规复制。`CONTEXT.md` 反对的是留一份会滞后的
 * 手写模板文件（曾有一份写着 5 级量表而真实量规是 4 级），不是反对空白表单——
 * 表单结构由代码保证与校验同步，不会滞后；「从现有复制」正是「要抄就抄一份正在跑的
 * 真量规」的界面化。
 */
import { onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import RubricEditor from '@/components/RubricEditor.vue'
import { api, attempt, reportError } from '@/lib/api.js'
import { blankRubric } from '@/lib/rubric.js'

const props = defineProps({ task: { type: String, required: true } })

const dims = ref([])
const current = ref('')
const rubric = ref(null)
const loading = ref(false)
// 新建/复制出来的量规还没落盘，切换到它时不能去后端拉——拉到的是 404，
// 一个错误提示加上刚填的表单被清空。
const unsaved = ref(false)

async function loadDims() {
  dims.value = (await attempt(api.listRubrics(props.task), [])) ?? []
  if (!current.value && dims.value.length) current.value = dims.value[0]
}

async function loadRubric(dim) {
  if (unsaved.value) {
    unsaved.value = false
    return
  }
  if (!dim) {
    rubric.value = null
    return
  }
  loading.value = true
  rubric.value = await attempt(api.getRubric(props.task, dim))
  loading.value = false
}

async function createBlank() {
  const dimId = await askDimId('新建空白量规')
  if (!dimId) return
  unsaved.value = true
  current.value = dimId
  rubric.value = blankRubric(dimId)
  if (!dims.value.includes(dimId)) dims.value = [...dims.value, dimId].sort()
}

async function copyFrom() {
  if (!rubric.value) return
  const dimId = await askDimId(`从 ${current.value} 复制`)
  if (!dimId) return
  // 复制的是「一份正在跑的真量规」，只换掉它的身份。
  const copy = { ...rubric.value, dim_id: dimId }
  unsaved.value = true
  current.value = dimId
  rubric.value = copy
  if (!dims.value.includes(dimId)) dims.value = [...dims.value, dimId].sort()
}

async function askDimId(title) {
  try {
    const { value } = await ElMessageBox.prompt(
      '二级指标 id，例如 a1、d3。它就是文件名 <dim_id>_rubric.yaml。',
      title,
      { inputPattern: /^[A-Za-z0-9_-]+$/, inputErrorMessage: '只允许字母、数字、下划线与连字符' },
    )
    return value.trim()
  } catch {
    return null // 教师取消了
  }
}

async function remove(dim) {
  const impact = await attempt(api.rubricImpact(props.task, dim), { count: 0 })
  try {
    await ElMessageBox.confirm(
      impact.count
        ? `这份量规下已经有 ${impact.count} 份提交跑出过结果（${impact.submissions_with_results.join('、')}）。` +
          '删除量规**不会动那些产物**——它们是花钱买来的历史。但挂在被删观测点上的教师改判会被标为孤儿、不再参与计算。'
        : '这份量规下还没有任何结果。',
      `删除量规 ${dim}？`,
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '算了' },
    )
  } catch {
    return
  }
  try {
    await api.deleteRubric(props.task, dim)
    ElMessage.success(`已删除 ${dim}`)
    if (current.value === dim) current.value = ''
    await loadDims()
    await loadRubric(current.value)
  } catch (error) {
    reportError(error)
  }
}

async function onSaved() {
  await loadDims()
  await loadRubric(current.value)
}

watch(current, loadRubric)
onMounted(loadDims) // current 从 '' 变成首个 dim，上面的 watch 会把它加载出来
</script>

<template>
  <div class="rubrics">
    <aside>
      <div class="wb-toolbar">
        <el-button size="small" @click="createBlank">空白新建</el-button>
        <el-button size="small" :disabled="!rubric" @click="copyFrom">从当前复制</el-button>
      </div>
      <el-menu :default-active="current" @select="current = $event">
        <el-menu-item v-for="dim in dims" :key="dim" :index="dim">
          <span>{{ dim }}</span>
          <el-button link type="danger" size="small" @click.stop="remove(dim)">删除</el-button>
        </el-menu-item>
      </el-menu>
      <el-empty v-if="!dims.length" description="还没有量规" :image-size="60" />
    </aside>

    <section>
      <el-skeleton v-if="loading" :rows="6" animated />
      <RubricEditor
        v-else-if="rubric"
        :key="current"
        :task="task"
        :dim="current"
        :model-value="rubric"
        @saved="onSaved"
      />
      <el-empty v-else description="选一份量规，或新建一份" />
    </section>
  </div>
</template>

<style scoped>
.rubrics {
  display: grid;
  grid-template-columns: 220px 1fr;
  gap: var(--wb-gap);
  padding: var(--wb-gap);
  align-items: start;
}

aside :deep(.el-menu-item) {
  display: flex;
  justify-content: space-between;
}
</style>
