// 离线重解析：从 drama-review 的运行日志里提取各家**原文**，用当前 review-lib 重新裁决。
// 用途：判据修好后回放历史结论，不重复调用模型（不烧配额），并能直接对比新旧差异。
// 用法: node _replay_verdict.mjs <日志文件>
import { readFileSync } from 'fs'
import { extractVerdict, countSeverity, classifyCompliance } from './review-lib.mjs'

const logFile = process.argv[2]
if (!logFile) { console.error('用法: node _replay_verdict.mjs <日志文件>'); process.exit(1) }

// ⚠ 必须剥掉行尾 \r：产线 uat_review.py 用 Python 文本模式写日志 → Windows 上是 CRLF，
//   而行尾锚点（^...$）会把残留的 \r 当字符 → 一行都匹配不上，静默"提取到 0 条"。
const lines = readFileSync(logFile, 'utf8').split('\n').map(l => l.replace(/\r$/, ''))
const HEAD = /^─{8} (.+?) \((.+?)\) ─{8}$/
const ROLE = /^【角色】(?:\u200b)?(\S+?)\s{2,}/
const SEP = /^[═█]/

let curRole = null, curModel = null, curId = null, buf = []
const recs = []
const flush = () => {
  if (curRole && curModel) recs.push({ role: curRole, model: curModel, id: curId, text: buf.join('\n').trim() })
  buf = []
}
for (const ln of lines) {
  const rm = ln.match(ROLE)
  if (rm) { flush(); curRole = rm[1]; curModel = null; continue }
  const hm = ln.match(HEAD)
  if (hm) { flush(); curModel = hm[1]; curId = hm[2]; continue }
  if (SEP.test(ln)) { flush(); curModel = null; continue }
  if (curModel !== null) buf.push(ln)
}
flush()

// 同一 role|model 取最后一组（防日志重复段）
const map = new Map()
for (const r of recs) if (r.text) map.set(`${r.role}|${r.model}`, r)
const uniq = [...map.values()]

console.log(`来源: ${logFile}`)
console.log(`提取到 ${uniq.length} 条模型输出\n`)
console.log('角色/家'.padEnd(24) + '新裁决'.padEnd(10) + '严重度(高中低)'.padEnd(16) + '说明')
console.log('─'.repeat(104))
for (const r of uniq) {
  const v = extractVerdict(r.text)                      // strict=true（= gate 角色判法）
  const vl = extractVerdict(r.text, false, { strict: false })  // 关闭矛盾检测
  const s = countSeverity(r.text)
  const tag = v.reason ? '⛔拦截' : v.pass ? '✅通过' : '❌不通过'
  const lax = vl.pass ? '通过' : '不通过'
  let note = `[严格:${tag}] [宽松:${lax}] ${v.reason || ''}`
  if (r.role === '平台合规') {
    const cc = classifyCompliance(r.text)
    const downgrade = !v.pass && !v.reason && cc.inFilm.length === 0
    note = `片内可改 ${cc.inFilm.length} 条 / 必须人去办 ${cc.humanOnly.length} 条` +
           (downgrade ? '  → 按防漂移④【降级为通过】' : '') + (v.reason ? `  (${v.reason})` : '')
  }
  console.log(`${(r.role + '/' + r.model).padEnd(24)}${tag.padEnd(10)}` +
              `${(`${s.高}/${s.中}/${s.低}`).padEnd(16)}${note}`)
}
