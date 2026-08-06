<script setup>
/**
 * 首屏：先选 task 再进工作区。
 *
 * **只做新建**。task id 同时是 `configs/`、`packages/`、`artifacts/` 三处的目录名，
 * 重命名是跨三处的数据迁移，删除会连带毁掉花过钱的解析产物——本期不开这个口子。
 */
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { api, attempt, reportError } from '@/lib/api.js'

const router = useRouter()
const tasks = ref([])
const loading = ref(true)
const creating = ref(false)
const newTask = ref('')

async function load() {
  loading.value = true
  tasks.value = (await attempt(api.listTasks(), [])) ?? []
  loading.value = false
}

async function create() {
  const id = newTask.value.trim()
  if (!id) return
  try {
    await api.createTask(id)
    creating.value = false
    newTask.value = ''
    await load()
    router.push(`/t/${id}/rubrics`)
  } catch (error) {
    reportError(error)
  }
}

onMounted(load)
</script>

<template>
  <div class="wb-page picker">
    <h1>MAS 教师工作台</h1>
    <p class="wb-hint">
      选一个任务进去：配量规与评阅指引 → 传材料 → 跑解析与评价 → 审核并改判。
    </p>

    <el-skeleton v-if="loading" :rows="3" animated />
    <template v-else>
      <el-empty v-if="!tasks.length" description="还没有任务，先新建一个" />
      <div v-else class="task-list">
        <el-card v-for="task in tasks" :key="task" shadow="hover" @click="router.push(`/t/${task}/rubrics`)">
          <div class="task-name">{{ task }}</div>
          <div class="wb-hint">configs/tasks/{{ task }}/</div>
        </el-card>
      </div>

      <div class="wb-toolbar" style="margin-top: 24px">
        <el-button v-if="!creating" type="primary" @click="creating = true">新建任务</el-button>
        <template v-else>
          <el-input
            v-model="newTask"
            placeholder="任务 id：字母、数字、下划线、连字符"
            style="width: 320px"
            @keyup.enter="create"
          />
          <el-button type="primary" @click="create">建立</el-button>
          <el-button @click="creating = false">取消</el-button>
        </template>
      </div>
      <p v-if="creating" class="wb-hint">
        任务 id 定下来就改不了：它同时是 configs/、packages/、artifacts/ 三处的目录名，
        改名是跨三处的数据迁移。想好再建。
      </p>
    </template>
  </div>
</template>

<style scoped>
.picker {
  max-width: 720px;
  margin: 48px auto;
}

.task-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 12px;
}

.task-list .el-card {
  cursor: pointer;
}

.task-name {
  font-size: 16px;
  font-weight: 600;
}
</style>
