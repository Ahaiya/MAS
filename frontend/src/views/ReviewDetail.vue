<script setup>
/**
 * 单份提交的审核详情：**三栏并置**（原文｜观测点｜双链与单元详情）+ 贴右边缘的提交切换栏。
 *
 * 三向联动：点观测点 → 左栏高亮它的证据；点单元 → 右栏显示单元全文与「被哪些观测点引用」；
 * 在原文里增删证据 → 直接写覆盖项。
 *
 * **汇总分实时现算**，用的是后端返回的现算值（加权是引擎的知识，前端不另写一份）。
 * 改分后先本地算给教师看，落盘后以后端的值为准。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import ChainPanel from '@/components/ChainPanel.vue'
import PointColumn from '@/components/PointColumn.vue'
import SubmissionRail from '@/components/SubmissionRail.vue'
import UnitStream from '@/components/UnitStream.vue'
import { api, attempt, reportError } from '@/lib/api.js'

const props = defineProps({
  task: { type: String, required: true },
  submission: { type: String, required: true },
})
const router = useRouter()

const evaluation = ref(null)
const rubric = ref(null)
const units = ref([])
const rows = ref([])
const activeDim = ref('')
const activeCode = ref('')
const activeUnit = ref(null)
const loading = ref(true)

const dimIds = computed(() => Object.keys(evaluation.value?.dims ?? {}))
const dim = computed(() => evaluation.value?.dims?.[activeDim.value] ?? null)

/** 当前 dim 下每个观测点的机器判 + 教师覆盖，合成一份给中栏用。 */
const points = computed(() => {
  if (!dim.value) return []
  const machine = dim.value.feedback?.dimensions ?? {}
  const overrides = dim.value.overrides ?? {}
  return Object.entries(machine).map(([code, entry]) => {
    const override = overrides[code] ?? {}
    return {
      code,
      machine: entry,
      score: override.score ? override.score.to : entry.final_score,
      scoreFrom: override.score ? override.score.from : null,
      feedback: override.feedback ? override.feedback.to : entry.feedback,
      feedbackOverridden: Boolean(override.feedback),
      unitIds: override.unit_ids ? override.unit_ids.to : entry.unit_ids,
      unitIdsOverridden: Boolean(override.unit_ids),
      chains: (dim.value.rater_chains?.chains ?? []).filter((c) => c.code === code),
    }
  })
})

const activePoint = computed(() => points.value.find((p) => p.code === activeCode.value) ?? null)

/** 左栏高亮：当前观测点引用的单元。 */
const highlighted = computed(() => new Set(activePoint.value?.unitIds ?? []))

/** 点了某个单元时，反查它被哪些观测点引用。 */
const citedBy = computed(() =>
  activeUnit.value === null
    ? []
    : points.value.filter((point) => point.unitIds?.includes(activeUnit.value)),
)

/** 顶栏的二级指标分：有覆盖时标「已含教师改判」。 */
const dimScore = computed(() => {
  if (!dim.value) return null
  return { value: dim.value.score, overridden: dim.value.has_overrides }
})

async function load() {
  loading.value = true
  const [view, pkg, list] = await Promise.all([
    attempt(api.getEvaluation(props.task, props.submission)),
    attempt(api.getPackage(props.task, props.submission), { units: [] }),
    attempt(api.listSubmissions(props.task), []),
  ])
  evaluation.value = view
  units.value = pkg?.units ?? []
  rows.value = list ?? []
  const dims = Object.keys(view?.dims ?? {})
  activeDim.value = dims.includes(activeDim.value) ? activeDim.value : (dims[0] ?? '')
  await loadRubric()
  activeCode.value = points.value[0]?.code ?? ''
  activeUnit.value = null
  loading.value = false
}

/** 锚点从**量规**来，不从产物来：产物里没有这一层，而判档依据必须一直在教师眼前。 */
async function loadRubric() {
  rubric.value = activeDim.value ? await attempt(api.getRubric(props.task, activeDim.value)) : null
}

/** 覆盖项一律经后端落盘：只有后端写 review.json。 */
async function saveOverride(code, changes) {
  const existing = dim.value?.overrides?.[code] ?? {}
  const merged = {
    ...Object.fromEntries(Object.entries(existing).map(([field, entry]) => [field, entry.to])),
    ...changes,
  }
  try {
    await api.saveReview(props.task, props.submission, activeDim.value, { [code]: merged })
    evaluation.value = await api.getEvaluation(props.task, props.submission)
  } catch (error) {
    reportError(error)
  }
}

function toggleEvidence(unitId) {
  if (!activePoint.value) return
  const current = activePoint.value.unitIds ?? []
  const next = current.includes(unitId)
    ? current.filter((id) => id !== unitId)
    : [...current, unitId].sort((a, b) => a - b)
  saveOverride(activePoint.value.code, { unit_ids: next })
}

async function finalize() {
  const missing = (rows.value.find((r) => r.submission === props.submission)?.total_dims ?? 0) - dimIds.value.length
  const missingDims = evaluation.value?.missing_dims ?? []
  try {
    await ElMessageBox.confirm(
      missing > 0
        ? `这份提交有 ${missing} 个二级指标没有评价结果。定稿会把缺失项记进 review.json——` +
          '导出成绩表时据此标出哪些列是空的，不会让「缺了两项」静默变成一个看不出来的低分。'
        : '定稿是对整份提交按一次。之后再改会回到草稿状态。',
      '定稿',
      { type: missing > 0 ? 'warning' : 'info', confirmButtonText: '定稿', cancelButtonText: '再看看' },
    )
  } catch {
    return
  }
  try {
    // 缺哪几个由后端说了算，这里把它算出来的那份原样确认回去。
    const allDims = await api.listRubrics(props.task)
    await api.finalize(props.task, props.submission, allDims.filter((d) => !dimIds.value.includes(d)))
    ElMessage.success('已定稿')
    await load()
  } catch (error) {
    reportError(error)
  }
}

async function reapplyStale() {
  const result = await attempt(api.reapply(props.task, props.submission, activeDim.value))
  if (!result) return
  if (result.dropped_evidence_codes.length) {
    ElMessage.warning(
      `重新解析过，${result.dropped_evidence_codes.join('、')} 的证据覆盖已作废——那些编号现在可能指着别的内容。分数与评语的改判还在。`,
    )
  } else {
    ElMessage.success('旧改判已重施到当前结果上')
  }
  await load()
}

watch(() => props.submission, load)
watch(activeDim, async () => {
  await loadRubric()
  activeCode.value = points.value[0]?.code ?? ''
  activeUnit.value = null
})
onMounted(load)
</script>

<template>
  <div class="detail">
    <div class="head">
      <el-button link @click="router.push({ name: 'review', params: { task } })">← 列表</el-button>
      <strong>{{ submission }}</strong>
      <el-select v-model="activeDim" size="small" style="width: 120px">
        <el-option v-for="id in dimIds" :key="id" :label="id" :value="id" />
      </el-select>
      <template v-if="dimScore">
        <el-tag size="small" type="primary">
          {{ activeDim }} 分：{{ dimScore.value?.toFixed(2) }}
        </el-tag>
        <el-tag v-if="dimScore.overridden" size="small" type="warning" effect="plain">已含教师改判</el-tag>
      </template>

      <!-- 两种过期的原因分开说：一个要重跑，一个要重新确认改判 -->
      <el-tag v-if="dim?.stale_rubric" size="small" type="danger">
        量规已变 · 这份结果是旧量规跑的，需要重跑
      </el-tag>
      <template v-if="dim?.stale_scores">
        <el-tag size="small" type="danger">分数已变 · 你的改判要重新确认</el-tag>
        <el-button size="small" @click="reapplyStale">重施旧改判</el-button>
      </template>
      <el-tag v-if="dim && !dim.evidence_overrides_valid" size="small" type="danger">
        重新解析过 · 证据覆盖已作废（编号可能指着别的内容）
      </el-tag>
      <el-tag v-if="dim?.orphan_codes?.length" size="small" type="info">
        孤儿改判 {{ dim.orphan_codes.join('、') }}（量规已删掉这些观测点，保留但不参与计算）
      </el-tag>

      <span class="wb-spacer" />
      <el-tag v-if="evaluation?.status === 'finalized'" type="success" size="small">已定稿</el-tag>
      <el-button size="small" type="primary" @click="finalize">定稿</el-button>
    </div>

    <el-skeleton v-if="loading" :rows="10" animated style="padding: 16px" />
    <div v-else class="columns">
      <UnitStream
        :units="units"
        :highlighted="highlighted"
        :active-unit="activeUnit"
        @pick="activeUnit = $event"
        @toggle-evidence="toggleEvidence"
      />
      <PointColumn
        :points="points"
        :rubric="rubric"
        :active-code="activeCode"
        @pick="activeCode = $event"
        @change="saveOverride"
      />
      <ChainPanel
        :point="activePoint"
        :units="units"
        :active-unit="activeUnit"
        :cited-by="citedBy"
        @pick-unit="activeUnit = $event"
      />
    </div>

    <SubmissionRail :rows="rows" :current="submission" @switch="router.push({ name: 'review-detail', params: { task, submission: $event } })" />
  </div>
</template>

<style scoped>
.detail {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding-right: 34px; /* 给右边缘的切换栏让位 */
}

.head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--el-border-color-light);
  flex-wrap: wrap;
  flex: none;
}

.columns {
  display: grid;
  grid-template-columns: 1fr 1.1fr 0.9fr;
  gap: 1px;
  background: var(--el-border-color-lighter);
  flex: 1;
  min-height: 0;
}
</style>
