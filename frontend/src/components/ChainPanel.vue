<script setup>
/**
 * 右栏：双链 + 单元详情。
 *
 * **双链默认只给分数与规模**（`评委一 4 · 选段 26 → 取证 19`），证据按需展开——
 * 一上来铺开两串编号，教师看到的是噪声不是信息。
 *
 * 单元详情回答的是「这一段被哪些观测点引用」——反查方向，与左栏的正查方向配成一对。
 */
import { computed } from 'vue'

const props = defineProps({
  point: { type: Object, default: null },
  units: { type: Array, required: true },
  activeUnit: { type: [Number, null], default: null },
  citedBy: { type: Array, default: () => [] },
})
defineEmits(['pick-unit'])

const RATER_LABEL = { rater_1: '评委一', rater_2: '评委二', rater_3: '仲裁者' }

const unit = computed(() => props.units.find((u) => u.id === props.activeUnit) ?? null)
</script>

<template>
  <div class="panel">
    <div class="col-head">双链与单元</div>
    <div class="body">
      <template v-if="point">
        <div class="section-title">{{ point.code }} 的两条链</div>
        <el-collapse>
          <el-collapse-item v-for="chain in point.chains" :key="chain.rater_id" :name="chain.rater_id">
            <template #title>
              <span class="chain-title">
                <strong>{{ RATER_LABEL[chain.rater_id] ?? chain.rater_id }} {{ chain.score }}</strong>
                <span class="wb-hint">
                  选段 {{ chain.selected_unit_ids?.length ?? 0 }} → 取证 {{ chain.evidence_unit_ids?.length ?? 0 }}
                </span>
              </span>
            </template>
            <div class="wb-hint" style="margin-bottom: 6px">判档理由</div>
            <div class="rationale">{{ chain.rationale }}</div>
            <div class="wb-hint" style="margin: 8px 0 4px">它引用的证据（点编号跳到原文）</div>
            <div class="ids">
              <el-tag
                v-for="id in chain.evidence_unit_ids"
                :key="id"
                size="small"
                effect="plain"
                class="id"
                @click="$emit('pick-unit', id)"
              >
                {{ id }}
              </el-tag>
            </div>
          </el-collapse-item>
        </el-collapse>
      </template>
      <el-empty v-else description="选一个观测点" :image-size="60" />

      <el-divider />

      <div class="section-title">单元详情</div>
      <template v-if="unit">
        <div class="wb-hint">
          [{{ unit.id }}] {{ unit.type }} · 第 {{ unit.page }} 页 · {{ unit.source_file }}
        </div>
        <div class="markdown">{{ unit.markdown }}</div>
        <div class="wb-hint" style="margin-top: 10px">被这些观测点引用</div>
        <div v-if="citedBy.length" class="ids">
          <el-tag v-for="cited in citedBy" :key="cited.code" size="small">{{ cited.code }}</el-tag>
        </div>
        <div v-else class="wb-hint">还没有观测点引用它。在左栏点「加为证据」即可挂到当前观测点上。</div>
      </template>
      <el-empty v-else description="在左栏点一个单元" :image-size="60" />
    </div>
  </div>
</template>

<style scoped>
.panel,
.body {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.panel {
  background: var(--el-bg-color);
}

.col-head {
  padding: 8px 12px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  font-weight: 600;
  flex: none;
}

.body {
  overflow: auto;
  padding: 8px 12px;
}

.section-title {
  font-weight: 600;
  margin-bottom: 6px;
}

.chain-title {
  display: flex;
  gap: 8px;
  align-items: baseline;
}

.rationale,
.markdown {
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
}

.ids {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.ids .id {
  cursor: pointer;
}
</style>
