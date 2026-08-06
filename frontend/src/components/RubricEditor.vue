<script setup>
/**
 * 量规编辑器。
 *
 * 三条规矩：
 * 1. **草稿存 localStorage**，关掉页面回来还在。不新增服务端草稿存储——那要多一套
 *    「草稿/正式」两态与一处新存储，而本期就一个教师在本地。
 * 2. **保存走后端校验**，`configs/` 里永远只有能跑的量规。前端只做引导，
 *    判定的唯一来源是 `validate_rubric()`；后端的中文错误原样弹出来。
 * 3. **档数跟 scale.min/max 走，不写死 4 档**。改大要明示补几档，改小要把将丢失的
 *    锚点原文列出来再确认。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { api, reportError } from '@/lib/api.js'
import { applyScaleChange, blankPoint, describeScaleChange, evenWeights, ranksOf, weightSum } from '@/lib/rubric.js'

const props = defineProps({
  task: { type: String, required: true },
  dim: { type: String, required: true },
  modelValue: { type: Object, required: true },
})
const emit = defineEmits(['saved'])

const draftKey = computed(() => `mas.rubric-draft.${props.task}.${props.dim}`)
const form = ref(loadDraft() ?? clone(props.modelValue))
const saving = ref(false)
const hasDraft = ref(Boolean(loadDraft()))

function clone(value) {
  return JSON.parse(JSON.stringify(value))
}

function loadDraft() {
  try {
    const raw = localStorage.getItem(draftKey.value)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null // 草稿坏了不该让编辑器打不开，丢掉重来即可
  }
}

// 每一次编辑都落 localStorage：关掉页面回来还在。
watch(
  form,
  (value) => {
    localStorage.setItem(draftKey.value, JSON.stringify(value))
    hasDraft.value = true
  },
  { deep: true },
)

const ranks = computed(() => ranksOf(form.value.scale))
const sum = computed(() => weightSum(form.value))
const sumOff = computed(() => Math.abs(sum.value - 1) > 1e-6)

/** 改档数：先说影响，教师确认了才应用。 */
async function changeScale(field, value) {
  const nextScale = { ...form.value.scale, [field]: Number(value) }
  if (Number(nextScale.max) <= Number(nextScale.min)) {
    ElMessage.warning('最高档必须大于最低档。')
    return
  }
  const change = describeScaleChange(form.value, nextScale)
  if (!change.changed) {
    form.value = { ...form.value, scale: nextScale }
    return
  }

  const losing = change.losing
    .map((item) => `· ${item.kind === 'level' ? `档位名 第${item.rank}档` : `${item.code} 第${item.rank}档`}：${item.text}`)
    .join('\n')
  try {
    await ElMessageBox.confirm(
      change.removed.length
        ? `${change.summary}\n\n将丢失这些已经写好的文字：\n${losing}`
        : change.summary,
      '改档数是连锁变更',
      {
        type: change.removed.length ? 'warning' : 'info',
        confirmButtonText: '我确认',
        cancelButtonText: '再想想',
        customClass: 'wb-pre-wrap',
      },
    )
  } catch {
    return
  }
  form.value = applyScaleChange(form.value, nextScale)
}

function addPoint() {
  const code = `${props.dim.toUpperCase()}-${form.value.dimensions.length + 1}`
  form.value = { ...form.value, dimensions: [...form.value.dimensions, blankPoint(form.value, code)] }
}

function removePoint(index) {
  form.value = {
    ...form.value,
    dimensions: form.value.dimensions.filter((_, i) => i !== index),
  }
}

function movePoint(index, delta) {
  const next = [...form.value.dimensions]
  const target = index + delta
  if (target < 0 || target >= next.length) return
  ;[next[index], next[target]] = [next[target], next[index]]
  form.value = { ...form.value, dimensions: next }
}

function balance() {
  form.value = evenWeights(form.value)
}

async function save() {
  saving.value = true
  try {
    await api.saveRubric(props.task, props.dim, form.value)
    localStorage.removeItem(draftKey.value)
    hasDraft.value = false
    ElMessage.success('已保存到 configs/')
    emit('saved')
  } catch (error) {
    // 后端的中文错误原样弹出：它已经写明是哪份文件的哪个字段。
    reportError(error)
  } finally {
    saving.value = false
  }
}

function discardDraft() {
  localStorage.removeItem(draftKey.value)
  form.value = clone(props.modelValue)
  hasDraft.value = false
}
</script>

<template>
  <div class="editor">
    <div class="wb-toolbar">
      <strong>{{ dim }}</strong>
      <el-tag v-if="hasDraft" type="warning" size="small">有未保存的草稿（存在本机浏览器里）</el-tag>
      <span class="wb-spacer" />
      <el-button v-if="hasDraft" @click="discardDraft">丢弃草稿</el-button>
      <el-button type="primary" :loading="saving" @click="save">保存</el-button>
    </div>

    <el-alert type="info" :closable="false" show-icon class="note">
      保存时后端会跑一遍 <code>validate_rubric()</code>，不合法就不落盘——
      前端这里的提示只是引导，判定以后端为准。
    </el-alert>

    <!-- 元信息 -->
    <el-form label-width="130px" class="meta">
      <el-form-item label="二级指标名称">
        <el-input v-model="form.dim_name" placeholder="如：A1 复杂问题的识别和界定" />
        <div class="wb-hint">只用于显示，从不进 prompt——改它不会让已有结果标过期。</div>
      </el-form-item>
      <el-form-item label="指标解释">
        <el-input v-model="form.indicator_description" type="textarea" :rows="3" />
        <div class="wb-hint">会进选段与取证的 prompt（不进判档），改它会让已有结果标「量规已变」。</div>
      </el-form-item>
      <el-form-item label="量表档位">
        <el-input-number :model-value="form.scale.min" :min="0" @change="changeScale('min', $event)" />
        <span style="margin: 0 8px">至</span>
        <el-input-number :model-value="form.scale.max" :min="1" @change="changeScale('max', $event)" />
        <div class="wb-hint">档数由这两个数决定，全量规通用。改它是连锁变更，会先说清影响。</div>
      </el-form-item>
      <el-form-item label="档位名">
        <div class="levels">
          <div v-for="rank in ranks" :key="rank" class="level">
            <span class="rank">{{ rank }}</span>
            <el-input v-model="form.scale.levels[rank]" placeholder="如：优秀" :class="{ blank: !form.scale.levels[rank] }" />
          </div>
        </div>
        <div class="wb-hint">档位名与锚点是两套东西，都必须每一档都有。</div>
      </el-form-item>
    </el-form>

    <!-- 观测点 -->
    <div class="wb-toolbar">
      <span class="wb-section-title">观测点（{{ form.dimensions.length }} 个）</span>
      <el-tag :type="sumOff ? 'danger' : 'success'" size="small">
        权重和 {{ sum.toFixed(4) }}
        <template v-if="sumOff">（差 {{ (1 - sum).toFixed(4) }}，后端要求恰为 1.0）</template>
      </el-tag>
      <el-button size="small" @click="balance">均分</el-button>
      <span class="wb-spacer" />
      <el-button size="small" type="primary" @click="addPoint">加一个观测点</el-button>
    </div>

    <el-card v-for="(point, index) in form.dimensions" :key="index" class="point" shadow="never">
      <div class="wb-toolbar">
        <el-input v-model="point.code" style="width: 140px" placeholder="A1-1" />
        <el-input v-model="point.name" placeholder="观测点名称（会进 prompt）" />
        <el-input-number v-model="point.weight" :step="0.05" :min="0" :max="1" :precision="4" />
        <span class="wb-spacer" />
        <el-button size="small" @click="movePoint(index, -1)">↑</el-button>
        <el-button size="small" @click="movePoint(index, 1)">↓</el-button>
        <el-button size="small" type="danger" link @click="removePoint(index)">删除</el-button>
      </div>
      <div v-for="rank in ranks" :key="rank" class="anchor">
        <span class="rank">
          {{ rank }}
          <em v-if="form.scale.levels[rank]">{{ form.scale.levels[rank] }}</em>
        </span>
        <el-input
          v-model="point.anchors[rank]"
          type="textarea"
          :rows="2"
          :class="{ blank: !point.anchors[rank] }"
          placeholder="这一档的判档依据（空着后端会拒绝：模型会在看不到评分标准的情况下打分）"
        />
      </div>
    </el-card>

    <el-empty v-if="!form.dimensions.length" description="还没有观测点" />
  </div>
</template>

<style scoped>
.editor {
  max-width: 900px;
}

.note {
  margin-bottom: var(--wb-gap);
}

.levels {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.level {
  display: flex;
  align-items: center;
  gap: 4px;
}

.rank {
  min-width: 56px;
  color: var(--wb-muted);
  font-size: 13px;
}

.rank em {
  font-style: normal;
  margin-left: 4px;
}

.point {
  margin-bottom: 12px;
}

.anchor {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  margin-top: 6px;
}

/* 新增出来的空档标红：它们是改档数留下的待办，不是可以不管的空白 */
.blank :deep(.el-input__wrapper),
.blank :deep(.el-textarea__inner) {
  box-shadow: 0 0 0 1px var(--el-color-danger) inset;
}
</style>

<style>
.wb-pre-wrap .el-message-box__message {
  white-space: pre-wrap;
  max-height: 50vh;
  overflow: auto;
}
</style>
