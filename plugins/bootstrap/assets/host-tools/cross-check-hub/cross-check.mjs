// 三模型交叉复检工具 v2 —— 全局复检规则的执行器（多维度专业评审版）
// 用法: node cross-check.mjs <payload.json> [--dim=安全,性能]
// payload.json: { "title": "复检主题", "prompt": "复检内容",
//                 "dimensions": ["安全","性能"] }   // 可选，默认 ["逻辑","安全"]
// 可用维度: 逻辑 安全 性能 页面 合规 架构 数据
// 退出码: 0=三家一致通过 | 2=不通过/交叉不完整 | 1=用法或配置错误

import { createWorkBuddyCloud } from '@tencent-ai/workbuddy-cloud-sdk'
import { readFileSync } from 'fs'
import { DIMENSIONS, buildSystemPrompt } from './dimensions.js'
// 裁决解析统一走 review-lib（2026-09-29 起）：本地曾有一份等价实现，
// 其矛盾检测正则只认 `- 高：` 而漏掉三家实际常用的 `1. 【高·x】`，已迁出修复。
import { extractVerdict } from './review-lib.mjs'

const cfg = JSON.parse(readFileSync(new URL('./config.json', import.meta.url), 'utf8'))
const cloud = createWorkBuddyCloud({ endpoint: cfg.endpoint, publishableKey: cfg.publishableKey })

const MODELS = [
  { name: '混元', id: 'hy3' },
  { name: 'DeepSeek', id: 'deepseek-v4-flash' },
  { name: '智谱GLM', id: 'glm-5.3-flash' },
]

// ---------- 参数解析 ----------
const args = process.argv.slice(2)
const dimArg = args.find(a => a.startsWith('--dim='))
const payloadFile = args.find(a => !a.startsWith('--'))

if (!payloadFile) {
  console.error('用法: node cross-check.mjs <payload.json> [--dim=安全,性能,页面,合规,架构,数据,逻辑]')
  process.exit(1)
}

// 【护栏1·输入校验】payload 必须是 .json 文件且结构合法，防止"任意文件内容外送三家 API"
if (!payloadFile.toLowerCase().endsWith('.json')) {
  console.error('拒绝执行：payload 必须是 .json 文件（防止误把任意本地文件内容外送模型 API）')
  process.exit(1)
}
let payload
try {
  payload = JSON.parse(readFileSync(payloadFile, 'utf8'))
} catch (e) {
  console.error('payload 不是合法 JSON:', e.message)
  process.exit(1)
}
if (typeof payload !== 'object' || payload === null ||
    typeof payload.prompt !== 'string' || payload.prompt.trim() === '') {
  console.error('payload 结构不对：需要 { "title": string, "prompt": string(非空), "dimensions"?: string[] }')
  process.exit(1)
}

// 【护栏2·维度校验】
let dims = payload.dimensions || (dimArg ? dimArg.slice(6).split(',') : ['逻辑', '安全'])
dims = dims.map(d => d.trim()).filter(Boolean)
const unknown = dims.filter(d => !DIMENSIONS[d])
if (dims.length === 0 || unknown.length) {
  console.error(`维度不合法: ${unknown.join(', ') || '(空)'}。可用: ${Object.keys(DIMENSIONS).join(' ')}`)
  process.exit(1)
}

// 【护栏3·费用上限】输入 64KB 硬顶（防超大 payload 烧配额）+ 输出 max_tokens 封顶
// 注：智谱 GLM-5.3-flash 的思考 token 也计入 completion，8192 会把正文挤没（实测空输出），
// 放宽到 16384 保证结论行能出来；超出仍会截断→fail-closed，方向安全。
const MAX_INPUT_BYTES = 64 * 1024
const MAX_OUTPUT_TOKENS = 16384
const userMsg = `复检主题：${payload.title || '未命名'}\n\n${payload.prompt}`
const payloadBytes = Buffer.byteLength(userMsg, 'utf8')
if (payloadBytes > MAX_INPUT_BYTES) {
  console.error(`拒绝执行：payload ${(payloadBytes / 1024).toFixed(0)}KB 超过 ${MAX_INPUT_BYTES / 1024}KB 上限（三家按 token 计费）。请先拆分或摘要。`)
  process.exit(1)
}

// 【护栏4·密钥脱敏】任何异常信息打印前过滤可能的密钥形态
const redact = s => String(s)
  .replace(/wbpk_[A-Za-z0-9_]+/g, '[REDACTED_KEY]')
  .replace(/sk-[A-Za-z0-9_-]{8,}/g, '[REDACTED_KEY]')
  .replace(/\b(?:api[_-]?key|token|secret|password)=\S+/gi, '$1=[REDACTED]')
  .replace(/Bearer\s+\S+/gi, 'Bearer [REDACTED]')

const SYSTEM_PROMPT = buildSystemPrompt(dims)

// ---------- 模型调用 ----------
// 注：SDK 的 LLM 通道为单次 fetch、无内置重试（retry 机制仅存在于数据库路径），
// 且 AbortSignal 直通底层 fetch——超时即真正断流停止计费，无费用放大。
const usageOf = {}
const TIMER_MS = 240_000
const RETRY_HINT = '\n\n【系统提醒·必须遵守】你上一次的回复被截断或缺少规范结论行。请大幅精简：总输出 500 字内，【问题】每条一句话；回复最后一行必须是单独一行的【结论】通过 或 【结论】不通过。'

// 返回结构化结果：{ text, truncated }——截断是独立标志位，不混进文本通道（防待审内容含标记字面量误判）
async function ask(modelId, userContent) {
  let out = ''
  let finishReason = null
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), TIMER_MS) // 【护栏5】超时真断流
  try {
    for await (const chunk of cloud.llm.chat.completions.create({
      model: modelId,
      messages: [
        { role: 'system', content: SYSTEM_PROMPT },
        { role: 'user', content: userContent },
      ],
      max_tokens: MAX_OUTPUT_TOKENS,
      stream: true,
      stream_options: { include_usage: true },
      signal: ctrl.signal,
    })) {
      if (chunk.choices[0]?.delta?.content) out += chunk.choices[0].delta.content
      if (chunk.choices[0]?.finish_reason) finishReason = chunk.choices[0].finish_reason
      if (chunk.usage) usageOf[modelId] = chunk.usage
    }
  } finally {
    clearTimeout(timer)
  }
  return { text: out.trim(), truncated: finishReason === 'length' }
}

// 有界重试：截断/格式失败时，附格式提醒重试一次（fail-closed 不变——重试后仍解析失败照样判不通过）
async function askWithRetry(modelId) {
  let r = await ask(modelId, userMsg)
  if (extractVerdict(r.text, r.truncated).reason) {
    r = await ask(modelId, userMsg + RETRY_HINT)
  }
  return r
}

// ---------- 裁决解析 ----------
// 实现已迁移到 review-lib.mjs 的 extractVerdict（含修复后的矛盾检测 hasHighSeverity）。
// 迁移原因：本文件此前的本地副本只识别 `- 高：` 形态，漏掉三家实际常用的
// `1. 【高·前3秒】`，导致"列了高严重度却写通过"长期被放行（2026-09-29 实测确认）。
// 单测：`node _t_verdict.mjs` / `node _t_verdict2.mjs`

// ---------- 执行 ----------
console.log(`三模型交叉复检 v2 启动：${payload.title || ''} (${new Date().toLocaleString()})`)
console.log(`维度: [${dims.join(', ')}] | payload: ${(payloadBytes / 1024).toFixed(1)}KB/${MAX_INPUT_BYTES / 1024}KB | 输出封顶: ${MAX_OUTPUT_TOKENS} tokens | 单家超时: ${TIMER_MS / 1000}s\n`)

const settled = await Promise.allSettled(MODELS.map(m => askWithRetry(m.id).then(r => ({ ...m, r }))))

const verdicts = []
for (const s of settled) {
  if (s.status === 'fulfilled') {
    const { name, id, r } = s.value
    console.log(`\n========== ${name} (${id}) ==========`)
    console.log(r.text || '(空输出)')
    if (r.truncated) console.log('(注：该家输出触达 max_tokens 被截断)')
    const v = extractVerdict(r.text, r.truncated)
    verdicts.push({ model: name, pass: v.pass, reason: v.reason, text: r.text })
  } else {
    const reason = s.reason?.error?.message || s.reason?.message || String(s.reason)
    console.log(`\n========== 调用失败 ==========\n${redact(reason)}`)
    verdicts.push({ model: '（某家）', pass: false, reason: '', callFailed: true, text: '' })
  }
}

// ---------- 综合裁决（fail-closed） ----------
// 法定人数语义（钉死）：只有 3 家全部正常解析才进入投票——任何一家调用失败或解析失败，
// 整体直接 exit 2，禁止"剩几家投几家"的降级投票（防止单家故障/被操纵改变通过判定）。
const callFailed = verdicts.filter(v => v.callFailed).length
const parseFailed = verdicts.filter(v => !v.callFailed && v.reason).length
const normal = verdicts.filter(v => !v.callFailed && !v.reason)
console.assert(normal.length === 3 || callFailed + parseFailed > 0, '法定人数不变量')
const passed = normal.filter(v => v.pass).length
const failed = normal.length - passed
let verdict, exitCode
if (callFailed > 0) {
  verdict = `❌ 仅 ${verdicts.length - callFailed}/3 家返回——交叉不完整，按不通过处理。失败原因必须查明并披露后重跑`
  exitCode = 2
} else if (parseFailed > 0) {
  verdict = `❌ ${parseFailed} 家结论不可解析/被截断/自相矛盾（fail-closed 判不通过）——修复触发原因后重跑`
  exitCode = 2
} else if (failed === 0) {
  verdict = '✅ 三家一致通过'
  exitCode = 0
} else if (passed === 0) {
  verdict = '❌ 三家一致不通过，必须修复后重新复检'
  exitCode = 2
} else {
  verdict = passed > failed
    ? `⚠️ 分歧 ${passed}:${failed}——以多数派为准放行；少数派意见需逐条评估并在交付说明中回应`
    : `❌ 分歧 ${passed}:${failed}——多数派为不通过，必须先修复`
  exitCode = passed > failed ? 0 : 2
}

console.log(`\n========== 综合裁决 ==========`)
console.log(verdict)
console.log('结论速览:', verdicts.map(v => `${v.model}:${v.reason ? `${v.reason}(按不通过)` : v.pass ? '通过' : '不通过'}`).join(' | '))

// 解析失败原因分布（观测模型输出合规性，为后续放宽/收紧提供数据）
const reasonDist = {}
for (const v of verdicts) if (v.reason) reasonDist[v.reason] = (reasonDist[v.reason] || 0) + 1
if (Object.keys(reasonDist).length) console.log('解析失败原因分布:', JSON.stringify(reasonDist))

// ---------- token 用量结算（费用可观测；缺失时给估算并明示） ----------
console.log('\n========== 本次 token 用量 ==========')
let totP = 0, totC = 0
for (const m of MODELS) {
  const u = usageOf[m.id]
  if (u && (u.prompt_tokens || u.completion_tokens)) {
    console.log(`${m.name}: prompt=${u.prompt_tokens ?? '?'} completion=${u.completion_tokens ?? '?'} total=${u.total_tokens ?? '?'}`)
    totP += u.prompt_tokens || 0; totC += u.completion_tokens || 0
  } else {
    const est = Math.round((userMsg.length + (verdicts.find(v => v.text)?.text?.length || 0)) / 2)
    console.log(`${m.name}: 无 usage（调用失败/被超时中断）——按输入+部分输出估算 ≈${est} tokens（估算值，已产生费用但拿不到精确数）`)
  }
}
console.log(`三家合计(实测): prompt=${totP} completion=${totC}`)

process.exit(exitCode)
