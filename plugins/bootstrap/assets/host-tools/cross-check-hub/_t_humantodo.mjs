// extractHumanTodo 单元测试
// 用例取自 2026-09-29 E1 第 1 集剧本 UAT 的**真实输出片段**：
// 旧实现把「（中，依据：…）」这类严重度批注当成了待办条目。
import { extractHumanTodo } from './review-lib.mjs'

const cases = [
  {
    name: 'GLM 式：事项在前、批注在后（旧实现抓成垃圾条目）',
    text: `【问题】
1. 版权来源未声明（是否改编自网文、查重/授权结果均无），与原著关联度无法核实——【必须人去办】（中，依据：《微短剧创作生产及内容审核技术规范》版权审核条款）。
2. 超自然"沾福"金手指 +"祟"设定是否触发苔花标/额外备案未确认——【必须人去办】（低）。
3. 剧本层面无违规，无需整改。【片内可改】`,
    expect: ['版权来源未声明（是否改编自网文、查重/授权结果均无），与原著关联度无法核实',
             '超自然"沾福"金手指 +"祟"设定是否触发苔花标/额外备案未确认'],
  },
  {
    name: '混元式：行首标记 + 事后只有括号说明',
    text: `【问题】
1. 【必须人去办】（授权/查重需人办理）剧本未说明是否改编自网文。
2. 静帧槽偏多，可删。【片内可改】`,
    // 标记在行首 → 取标记之后的正文；"2." 无标记 → 不进待办
    expect: ['授权/查重需人办理）剧本未说明是否改编自网文。'],
  },
  {
    name: '按格式给出【待办·人来办】段',
    text: `【问题】
1. 分类分级未确认。【必须人去办】
【建议】
1. 尽快办理。
【待办·人来办】
- 网文改编授权/查重需人工核实并出具授权文件。
- 分类分级额外备案确认（人工）
- （无）
  不因此阻断交付判定。`,
    expect: ['网文改编授权/查重需人工核实并出具授权文件。', '分类分级额外备案确认（人工）', '分类分级未确认。'],
  },
]

let bad = 0
for (const c of cases) {
  const got = extractHumanTodo(c.text)
  const ok = got.length === c.expect.length && c.expect.every(e => got.includes(e))
  if (!ok) bad++
  console.log(`${ok ? '✓' : '✗'} ${c.name}`)
  console.log(`    得到 ${got.length} 条（期望 ${c.expect.length}）: ${JSON.stringify(got.map(x => x.slice(0, 46)))}`)
}
const junk = /^[高初中]\s*[，,]\s*依据/
console.log(junk.test('中，依据：x') ? '✓ 垃圾形态仍被过滤器命中' : '✗ 过滤器失效')
console.log(bad ? `\n❌ ${bad} 条不符预期` : '\n✅ 全部符合预期')
process.exit(bad ? 1 : 0)
