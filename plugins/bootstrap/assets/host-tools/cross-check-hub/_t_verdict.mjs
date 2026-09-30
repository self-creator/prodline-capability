import { extractVerdict } from './review-lib.mjs'
const cases = [
  ['DeepSeek式: 数字列表+【高·xx】', '【问题】\n1. 【高·前3秒】0-3s 是氛围铺垫\n2. 【高·开头信息】大爷台词占满\n【结论】通过'],
  ['GLM式: 数字点+【中｜xx】',      '【问题】\n1.【中｜一眼看懂】听不懂\n【结论】通过'],
  ['短横线式: - 高',                '【问题】\n- 高：致命bug\n【结论】通过'],
  ['带尖括号: 【高严重度】',        '【问题】\n1. 【高严重度】问题描述\n【结论】通过'],
  ['正常通过(无问题)',              '【问题】\n无\n【结论】通过'],
  ['正常不通过',                    '【问题】\n1. 【高】崩了\n【结论】不通过'],
]
for (const [label, text] of cases) {
  const r = extractVerdict(text)
  console.log((r.reason ? '⛔' : r.pass ? '✅' : '❌').padEnd(3), label.padEnd(28), 'pass=' + r.pass, r.reason ? '| ' + r.reason : '')
}
