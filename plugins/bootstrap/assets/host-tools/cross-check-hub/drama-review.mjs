// 短剧创作分角色复检执行器
// 用法: node drama-review.mjs <payload.json> [--roles=受众,创作者,平台合规]
// payload: { "title": "...", "prompt": "...", "dimensions"?: ["受众","创作者","平台合规"] }
// 退出码: 0=无硬门禁问题 | 1=用法/配置错误 | 2=合规硬门禁不通过
//
// ── 为什么是这个形态（回答"三模型交叉复检还要不要"）─────────────────────────
//   cross-check.mjs     = 1 个问题 × 3 家   → 同质冗余，解决"对不对"（抗单模型幻觉），产出【置信度】
//   drama-review.mjs    = N 个角色 × 3 家   → 异质互补，解决"全不全"（覆盖专业盲区），产出【覆盖面】
//   两者正交、不可互相替代：**分角色不等于取消交叉**——每个角色内部仍是三家交叉裁决。
//
// ⚠ 三条硬规则（都是踩过坑写进去的）：
//   1. 不要把三个角色合并成一次调用 —— 会同时丢掉"交叉裁决"与"角色区分"，
//      且 fail-closed 只认单个【结论】行，合并后无法判定该结论属于哪个角色。
//   2. 三个角色的**权力不对等**（见 ROLE_META）——合规有一票否决，创作者只出待修清单，
//      受众纯粹是信号。若让主观的"受众"也持否决权，将永远有人不满意 → 无限迭代（这正是
//      2026-09-28 分镜脚本漂移事故的机制）。
//   3. 合规视角强制区分【片内可改】与【必须人去办】——后者（备案/资质/授权/查重/跨境）
//      单列待办，**不进迭代**（防漂移条款④的机读出口）。

import { readFileSync, writeFileSync } from 'fs'
import { DIMENSIONS, DRAMA_DIMENSIONS, buildSystemPrompt } from './dimensions.js'
import {
  MODELS, MAX_INPUT_BYTES, redact, makeCloud, askWithRetry, extractVerdict, extractHumanTodo,
  countSeverity, classifyCompliance,
} from './review-lib.mjs'

// 强制"单一视角"，否则模型会自然而然融成一个泛化评审、三角色答案趋于同质
const ROLE_PREFIX = `【本次复检只启用一个视角】
你必须自始至终只以该角色的身份思考与判断：
- 本角色清单之外的事（别的角色才关心的）一律不写，即使你觉得很重要；
- 不要写"综合来看"、不要给跨视角总结；你的结论只代表这一个角色；
- 信息不足时写"需更多信息"，不要替别的角色猜。

`

// power: gate(硬门禁/可否决) | advise(可迭代建议/不阻断) | signal(纯信号/仅排序)
const ROLE_META = {
  受众: { power: 'signal', label: '吸引力信号', okWord: '有留存信号', badWord: '有划走风险' },
  创作者: { power: 'advise', label: '可迭代建议', okWord: '无阻塞问题', badWord: '有待修问题' },
  平台合规: { power: 'gate', label: '硬门禁', okWord: '未发现违规', badWord: '发现违规' },
}

// ---------- 参数与护栏 ----------
const args = process.argv.slice(2)
const roleArg = args.find(a => a.startsWith('--roles='))
const payloadFile = args.find(a => !a.startsWith('--'))

if (!payloadFile) {
  console.error('用法: node drama-review.mjs <payload.json> [--roles=受众,创作者,平台合规]')
  process.exit(1)
}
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

let roles = payload.dimensions || (roleArg ? roleArg.slice(8).split(',') : DRAMA_DIMENSIONS)
roles = roles.map(r => r.trim()).filter(Boolean)
const unknown = roles.filter(r => !DIMENSIONS[r])
if (roles.length === 0 || unknown.length) {
  console.error(`角色不合法: ${unknown.join(', ') || '(空)'}。可用: ${Object.keys(DIMENSIONS).join(' ')}\n` +
                `短剧推荐: ${DRAMA_DIMENSIONS.join(', ')}`)
  process.exit(1)
}

const userMsg = `复检主题：${payload.title || '未命名'}\n\n${payload.prompt}`
const payloadBytes = Buffer.byteLength(userMsg, 'utf8')
if (payloadBytes > MAX_INPUT_BYTES) {
  console.error(`拒绝执行：payload ${(payloadBytes / 1024).toFixed(0)}KB 超过 ${MAX_INPUT_BYTES / 1024}KB 上限` +
                `（每个角色都要 ×3 家，费用按角色数放大）。请先拆分或摘要。`)
  process.exit(1)
}

// ---------- 执行：每个角色跑一批三家 ----------
const cloud = makeCloud()
console.log(`短剧分角色复检启动：${payload.title || ''} (${new Date().toLocaleString()})`)
console.log(`角色: [${roles.join(', ')}] → 共 ${roles.length} 批 × ${MODELS.length} 家 = ${roles.length * MODELS.length} 次调用`)
console.log(`payload: ${(payloadBytes / 1024).toFixed(1)}KB/${MAX_INPUT_BYTES / 1024}KB | 单家超时 240s\n`)

const batches = []

for (const role of roles) {
  const sys = ROLE_PREFIX + buildSystemPrompt([role])
  const settled = await Promise.allSettled(
    MODELS.map(m => askWithRetry(cloud, m.id, sys, userMsg).then(r => ({ ...m, r }))),
  )

  const votes = []
  console.log(`\n${'═'.repeat(72)}\n【角色】${role}  —— ${ROLE_META[role]?.label || ''}\n${'═'.repeat(72)}`)
  for (const s of settled) {
    if (s.status === 'fulfilled') {
      const { name, id, r } = s.value
      console.log(`\n──────── ${name} (${id}) ────────`)
      console.log(r.text || '(空输出)')
      if (r.truncated) console.log('(注：该家输出触达 max_tokens 被截断)')
      // 矛盾检测只对硬门禁角色启用（受众的"高"= 划走风险、创作者的"高"= 优先级，
      // 都不等于验收不通过；详见 review-lib.extractVerdict 的 strict 说明）
      const strict = ROLE_META[role]?.power === 'gate'
      const v = extractVerdict(r.text, r.truncated, { strict })
      votes.push({ model: name, pass: v.pass, reason: v.reason, text: r.text, usage: r.usage,
                   sev: countSeverity(r.text),
                   humanTodo: role === '平台合规' ? extractHumanTodo(r.text) : [] })
    } else {
      const reason = s.reason?.error?.message || s.reason?.message || String(s.reason)
      console.log(`\n──────── 调用失败 ────────\n${redact(reason)}`)
      votes.push({ model: '（某家）', pass: false, reason: '', callFailed: true, text: '', humanTodo: [] })
    }
  }

  const callFailed = votes.filter(v => v.callFailed).length
  const parseFailed = votes.filter(v => !v.callFailed && v.reason).length
  const normal = votes.filter(v => !v.callFailed && !v.reason)
  const passed = normal.filter(v => v.pass).length
  const failed = normal.length - passed

  let verdict, complete = true
  if (callFailed > 0) {
    verdict = `❌ 仅 ${votes.length - callFailed}/${MODELS.length} 家返回——本角色交叉不完整，不得据此放行`
    complete = false
  } else if (parseFailed > 0) {
    verdict = `❌ ${parseFailed} 家结论不可解析/被截断（fail-closed）——本角色判定无效`
    complete = false
  } else if (failed === 0) {
    verdict = `✅ 三家一致：${ROLE_META[role]?.okWord || '通过'}`
  } else if (passed === 0) {
    verdict = `❌ 三家一致：${ROLE_META[role]?.badWord || '不通过'}`
  } else {
    verdict = `⚠️ 分歧 ${passed}:${failed}（多数派=${passed > failed ? '通过' : '不通过'}）` +
              '——少数派意见需逐条评估'
  }

  // 严重度分布（三家合计）——让"建议/信号"类角色的强度可量化，而不只是一个通过/不通过
  const sev = { 高: 0, 中: 0, 低: 0 }
  for (const v of votes) if (v.sev) for (const k of ['高', '中', '低']) sev[k] += v.sev[k]
  console.log(`\n【${role} 严重度分布·三家合计】高 ${sev.高} / 中 ${sev.中} / 低 ${sev.低}`)

  batches.push({ role, votes, verdict, complete, passed, failed, sev,
                 humanTodo: [...new Set(votes.flatMap(v => v.humanTodo))] })
}

// ---------- 分歧矩阵 ----------
console.log(`\n\n${'█'.repeat(72)}\n█  分歧矩阵（角色 × 家）\n${'█'.repeat(72)}`)
const head = ['角色'.padEnd(10), ...MODELS.map(m => m.name.padEnd(11)), '角色裁决'].join('')
console.log(head)
console.log('─'.repeat(head.length))
for (const b of batches) {
  const cells = b.votes.map(v => {
    const t = v.callFailed ? '调用失败' : v.reason ? '解析失败' : v.pass ? '通过' : '不通过'
    return t.padEnd(11)
  })
  console.log([b.role.padEnd(10), ...cells, b.verdict].join(''))
}

// ---------- 分级裁决（权力不对等） ----------
console.log(`\n${'█'.repeat(72)}\n█  分级裁决（三视角权力不对等）\n${'█'.repeat(72)}`)

const gate = batches.find(b => ROLE_META[b.role]?.power === 'gate')
const advises = batches.filter(b => ROLE_META[b.role]?.power === 'advise')
const signals = batches.filter(b => ROLE_META[b.role]?.power === 'signal')

let exitCode = 0

// ① 硬门禁
if (gate) {
  if (!gate.complete) {
    console.log(`\n【硬门禁·${gate.role}】❌ 交叉不完整，本次不得放行（先查明失败原因并重跑）`)
    exitCode = 2
  } else {
    // 防漂移条款④的机读落地：把"不通过"里**理由全属【必须人去办】**的家降级。
    // 依据：改片子/改文档解决不了的事项（备案、授权、查重）不是本次复检该解决的问题，
    // 拿它判不通过 = 无意义返工 = 漂移。降级必须明示，不得静默。
    const failing = gate.votes.filter(v => !v.callFailed && !v.reason && !v.pass)
    const realFail = failing.filter(v => classifyCompliance(v.text).inFilm.length > 0)
    const demoted = failing.filter(v => classifyCompliance(v.text).inFilm.length === 0)
    gate.realFail = realFail.length
    gate.demoted = demoted.map(v => v.model)

    if (demoted.length) {
      console.log(`\n【硬门禁·${gate.role}】↩️ ${demoted.length} 家判「不通过」，但理由**全部**属【必须人去办】` +
                  `（${demoted.map(v => v.model).join('、')}）—— 按防漂移④**降级为通过**` +
                  '（改片子解决不了 ≠ 片内缺陷），其事项转入下方待办。')
    }
    if (realFail.length >= 2) {
      console.log(`\n【硬门禁·${gate.role}】❌ ${realFail.length} 家指出【片内可改】问题（多数派）—— 必须处理后再交付`)
      exitCode = 2
    } else if (realFail.length === 1) {
      console.log(`\n【硬门禁·${gate.role}】⚠️ 仅 1 家指出【片内可改】问题（其他家未报）—— ` +
                  '**待人工裁决**，不自动阻断；请人工核对该家列出的依据条款')
    } else if (failing.length === 0) {
      console.log(`\n【硬门禁·${gate.role}】✅ 三家一致未发现违规`)
    } else {
      console.log(`\n【硬门禁·${gate.role}】✅ 无【片内可改】违规（判不通过者理由全属人来办，已降级）`)
    }
  }
}

// ② 可迭代建议
for (const b of advises) {
  if (!b.complete) {
    console.log(`\n【建议·${b.role}】⚠️ 交叉不完整，意见仅供参考`)
  } else if (b.failed >= 1) {
    console.log(`\n【建议·${b.role}】${b.failed}/${MODELS.length} 家提出待修问题 —— ` +
                '列入待修清单（**不阻断交付**，由人决定改不改、改哪条）')
  } else {
    console.log(`\n【建议·${b.role}】✅ 三家未提出阻塞问题`)
  }
}

// ③ 纯信号
for (const b of signals) {
  if (!b.complete) {
    console.log(`\n【信号·${b.role}】⚠️ 交叉不完整，信号不可用`)
  } else {
    const n = b.votes.filter(v => !v.pass).length
    console.log(`\n【信号·${b.role}】${n ? `⚠️ ${n}/${MODELS.length} 家判有划走风险` : '✅ 三家认为留得住'}` +
                ' —— **仅作优先级排序，不影响是否交付**')
  }
}

// ④ 待办·人来办（防漂移出口：不阻断、不进迭代）
const todos = [...new Set(batches.flatMap(b => b.humanTodo))]
console.log(`\n${'─'.repeat(72)}\n【待办·人来办】代码与剪辑都解决不了的（备案/资质/授权/查重/跨境等）`)
if (todos.length) {
  for (const t of todos) console.log(`  · ${t}`)
  console.log('  ⚠ 此类事项**不作为本次复检的修复目标**，由用户线下办理；不因此阻断交付判定。')
} else {
  console.log('  （无）')
}

// ---------- token 用量 ----------
console.log(`\n${'─'.repeat(72)}\n【token 用量】`)
let tot = 0
for (const b of batches) {
  let p = 0, c = 0
  for (const v of b.votes) {
    const u = v.usage
    if (u) { p += u.prompt_tokens || 0; c += u.completion_tokens || 0 }
  }
  tot += p + c
  console.log(`  ${b.role.padEnd(8)} prompt=${p} completion=${c}`)
}
console.log(`  合计 ≈ ${tot} tokens（${roles.length} 批 × ${MODELS.length} 家）`)

console.log(`\n最终退出码: ${exitCode} —— ` +
            (exitCode === 0 ? '无硬门禁问题（建议/信号请人工取舍）'
                            : '硬门禁不通过（仅合规视角有否决权）'))

// ---------- 结果落盘（可离线回放：改判据后无需重跑，不重复烧配额） ----------
// 落盘含每家**原文**，因此新的 extractVerdict / 新的分级规则可直接在本地重放验证。
try {
  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
  const outJson = payloadFile.replace(/\.json$/i, '') + `_result_${stamp}.json`
  writeFileSync(outJson, JSON.stringify({
    title: payload.title || '', roles, modelIds: MODELS.map(m => m.id),
    createdAt: new Date().toISOString(), payloadBytes, exitCode,
    batches: batches.map(b => ({
      role: b.role, verdict: b.verdict, complete: b.complete,
      passed: b.passed, failed: b.failed, sev: b.sev, humanTodo: b.humanTodo,
      realFail: b.realFail ?? null, demoted: b.demoted ?? null,
      votes: b.votes.map(v => ({
        model: v.model, pass: v.pass, reason: v.reason,
        callFailed: !!v.callFailed, text: v.text,
      })),
    })),
  }, null, 2), 'utf8')
  console.log(`结果已落盘（可用于离线重解析）: ${outJson}`)
} catch (e) {
  console.log(`⚠ 结果落盘失败（不影响本次裁决）: ${redact(e.message)}`)
}

process.exit(exitCode)
