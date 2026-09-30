// 复检台公共库：三家模型通道 + fail-closed 裁决解析 + 安全护栏
// 被 drama-review.mjs（短剧角色评审）使用。
//
// 注：cross-check.mjs（研发评审）自带一份等价实现——历史上先有它。
//     本库为新增，**尚未回迁**到 cross-check.mjs，以免动到已验证的生产工具。
//     两者护栏行为必须保持一致（超时断流 / 截断 fail-closed / 结论行严格匹配 / 密钥脱敏）。

import { readFileSync } from 'fs'
import { createWorkBuddyCloud } from '@tencent-ai/workbuddy-cloud-sdk'

export const MODELS = [
  { name: '混元', id: 'hy3' },
  { name: 'DeepSeek', id: 'deepseek-v4-flash' },
  { name: '智谱GLM', id: 'glm-5.3-flash' },
]

export const MAX_INPUT_BYTES = 64 * 1024
export const MAX_OUTPUT_TOKENS = 16384
export const TIMER_MS = 240_000

export const RETRY_HINT =
  '\n\n【系统提醒·必须遵守】你上一次的回复被截断或缺少规范结论行。请大幅精简：' +
  '总输出 500 字内，【问题】每条一句话；回复最后一行必须是单独一行的【结论】通过 或 【结论】不通过。'

/** 密钥脱敏：任何异常信息打印前过滤可能的密钥形态 */
export const redact = s => String(s)
  .replace(/wbpk_[A-Za-z0-9_]+/g, '[REDACTED_KEY]')
  .replace(/sk-[A-Za-z0-9_-]{8,}/g, '[REDACTED_KEY]')
  .replace(/\b(?:api[_-]?key|token|secret|password)=\S+/gi, '$1=[REDACTED]')
  .replace(/Bearer\s+\S+/gi, 'Bearer [REDACTED]')

export function makeCloud(configUrl = new URL('./config.json', import.meta.url)) {
  const cfg = JSON.parse(readFileSync(configUrl, 'utf8'))
  return createWorkBuddyCloud({ endpoint: cfg.endpoint, publishableKey: cfg.publishableKey })
}

/** 单次调用。截断是独立结构化标志，不混进文本通道（防待审内容含标记字面量误判） */
export async function ask(cloud, modelId, systemPrompt, userContent, {
  timeoutMs = TIMER_MS, maxTokens = MAX_OUTPUT_TOKENS,
} = {}) {
  let out = ''
  let finishReason = null
  let usage = null
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), timeoutMs) // 超时真断流、停止计费
  try {
    for await (const chunk of cloud.llm.chat.completions.create({
      model: modelId,
      messages: [
        { role: 'system', content: systemPrompt },
        { role: 'user', content: userContent },
      ],
      max_tokens: maxTokens,
      stream: true,
      stream_options: { include_usage: true },
      signal: ctrl.signal,
    })) {
      if (chunk.choices[0]?.delta?.content) out += chunk.choices[0].delta.content
      if (chunk.choices[0]?.finish_reason) finishReason = chunk.choices[0].finish_reason
      if (chunk.usage) usage = chunk.usage
    }
  } finally {
    clearTimeout(timer)
  }
  return { text: out.trim(), truncated: finishReason === 'length', usage }
}

/** 有界重试：截断/格式失败时附提醒重试一次（fail-closed 不变——仍解析失败照样判不通过） */
export async function askWithRetry(cloud, modelId, systemPrompt, userContent, opts) {
  let r = await ask(cloud, modelId, systemPrompt, userContent, opts)
  if (extractVerdict(r.text, r.truncated).reason) {
    r = await ask(cloud, modelId, systemPrompt, userContent + RETRY_HINT, opts)
  }
  return r
}

/**
 * 【问题】区是否含「高」严重度条目。
 *
 * ⚠ 2026-09-29 实测发现的历史缺陷：旧实现的正则
 *     /(^|\n)\s*[-*]?\s*[【\[（(]?\s*高\s*[】\]）)\·\/:：,，、]/
 *   只认 `- 高：` 这一种写法，而三家模型实际几乎都用 `1. 【高·前3秒】`
 *   （数字前缀不被 `[-*]?` 覆盖，行首锚定后匹配失败）→
 *   **矛盾检测对真实输出长期失效**，"列了 3 条高严重度却说通过"被照单放行。
 *   本实现改为三种形态并列匹配，并覆盖列表前缀与行内括注。
 */
export function hasHighSeverity(problemsBlock) {
  const LIST = '(?:[-*•·]|\\d{1,2}[.、)）]|[（(]\\d{1,2}[）)])'
  const pats = [
    // 行首：[可选列表前缀] + 开括号紧跟「高」——覆盖 `1. 【高·x】` / `【高…】` / `1. 【高严重度】`
    new RegExp(`(?:^|\\n)[ \\t]*(?:(?:${LIST})[ \\t]*)?[【\\[（(][ \\t]*高`),
    // 行首：[可选列表前缀] + 「高」+ 分隔符/闭括号——覆盖 `1. 高：x` / `- 高, x`
    new RegExp(`(?:^|\\n)[ \\t]*(?:(?:${LIST})[ \\t]*)?高[ \\t]*[：:·、,，\\-—】\\]）)]`),
    // 行内括注——覆盖 `xxx（高，台词）` / `xxx【高：…】`（混元式句末标注严重度）
    /[（(\[【][ \t]*高[ \t]*[，,、·／\/:：]/,
  ]
  return pats.some(re => re.test(problemsBlock))
}

/**
 * 裁决解析（fail-closed：解析不了 = 不通过）
 * 原始行严格匹配，不做会改变可见字符的剥离（strip-then-match 已被证明是绕过面）。
 * 仅做不改语义的规范化：NFC 归一化 + 剔除零宽/软连字符等不可见字符。
 *
 * @param strict 是否启用矛盾检测。**只应对"硬门禁"角色开启**：
 *   合规视角里"高严重度"= 该拦；但受众视角的"高"是「划走风险高」、
 *   创作者视角的"高"是「优先级高」，都**不等于验收不通过**——对它们启用
 *   矛盾检测会把有意义的分级信息误判成解析失败，使整批变成"交叉不完整"。
 */
export function extractVerdict(text, truncated = false, { strict = true } = {}) {
  if (truncated) return { pass: false, reason: '输出被截断(max_tokens)，结论不可信' }
  const norm = String(text).normalize('NFC').replace(/[\u200B-\u200D\u2060\uFEFF\u00AD]/g, '')
  const lines = norm.split('\n').map(l => l.trimEnd())
  const re = /^【结论】(通过|不通过)$/
  const hits = lines.filter(l => re.test(l))
  if (hits.length === 0) return { pass: false, reason: '结论行不可解析(0处)' }
  const uniq = [...new Set(hits)]
  // 多行**不一致** → 自相矛盾，fail-closed（注入无法借此翻转：加一个"通过"行只会制造矛盾，不会覆盖）
  if (uniq.length > 1) return { pass: false, reason: `结论行自相矛盾(${hits.length}处，含通过与不通过)` }
  // 同一结论重复出现 → 视为一致，接受。实测（2026-09-29 GLM 平台合规批）模型会在
  // **开头与结尾各写一次**【结论】通过，旧规则"必须恰好 1 处"直接判"不可解析"→
  // 硬门禁整批判为"交叉不完整"，触发无意义重跑（正是防漂移要拦的返工）。
  const pass = uniq[0] === '【结论】通过'
  const dup = hits.length > 1 ? `结论行重复 ${hits.length} 处（内容一致，已接受）` : ''
  // 矛盾检测：结论=通过 但【问题】区含高严重度条目 → 自相矛盾，按不通过
  if (pass && strict) {
    const problems = norm.split('【问题】')[1]?.split('【建议】')[0] || ''
    if (hasHighSeverity(problems)) {
      return { pass: false, reason: '结论与问题矛盾(通过但【问题】含高严重度条目)' }
    }
  }
  return { pass, reason: '', note: dup }
}

/** 统计【问题】区的严重度分布（每行只认第一个标记）——用于给"建议/信号"角色量化强度 */
export function countSeverity(text) {
  const problems = String(text).normalize('NFC').split('【问题】')[1]?.split('【建议】')[0] || ''
  const n = { 高: 0, 中: 0, 低: 0 }
  for (const ln of problems.split('\n')) {
    const m = ln.match(/[【\[（(]?\s*([高中低])\s*[】\]）)·／\/:：,，、\-—]/)
    if (m) n[m[1]]++
  }
  return n
}

const HUMAN_MARK = /(?:\*\*|【)?必须人去办(?:\*\*|】)?/
const FILM_MARK = /(?:\*\*|【)?片内可改(?:\*\*|】)?/
// 排除"说明句"：如「（片内可改事项不在本次范围）」——它只是提及"片内可改"这个词，
// 并非把该条分类为片内可改问题。实测（2026-09-29）混元的合规输出第 4 条即此形态，
// 会把它误判成"存在片内可改项"，从而错过应触发的降级。
const NEG_SCOPE = /(?:不在|不属|非)(?:本次|本批|此次)(?:的)?(?:范围|复检|修复|交付)/

/**
 * 合规视角的问题分类：片内可改 vs 必须人去办。
 * 这是防漂移条款④的**机读判定**——用于把"改片子/改文档能解决"与
 * "必须人去申请/办理（备案、授权、查重、跨境）"分开，后者不得作为不通过理由。
 * 实测（2026-09-29）：混元对剧本合规判"不通过"，4 条理由**全部**是必须人去办
 * （版权授权、分级备案），零条片内可改 —— 若不做这一步，就会为"人去办"事项
 * 无意义返工，正是 2026-09-28 漂移事故的同一机制。
 */
export function classifyCompliance(text) {
  const norm = String(text).normalize('NFC')
  const problems = norm.split('【问题】')[1]?.split(/【建议】|【待办/)[0] || ''
  const inFilm = [], humanOnly = []
  for (const raw of problems.split('\n')) {
    const ln = raw.trim()
    if (!ln || /^[【\[]?\s*(问题|无|none)\s*[】\]]?$/i.test(ln)) continue
    if (NEG_SCOPE.test(ln)) continue          // "…不在本次范围" = 说明句，非问题条目
    if (FILM_MARK.test(ln)) inFilm.push(ln)
    else if (HUMAN_MARK.test(ln)) humanOnly.push(ln)
  }
  return { inFilm, humanOnly }
}

/** 从自由文本里抽取「必须人去办」段（防漂移条款④的机读出口），已做噪声清洗 */
export function extractHumanTodo(text) {
  const s = String(text)
  const items = []
  // 统一清洗/过滤（两路来源共用，避免行为分叉）
  // ⚠ 只剥**前导**序号/项目符号/括号，**不剥尾部**——「分类分级额外备案确认（人工）」
  //   这类条目本身就以右括号收尾，剥掉会破坏正文（2026-09-29 实测踩到）。
  const clean = (t) => String(t)
    .replace(/^[\s\-*•\d.、）)]+/, '')
    .replace(/^[（(]\s*/, '')
    .trim()
  const isJunk = (t) => !t || t.length < 5
    || /^(?:[高初中]\s*[，,、]\s*)?依据\s*[:：]/.test(t)                 // 纯严重度批注，不是事项
    || /不属(于)?本次|不作为本次|不因此|不阻断交付|阻断交付判定/.test(t)  // 模型的总结/免责句
    || /^[（(].*[）)]$/.test(t)                                          // 纯括号补充说明
  const push = (raw) => { const t = clean(raw); if (!isJunk(t)) items.push(t) }

  // ① 模型按格式给出【待办·人来办】段 → 逐行取
  const seg = (s.match(/【待办[·・]人来办】([\s\S]*?)(?=\n【|$)/) || [])[1] || ''
  for (const raw of seg.split('\n')) push(raw)

  // ② 行内标注：**真正的待办在【必须人去办】标记之前**，标记之后往往只是
  // 「（中，依据：《…》条款）。」这类严重度批注。旧实现（2026-09-29 实测）产出
  // 「中，依据：《微短剧创作生产及内容审核技术规范》版权审核条款）。」这种垃圾条目。
  for (const ln of s.split('\n')) {
    const i = ln.search(HUMAN_MARK)
    if (i < 0) continue
    const before = ln.slice(0, i).replace(/[\s\-—–:：,，、*]+$/, '')
    const after = ln.slice(i).replace(HUMAN_MARK, '')
    push(clean(before).length >= 5 ? before : after)
  }
  return [...new Set(items)]
}
