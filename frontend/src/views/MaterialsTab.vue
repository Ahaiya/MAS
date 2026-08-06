<script setup>
/**
 * 材料与进度页：传材料 → 发起解析/评价 → 看进度。
 *
 * **确认清单在浏览器端算**（`lib/manifest.js`），不设服务端暂存区——`webkitdirectory`
 * 上传时浏览器拿得到每个文件的相对路径，所以「识别到哪些提交、哪些异常」这边就能算。
 * 服务端仍会独立复核一遍。
 *
 * **进度在批次记录里，不在前端内存里**：关掉浏览器再打开，进度还在。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import UploadManifest from '@/components/UploadManifest.vue'
import BatchProgress from '@/components/BatchProgress.vue'
import { api, attempt, reportError } from '@/lib/api.js'

const props = defineProps({ task: { type: String, required: true } })

// 实测基数：一个二级指标约 4.3 分钟（`run_trace.json` 的真实耗时）。
const MINUTES_PER_DIM = 4.3

const submissions = ref([])
const dims = ref([])
const selected = ref([])
const chosenDims = ref([])
const forceParse = ref(false)
const forceEval = ref(false)
const batchId = ref(localStorage.getItem(batchKey()) || '')
const batch = ref(null)
// 两个并发上限：解析吃阿里云配额，评价吃 LLM 配额，粗估要用对应的那个。
const runtime = ref({ eval_max_workers: 8, parse_max_workers: 4 })
let timer = null

function batchKey() {
  return `mas.batch.${props.task}`
}

const existingIds = computed(() => submissions.value.map((row) => row.submission))

const estimate = computed(() => {
  const count = selected.value.length * (chosenDims.value.length || dims.value.length)
  const workers = Math.max(1, runtime.value.eval_max_workers)
  return { count, minutes: Math.ceil((count * MINUTES_PER_DIM) / workers), workers }
})

async function load() {
  const [rows, rubrics, limits] = await Promise.all([
    attempt(api.listSubmissions(props.task), []),
    attempt(api.listRubrics(props.task), []),
    attempt(api.getRuntime(), runtime.value),
  ])
  submissions.value = rows ?? []
  dims.value = rubrics ?? []
  runtime.value = limits ?? runtime.value
  if (!chosenDims.value.length) chosenDims.value = [...dims.value]
}

async function startParse() {
  if (!selected.value.length) return ElMessage.warning('先选几份提交。')
  if (forceParse.value) {
    try {
      await ElMessageBox.confirm(
        '强制重新解析会把这些提交送去文档解析服务**重新跑一遍**——解析是按页计费的，' +
          '已经付过的这一次不会退。只有在材料换了、或上次解析结果确实不对时才这么做。',
        '重新解析要重新付费',
        { type: 'warning', confirmButtonText: '我知道，重新解析', cancelButtonText: '算了' },
      )
    } catch {
      return
    }
  }
  await start({ kind: 'parse', submissions: selected.value, force: forceParse.value })
}

async function startEval() {
  if (!selected.value.length) return ElMessage.warning('先选几份提交。')
  if (!chosenDims.value.length) return ElMessage.warning('至少选一个二级指标。')
  await start({
    kind: 'eval',
    submissions: selected.value,
    dims: chosenDims.value,
    force: forceEval.value,
  })
}

async function start(body) {
  try {
    const created = await api.startBatch(props.task, body)
    batch.value = created
    batchId.value = created.batch_id
    localStorage.setItem(batchKey(), created.batch_id)
    poll()
  } catch (error) {
    reportError(error)
  }
}

/** 轮询间隔按批次体量取：跑几小时的批次没必要每秒问一次。 */
function pollInterval(current) {
  const total = current?.progress?.total ?? 0
  if (!current || current.status !== 'running') return 0
  return total > 50 ? 15000 : total > 10 ? 6000 : 3000
}

async function poll() {
  clearTimeout(timer)
  if (!batchId.value) return
  try {
    batch.value = await api.getBatch(batchId.value)
  } catch {
    // 记在浏览器里的批次 id 已经不存在了（清过 batches/、或换了台机器）。
    // 忘掉它，不要每次进页面都弹一次错。
    localStorage.removeItem(batchKey())
    batchId.value = ''
    batch.value = null
    return
  }
  await load()
  const wait = pollInterval(batch.value)
  if (wait) timer = setTimeout(poll, wait)
}

async function cancel() {
  await attempt(api.cancelBatch(batchId.value))
  poll()
}

/** 「只重跑失败的」不需要特殊机制：圈上失败那几份重新发起，已成功的会被跳过。 */
function selectFailed() {
  const failed = new Set((batch.value?.items ?? []).filter((i) => i.state === 'failed').map((i) => i.submission))
  selected.value = [...failed]
}

onMounted(async () => {
  await load()
  await poll()
})
onBeforeUnmount(() => clearTimeout(timer))
</script>

<template>
  <div class="wb-page">
    <UploadManifest :task="task" :existing="existingIds" @uploaded="load" />

    <el-divider />

    <h3 class="wb-section-title">发起解析 / 评价</h3>
    <el-table :data="submissions" size="small" max-height="320" @selection-change="selected = $event.map((r) => r.submission)">
      <el-table-column type="selection" width="44" />
      <el-table-column prop="submission" label="学号" width="140" />
      <el-table-column label="状态" width="140">
        <template #default="{ row }">{{ row.status }}</template>
      </el-table-column>
      <el-table-column label="已评" width="100">
        <template #default="{ row }">{{ row.evaluated }}/{{ row.total_dims }}</template>
      </el-table-column>
      <el-table-column label="材料">
        <template #default="{ row }">
          <span class="wb-hint">
            {{ row.has_source ? '已上传' : '无源文件' }} · {{ row.parsed ? '已解析' : '未解析' }}
          </span>
        </template>
      </el-table-column>
    </el-table>

    <div class="wb-toolbar" style="margin-top: 12px">
      <el-checkbox v-model="forceParse">强制重新解析（要重新付费）</el-checkbox>
      <el-button :disabled="!selected.length" @click="startParse">解析选中的 {{ selected.length }} 份</el-button>
    </div>

    <div class="wb-toolbar">
      <el-select v-model="chosenDims" multiple collapse-tags style="width: 320px" placeholder="评哪些二级指标">
        <el-option v-for="dim in dims" :key="dim" :label="dim" :value="dim" />
      </el-select>
      <el-checkbox v-model="forceEval">重新评价已有结果</el-checkbox>
      <el-button type="primary" :disabled="!selected.length" @click="startEval">
        评价选中的 {{ selected.length }} 份
      </el-button>
      <span v-if="estimate.count" class="wb-hint">
        {{ estimate.count }} 个任务，粗估 {{ estimate.minutes }} 分钟（实测 4.3 分钟/指标 ÷ 并发上限
        {{ estimate.workers }}）。默认跳过已有结果。
      </span>
    </div>

    <BatchProgress v-if="batch" :batch="batch" @cancel="cancel" @select-failed="selectFailed" />
  </div>
</template>
