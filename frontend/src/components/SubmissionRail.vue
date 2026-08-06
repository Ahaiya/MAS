<script setup>
/**
 * 贴右边缘的提交切换栏：收起态是一列状态色点（一份提交一个，全班进度一眼可见），
 * hover 展开成面板，点击切换提交。
 *
 * **必须能钉住常驻**——纯 hover 在真用起来会很烦：鼠标从右栏挪回中栏的路上，
 * 面板会一路跟着开合。
 */
import { computed, ref } from 'vue'

import { statusBadge } from '@/lib/verdict.js'

const props = defineProps({
  rows: { type: Array, required: true },
  current: { type: String, required: true },
})
defineEmits(['switch'])

const pinned = ref(false)
const hovering = ref(false)
const pendingOnly = ref(true) // 与审核列表页同一个默认：进来就是干活的
const open = computed(() => pinned.value || hovering.value)

const decorated = computed(() => props.rows.map((row) => ({ ...row, badge: statusBadge(row) })))

/** 筛掉已定稿的，但**当前这份永远留着**——否则一定稿它就从栏里消失，人会以为切错了。 */
const listed = computed(() =>
  decorated.value.filter(
    (row) => !pendingOnly.value || row.status !== '已定稿' || row.submission === props.current,
  ),
)
</script>

<template>
  <aside
    class="rail"
    :class="{ open }"
    @mouseenter="hovering = true"
    @mouseleave="hovering = false"
  >
    <div class="pin">
      <el-button link size="small" @click="pinned = !pinned">{{ pinned ? '取消钉住' : '钉住' }}</el-button>
      <el-checkbox v-if="open" v-model="pendingOnly" size="small">仅看待审核</el-checkbox>
    </div>

    <!-- 收起态：一列状态色点，全班进度一眼可见 -->
    <div v-if="!open" class="dots">
      <span
        v-for="row in listed"
        :key="row.submission"
        class="dot"
        :class="[row.badge.tone, { current: row.submission === current }]"
        :title="`${row.submission} · ${row.badge.text}`"
      />
    </div>

    <div v-else class="list">
      <div
        v-for="row in listed"
        :key="row.submission"
        class="entry"
        :class="{ current: row.submission === current }"
        @click="$emit('switch', row.submission)"
      >
        <div class="line">
          <strong>{{ row.submission }}</strong>
          <span class="score">{{ row.score === null ? '未评' : row.score.toFixed(2) }}</span>
          <el-tag size="small" :type="row.badge.tone">{{ row.badge.text }}</el-tag>
        </div>
        <!-- 异常另起一行标橙：不挤进主状态那一行，也不替换它 -->
        <div v-if="row.badge.flags.length" class="flags">
          <span v-for="mark in row.badge.flags" :key="mark.kind">{{ mark.text }}</span>
        </div>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.rail {
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  width: 34px;
  background: var(--el-bg-color);
  border-left: 1px solid var(--el-border-color-light);
  transition: width 0.15s ease;
  overflow: hidden;
  z-index: 10;
}

.rail.open {
  width: 280px;
  overflow: auto;
  box-shadow: -4px 0 12px rgb(0 0 0 / 8%);
}

.pin {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-left: 8px;
  padding-right: 8px;
  text-align: center;
  padding: 4px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
  font-size: 12px;
}

.rail:not(.open) .pin {
  writing-mode: vertical-rl;
  height: 60px;
}

.dots {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 8px 0;
}

.dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--el-color-info);
}

.dot.success {
  background: var(--el-color-success);
}

.dot.warning {
  background: var(--el-color-warning);
}

.dot.primary {
  background: var(--el-color-primary);
}

.dot.current {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 2px;
}

.entry {
  padding: 8px 10px;
  cursor: pointer;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.entry:hover {
  background: var(--el-fill-color-light);
}

.entry.current {
  background: var(--el-color-primary-light-9);
}

.line {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.score {
  color: var(--wb-muted);
  font-size: 12px;
  margin-left: auto;
  margin-right: 6px;
}

.flags {
  margin-top: 4px;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  color: var(--el-color-warning);
  font-size: 12px;
}
</style>
