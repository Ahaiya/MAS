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
const open = computed(() => pinned.value || hovering.value)

const decorated = computed(() => props.rows.map((row) => ({ ...row, badge: statusBadge(row) })))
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
    </div>

    <!-- 收起态：一列状态色点，全班进度一眼可见 -->
    <div v-if="!open" class="dots">
      <span
        v-for="row in decorated"
        :key="row.submission"
        class="dot"
        :class="[row.badge.tone, { current: row.submission === current }]"
        :title="`${row.submission} · ${row.badge.text}`"
      />
    </div>

    <div v-else class="list">
      <div
        v-for="row in decorated"
        :key="row.submission"
        class="entry"
        :class="{ current: row.submission === current }"
        @click="$emit('switch', row.submission)"
      >
        <div class="line">
          <strong>{{ row.submission }}</strong>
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

.flags {
  margin-top: 4px;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  color: var(--el-color-warning);
  font-size: 12px;
}
</style>
