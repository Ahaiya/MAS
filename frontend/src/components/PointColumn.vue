<script setup>
/**
 * 中栏：观测点。**量规锚点常驻不折叠**，当前分数那一档高亮——判档依据要一直在眼前，
 * 折起来教师就会凭印象改分。
 *
 * 改分之后：就地显示「原判 4 → 3」，并把评语标成「与新分数不一致」——评语正文里
 * 写死了分数（「你的表现非常出色，达到了优秀水平」），改分不改评语就是自相矛盾。
 * **不自动重写评语**：那是拿模型去圆模型的谎，教师自己改。
 */
import { computed } from 'vue'

import { describeSource } from '@/lib/verdict.js'

const props = defineProps({
  points: { type: Array, required: true },
  // 量规原件：锚点与档位标签只有它有，产物里没有这一层
  rubric: { type: Object, default: null },
  activeCode: { type: String, default: '' },
})
const emit = defineEmits(['pick', 'change'])

/** 该观测点的锚点行（档位从高到低），带档位标签。量规里没有它就不渲染。 */
function anchorsOf(point) {
  const entry = props.rubric?.dimensions?.find((d) => d.code === point.code)
  if (!entry?.anchors) return null
  return Object.keys(entry.anchors)
    .map(Number)
    .sort((a, b) => b - a)
    .map((rank) => ({
      rank,
      label: props.rubric?.scale?.levels?.[rank] ?? '',
      text: entry.anchors[rank],
    }))
}

const verdicts = computed(() =>
  Object.fromEntries(
    props.points.map((point) => [
      point.code,
      describeSource(
        point.machine?.source,
        point.chains.map((chain) => chain.score),
      ),
    ]),
  ),
)

/** 可选分值就是量表的档位——不写死 1..5，档数跟着量规走。 */
function scoreOptions() {
  const min = Number(props.rubric?.scale?.min ?? 1)
  const max = Number(props.rubric?.scale?.max ?? 5)
  return Array.from({ length: max - min + 1 }, (_, i) => max - i)
}

function changeScore(point, value) {
  emit('change', point.code, { score: Number(value) })
}

function changeFeedback(point, value) {
  emit('change', point.code, { feedback: value })
}
</script>

<template>
  <div class="points">
    <div class="col-head">观测点</div>
    <div class="body">
      <el-card
        v-for="point in points"
        :key="point.code"
        class="point"
        :class="{ active: point.code === activeCode }"
        shadow="never"
        @click="$emit('pick', point.code)"
      >
        <div class="row">
          <strong>{{ point.code }}</strong>
          <el-select :model-value="point.score" size="small" style="width: 84px" @change="changeScore(point, $event)">
            <el-option v-for="value in scoreOptions()" :key="value" :label="value" :value="value" />
          </el-select>
          <span v-if="point.scoreFrom !== null" class="changed">原判 {{ point.scoreFrom }} → {{ point.score }}</span>
          <span class="wb-spacer" />
          <el-tooltip :content="verdicts[point.code].hint" placement="top">
            <el-tag size="small" :type="verdicts[point.code].tone === 'warn' ? 'warning' : 'success'" effect="plain">
              {{ verdicts[point.code].label }}
            </el-tag>
          </el-tooltip>
        </div>

        <div class="row wb-hint">
          证据 {{ point.unitIds?.length ?? 0 }} 个
          <span v-if="point.unitIdsOverridden" class="changed">（教师改过）</span>
          · 在左栏点单元即可增删
        </div>

        <!-- 锚点常驻：当前分数那一档高亮 -->
        <div v-if="anchorsOf(point)" class="anchors">
          <div
            v-for="anchor in anchorsOf(point)"
            :key="anchor.rank"
            class="anchor"
            :class="{ current: anchor.rank === Number(point.score) }"
          >
            <span class="rank">{{ anchor.rank }}</span>
            <span><em v-if="anchor.label">{{ anchor.label }}　</em>{{ anchor.text }}</span>
          </div>
        </div>

        <el-alert
          v-if="point.scoreFrom !== null && !point.feedbackOverridden"
          type="warning"
          :closable="false"
          show-icon
          class="mismatch"
        >
          评语与新分数不一致：正文里写死了原来那个分，改分不改评语就是自相矛盾。请自己改一句——
          系统不替你重写。
        </el-alert>

        <el-input
          :model-value="point.feedback"
          type="textarea"
          :rows="4"
          class="feedback"
          @change="changeFeedback(point, $event)"
        />
      </el-card>
      <el-empty v-if="!points.length" description="这个二级指标还没有结果" :image-size="60" />
    </div>
  </div>
</template>

<style scoped>
.points,
.body {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.points {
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
  padding: 8px;
}

.point {
  margin-bottom: 10px;
  cursor: pointer;
}

.point.active {
  border-color: var(--el-color-primary);
}

.row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.changed {
  color: var(--el-color-warning);
  font-size: 12px;
}

.anchors {
  font-size: 12px;
  line-height: 1.6;
  margin: 6px 0;
}

.anchor {
  display: flex;
  gap: 6px;
  padding: 2px 4px;
  border-radius: 3px;
  color: var(--wb-muted);
}

.anchor.current {
  background: var(--el-color-primary-light-9);
  color: var(--el-text-color-primary);
  font-weight: 600;
}

.rank {
  flex: none;
  width: 16px;
}

.mismatch {
  margin: 6px 0;
}

.feedback {
  margin-top: 4px;
}
</style>
