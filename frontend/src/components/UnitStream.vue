<script setup>
/**
 * 左栏：学生原文的单元流，**带编号**。
 *
 * 编号锚点是证据的唯一表达方式（`CONTEXT.md`），所以这里显示的编号必须与产物里的
 * `unit_ids` 是同一套——它们都来自 `packages/` 下的 package.json，不是现推的。
 *
 * 联动：当前观测点引用的单元高亮；点单元号选中它；右上角的按钮直接增删证据。
 */
defineProps({
  units: { type: Array, required: true },
  highlighted: { type: Set, required: true },
  activeUnit: { type: [Number, null], default: null },
})
defineEmits(['pick', 'toggle-evidence'])
</script>

<template>
  <div class="stream">
    <div class="col-head">
      <span>学生原文</span>
      <span class="wb-hint">{{ units.length }} 个单元 · 高亮的是当前观测点的证据</span>
    </div>
    <div class="body">
      <div
        v-for="unit in units"
        :key="unit.id"
        class="unit"
        :class="{ evidence: highlighted.has(unit.id), active: activeUnit === unit.id }"
        @click="$emit('pick', unit.id)"
      >
        <div class="meta">
          <span class="id">[{{ unit.id }}]</span>
          <span class="type">{{ unit.type }}</span>
          <span class="wb-hint">第 {{ unit.page }} 页 · {{ unit.source_file }}</span>
          <span class="wb-spacer" />
          <el-button link size="small" @click.stop="$emit('toggle-evidence', unit.id)">
            {{ highlighted.has(unit.id) ? '移出证据' : '加为证据' }}
          </el-button>
        </div>
        <div class="markdown">{{ unit.markdown }}</div>
      </div>
      <el-empty v-if="!units.length" description="没有原文——这份提交还没解析过" :image-size="60" />
    </div>
  </div>
</template>

<style scoped>
.stream,
.body {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.stream {
  background: var(--el-bg-color);
}

.col-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  padding: 8px 12px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  font-weight: 600;
  flex: none;
}

.body {
  overflow: auto;
  padding: 8px 12px;
}

.unit {
  padding: 6px 8px;
  border-left: 3px solid transparent;
  border-radius: 4px;
  cursor: pointer;
}

.unit:hover {
  background: var(--el-fill-color-light);
}

.unit.evidence {
  border-left-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}

.unit.active {
  outline: 1px solid var(--el-color-primary);
}

.meta {
  display: flex;
  gap: 8px;
  align-items: center;
  font-size: 12px;
}

.id {
  font-weight: 600;
  color: var(--el-color-primary);
}

.type {
  color: var(--wb-muted);
}

.markdown {
  white-space: pre-wrap;
  font-size: 13px;
  line-height: 1.7;
}
</style>
