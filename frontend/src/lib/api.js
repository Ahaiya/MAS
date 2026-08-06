/**
 * 后端封套的唯一解包处：`{ok, data, error}`。
 *
 * **中文错误原样展示**。`error.message` 已经写明是哪份文件的哪个字段
 *（「观测点 A1-2 的 'anchors' 缺少档位 [4]」），这正是教师需要看到的话——
 * 界面不改写、不换成「保存失败」了事。
 */

import { ElMessage } from 'element-plus'

export class ApiError extends Error {
  constructor(code, message, status) {
    super(message)
    this.code = code
    this.status = status
  }
}

async function request(method, path, { json, form } = {}) {
  const init = { method }
  if (json !== undefined) {
    init.headers = { 'Content-Type': 'application/json' }
    init.body = JSON.stringify(json)
  }
  if (form !== undefined) init.body = form

  let response
  try {
    response = await fetch(path, init)
  } catch (cause) {
    // 网络层挂了（后端没起来）也要说人话，不能只在控制台里躺着。
    throw new ApiError('network_error', `连不上后端服务：${cause.message}`, 0)
  }

  const payload = await response.json().catch(() => null)
  if (!payload || payload.ok !== true) {
    const error = payload?.error ?? {}
    throw new ApiError(error.code ?? 'unknown', error.message ?? `请求失败（HTTP ${response.status}）`, response.status)
  }
  return payload.data
}

/** 弹一条中文错误。调用方 catch 之后调它，保证提示的措辞全站一致。 */
export function reportError(error) {
  ElMessage({ type: 'error', message: error.message, duration: 6000, showClose: true })
}

/** 包一层 try/catch 的常用形状：失败弹提示并返回 fallback，不让异常炸穿组件。 */
export async function attempt(promise, fallback = null) {
  try {
    return await promise
  } catch (error) {
    reportError(error)
    return fallback
  }
}

/** 路径参数来自磁盘目录名与教师输入，一律编码后再拼进 URL。 */
const seg = encodeURIComponent

export const api = {
  // ── 任务与配置 ──────────────────────────────────────────────────────────
  listTasks: () => request('GET', '/api/tasks'),
  createTask: (task) => request('POST', '/api/tasks', { json: { task } }),

  listRubrics: (task) => request('GET', `/api/tasks/${seg(task)}/rubrics`),
  getRubric: (task, dim) => request('GET', `/api/tasks/${seg(task)}/rubrics/${seg(dim)}`),
  saveRubric: (task, dim, rubric) => request('PUT', `/api/tasks/${seg(task)}/rubrics/${seg(dim)}`, { json: rubric }),
  deleteRubric: (task, dim) => request('DELETE', `/api/tasks/${seg(task)}/rubrics/${seg(dim)}`),
  rubricImpact: (task, dim) => request('GET', `/api/tasks/${seg(task)}/rubrics/${seg(dim)}/impact`),

  getGuidance: (task) => request('GET', `/api/tasks/${seg(task)}/guidance`),
  saveGuidance: (task, guidance) => request('PUT', `/api/tasks/${seg(task)}/guidance`, { json: guidance }),

  getRuntime: () => request('GET', '/api/runtime'),
  getParseConfig: () => request('GET', '/api/parse-config'),
  saveParseConfig: (options) => request('PUT', '/api/parse-config', { json: options }),

  // ── 材料与批次 ──────────────────────────────────────────────────────────
  upload: (task, submission, files, replace = false) => {
    const form = new FormData()
    form.append('submission', submission)
    form.append('replace', String(replace))
    for (const file of files) form.append('files', file, file.name)
    return request('POST', `/api/tasks/${seg(task)}/uploads`, { form })
  },
  listSubmissions: (task) => request('GET', `/api/tasks/${seg(task)}/submissions`),
  startBatch: (task, body) => request('POST', `/api/tasks/${seg(task)}/batches`, { json: body }),
  getBatch: (batchId) => request('GET', `/api/batches/${seg(batchId)}`),
  cancelBatch: (batchId) => request('POST', `/api/batches/${seg(batchId)}/cancel`),

  // ── 审核 ────────────────────────────────────────────────────────────────
  getPackage: (task, submission) => request('GET', `/api/tasks/${seg(task)}/submissions/${seg(submission)}/package`),
  getEvaluation: (task, submission) => request('GET', `/api/tasks/${seg(task)}/submissions/${seg(submission)}/evaluation`),
  saveReview: (task, submission, dim, overrides) =>
    request('PUT', `/api/tasks/${seg(task)}/submissions/${seg(submission)}/review`, { json: { dim, overrides } }),
  finalize: (task, submission, missingDims) =>
    request('POST', `/api/tasks/${seg(task)}/submissions/${seg(submission)}/review/finalize`, {
      json: { missing_dims: missingDims },
    }),
  reapply: (task, submission, dim) =>
    request('POST', `/api/tasks/${seg(task)}/submissions/${seg(submission)}/review/reapply`, { json: { dim } }),
}
