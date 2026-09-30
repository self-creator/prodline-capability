// classifyCompliance / hasHighSeverity 单元测试
// 用例全部取自 2026-09-29 第 1 集剧本复检的**真实输出片段**（含踩过的假阳性）
import { classifyCompliance } from './review-lib.mjs'

const cases = [
  {
    name: '混元式：3条人去办 + 1条"片内可改事项不在本次范围"说明句',
    text: `【问题】
1. 版权：剧本未说明是否改编自网文及有无授权。→ 需人工确认；严重度：中；【必须人去办】（授权/查重需人办理）
2. 内容红线：含超自然描写。→ 需人工确认；严重度：中；【必须人去办】（分级备案需人办理）
3. 分类分级：是否需额外备案未明。→ 需人工确认；严重度：中；【必须人去办】
4. AI 标识：剧本层面计划采用标注，无违规。→ 无实质问题（片内可改事项不在本次范围）

【结论】不通过`,
    expect: { inFilm: 0, humanOnly: 3 },   // ← 修复前 inFilm=1（假阳性）
  },
  {
    name: 'DeepSeek 式：**片内可改** markdown 加粗标记',
    text: `【问题】
1. 高｜版权：未说明，属"必须人去办"。
4. 中｜AI 剧专项：多处静帧+后期补运动，**片内可改**。
5. 中｜场12 前2.5s 近全黑，**片内可改**。
7. 低｜分类分级未确认，**必须人去办**。

【结论】不通过`,
    expect: { inFilm: 2, humanOnly: 2 },
  },
  {
    name: 'GLM 式：【片内可改】方括号标记',
    text: `【问题】
1.【中 · 合规 · 需人工确认】静帧槽占比偏高，正处伪动态高危区。需成片质检确认。【片内可改】
2.【低 · 合规/AIGC标识 · 片内可改】交付模板需写死片尾标注。
3.【合规】涉政、色情、暴力逐项未命中。

【结论】通过`,
    expect: { inFilm: 2, humanOnly: 0 },
  },
  {
    name: '无任何分类标记',
    text: `【问题】
1. 前3秒没有冲突。

【结论】不通过`,
    expect: { inFilm: 0, humanOnly: 0 },
  },
]

let bad = 0
for (const c of cases) {
  const r = classifyCompliance(c.text)
  const ok = r.inFilm.length === c.expect.inFilm && r.humanOnly.length === c.expect.humanOnly
  if (!ok) bad++
  console.log(`${ok ? '✓' : '✗'} ${c.name}`)
  console.log(`    片内可改=${r.inFilm.length}(期望${c.expect.inFilm})  必须人去办=${r.humanOnly.length}(期望${c.expect.humanOnly})`)
  if (!ok) {
    console.log(`    inFilm: ${JSON.stringify(r.inFilm.map(x => x.slice(0, 40)))}`)
    console.log(`    humanOnly: ${JSON.stringify(r.humanOnly.map(x => x.slice(0, 40)))}`)
  }
}
console.log(bad ? `\n❌ ${bad} 条不符预期` : '\n✅ 全部符合预期')
process.exit(bad ? 1 : 0)
