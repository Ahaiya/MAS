<script setup>
/**
 * 工作区外壳：四页签（量规 / 评阅指引 / 材料与进度 / 审核）。
 *
 * 页签就是路由，不是本地 tab 状态——刷新、加书签、点浏览器后退都得对。
 */
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

const props = defineProps({ task: { type: String, required: true } })
const route = useRoute()
const router = useRouter()

const TABS = [
  { name: 'rubrics', label: '量规' },
  { name: 'guidance', label: '评阅指引' },
  { name: 'materials', label: '材料与进度' },
  { name: 'review', label: '审核' },
]

// 审核详情页是审核页签下的一层，页签仍然停在「审核」上。
const active = computed(() => (route.name === 'review-detail' ? 'review' : route.name))

function go(name) {
  router.push({ name, params: { task: props.task } })
}
</script>

<template>
  <div class="workspace">
    <header>
      <el-button link @click="router.push('/')">← 任务</el-button>
      <span class="task">{{ task }}</span>
      <el-tabs :model-value="active" class="tabs" @tab-change="go">
        <el-tab-pane v-for="tab in TABS" :key="tab.name" :label="tab.label" :name="tab.name" />
      </el-tabs>
    </header>
    <main>
      <router-view />
    </main>
  </div>
</template>

<style scoped>
.workspace {
  display: flex;
  flex-direction: column;
  height: 100vh;
}

header {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 0 16px;
  border-bottom: 1px solid var(--el-border-color-light);
  flex: none;
}

.task {
  font-weight: 600;
}

.tabs {
  margin-left: 12px;
}

header :deep(.el-tabs__header) {
  margin: 0;
}

header :deep(.el-tabs__nav-wrap::after) {
  display: none;
}

main {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
</style>
