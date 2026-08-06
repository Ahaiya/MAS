<script setup>
/**
 * 评阅指引 + 解析开关。
 *
 * **界面必须写明指引的作用范围**：它只影响评委「看哪里、取哪些证据」，不改变判分标准。
 * 注入点只有 select 与 extract，判档阶段结构上就拿不到它——所以教师写「A1-1 一律不超过
 * 2 分」不会生效，而他会以为生效了。要改判分标准请去改量规锚点。
 */
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { api, attempt, reportError } from '@/lib/api.js'

const props = defineProps({ task: { type: String, required: true } })

const guidance = ref({ overall: '', by_dim: {} })
const dims = ref([])
const parseOptions = ref(null)
const saving = ref(false)
const pendingDim = ref('') // 选完就清空，否则那一条会一直留在选择框里

const overallLength = computed(() => guidance.value.overall.length)
const usedDims = computed(() => Object.keys(guidance.value.by_dim))

const PARSE_SWITCHES = [
  {
    key: 'llm_enhancement',
    label: '版面还原增强',
    consequence: '关掉之后，多栏排版与跨页表格会被切碎——量规里评「数据呈现」的观测点会拿到错乱的证据。',
  },
  {
    key: 'formula_enhancement',
    label: '公式识别',
    consequence: '关掉之后，公式变成不可读的字符——评「数学模型」的观测点会直接拿到读不懂的证据。',
  },
]

async function load() {
  const [loaded, rubrics, options] = await Promise.all([
    attempt(api.getGuidance(props.task), { overall: '', by_dim: {} }),
    attempt(api.listRubrics(props.task), []),
    attempt(api.getParseConfig(), null),
  ])
  guidance.value = { overall: loaded.overall ?? '', by_dim: { ...(loaded.by_dim ?? {}) } }
  dims.value = rubrics ?? []
  parseOptions.value = options
}

function addDimEntry(dim) {
  if (dim && guidance.value.by_dim[dim] === undefined) {
    guidance.value.by_dim = { ...guidance.value.by_dim, [dim]: '' }
  }
  pendingDim.value = ''
}

function removeDimEntry(dim) {
  const next = { ...guidance.value.by_dim }
  delete next[dim]
  guidance.value.by_dim = next
}

async function saveGuidance() {
  saving.value = true
  try {
    await api.saveGuidance(props.task, guidance.value)
    ElMessage.success('指引已保存，下次评价就会用它')
  } catch (error) {
    reportError(error)
  } finally {
    saving.value = false
  }
}

async function saveParse(key, value) {
  try {
    parseOptions.value = await api.saveParseConfig({ [key]: value })
    ElMessage.success('解析开关已保存')
  } catch (error) {
    reportError(error)
    parseOptions.value = await attempt(api.getParseConfig(), parseOptions.value)
  }
}

onMounted(load)
</script>

<template>
  <div class="wb-page guidance">
    <el-alert type="warning" :closable="false" show-icon class="scope">
      <template #title>指引只改变评委「看哪里」，不改变判分标准</template>
      它会注入选段与取证两步，**不进判档**。所以「A1-1 一律不超过 2 分」这类话写了也不会生效——
      要调判分尺度，请去「量规」页改锚点。
    </el-alert>

    <h3 class="wb-section-title">全局指引</h3>
    <p class="wb-hint">
      这段会进该任务下<strong>每一个</strong>二级指标的 prompt（当前 {{ dims.length }} 个）。
      写得越长，每个指标的 prompt 就越长。
    </p>
    <el-input
      v-model="guidance.overall"
      type="textarea"
      :rows="5"
      placeholder="例如：这批是第一次做开放性实验的大二学生，报告普遍不规范。"
    />
    <div class="wb-hint">{{ overallLength }} 字</div>

    <h3 class="wb-section-title" style="margin-top: 24px">按二级指标的指引</h3>
    <p class="wb-hint">只进对应那一个指标的 prompt。「评 A3 时特别注意误差分析」这类天然是有指向的。</p>

    <el-collapse v-if="usedDims.length">
      <el-collapse-item v-for="dim in usedDims" :key="dim" :name="dim">
        <template #title>
          <span>{{ dim }}</span>
          <span class="wb-hint" style="margin-left: 8px">{{ guidance.by_dim[dim].length }} 字</span>
        </template>
        <el-input v-model="guidance.by_dim[dim]" type="textarea" :rows="4" />
        <el-button link type="danger" size="small" @click="removeDimEntry(dim)">删掉这一条</el-button>
      </el-collapse-item>
    </el-collapse>

    <div class="wb-toolbar" style="margin-top: 12px">
      <el-select v-model="pendingDim" placeholder="添加一个二级指标的指引" style="width: 240px" @change="addDimEntry">
        <el-option v-for="dim in dims" :key="dim" :label="dim" :value="dim" :disabled="guidance.by_dim[dim] !== undefined" />
      </el-select>
      <span class="wb-spacer" />
      <el-button type="primary" :loading="saving" @click="saveGuidance">保存指引</el-button>
    </div>

    <el-divider />

    <h3 class="wb-section-title">解析开关</h3>
    <p class="wb-hint">
      改的是 <code>configs/parse.yaml</code>，对全部任务生效。这些开关按页计费——关掉更便宜、更快，
      但会让某些证据变成空壳。<strong>已经解析过的材料不受影响</strong>（重新解析要重新付费）。
    </p>
    <el-skeleton v-if="!parseOptions" :rows="3" animated />
    <template v-else>
      <div v-for="item in PARSE_SWITCHES" :key="item.key" class="switch">
        <el-switch
          :model-value="parseOptions[item.key]"
          @change="saveParse(item.key, $event)"
        />
        <div>
          <div>{{ item.label }}</div>
          <div class="wb-hint">{{ item.consequence }}</div>
        </div>
      </div>
      <div class="switch">
        <el-select
          :model-value="parseOptions.enhancement_mode"
          style="width: 120px"
          @change="saveParse('enhancement_mode', $event)"
        >
          <el-option label="VLM" value="VLM" />
          <el-option label="关闭" value="OFF" />
        </el-select>
        <div>
          <div>多模态图片理解</div>
          <div class="wb-hint">
            关掉之后 figure/picture 只剩图注——学生截图常常没有图注，那就是一个空壳单元。
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.guidance {
  max-width: 820px;
}

.scope {
  margin-bottom: 20px;
}

.switch {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  margin-bottom: 14px;
}
</style>
