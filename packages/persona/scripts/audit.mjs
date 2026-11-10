// 只读审计：给「清洗存量记忆」出清单。**不改任何文件，不叫模型。**
//
// 用法：node scripts/audit.mjs <memory 目录>
//
// 为什么是审计器而不是清洗器：「哪条过时」是判断不是规则（§8.1），脚本不该自己决定。
// 它只负责**不遗漏**——把可疑行摆到人面前，每条附一句建议，人逐条点头。
//
// 五张清单：无日期 / 重复日期 / 同主题候选 / 已标过时 / 陈旧未提。

import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { isMerged, parseEntry, statusOf, today } from '../src/store.js'

const DATE_PREFIX_AGAIN = /^(\d{4}-\d{2}-\d{2})\s+/
const DATE_INLINE = /\d{4}-\d{2}-\d{2}/
const LEGACY_STALE = /[（(]\s*已过时/
// 并档（「（已并到 X）」）不是过时，是同一件事的正本在别处：它不该被当成重复候选，
// 也不该出现在「带已过时」清单里 —— 否则清洗过的库每次审计都还在报同样几对。
const SECTION_DATE = /^##+\s*(\d{4}-\d{2}-\d{2})\s*$/
const STOP = new Set([
  '我们', '他们', '你们', '这个', '那个', '一个', '没有', '就是', '可以', '已经', '还是',
  '现在', '时候', '因为', '所以', '但是', '如果', '不是', '什么', '怎么', '这样', '那样',
  '知道', '觉得', '东西', '事情', '自己', '别人', '一次', '一直', '一下', '今天', '昨天',
])

// 关键词 = 中文双字 + 英文/数字词。用作「同主题」的粗判据，不追求精确。
export function keywords(text) {
  const words = new Set()
  for (const run of String(text).match(/[\p{Script=Han}]+/gu) || []) {
    for (let i = 0; i + 2 <= run.length; i += 1) {
      const bigram = run.slice(i, i + 2)
      if (!STOP.has(bigram)) words.add(bigram)
    }
  }
  for (const word of String(text).match(/[A-Za-z0-9][A-Za-z0-9._/-]{2,}/g) || []) {
    words.add(word.toLowerCase())
  }
  return words
}

function overlap(a, b) {
  let shared = 0
  for (const word of a) if (b.has(word)) shared += 1
  const union = a.size + b.size - shared
  return union === 0 ? 0 : shared / union
}

export function audit(entries, { now = today(), staleDays = 90, dupThreshold = 0.34 } = {}) {
  const today_ = new Date(`${now}T00:00:00+08:00`)
  const noDate = []
  const inlineDate = []
  const doubledDate = []
  const marked = []
  const stale = []

  for (const entry of entries) {
    // 「称呼：」「**传输层**：」这类定义/常设行本来就不带日期，不算脏。
    const standing = /[：:]/.test(entry.text.slice(0, 40))
    if (!entry.date && !standing) {
      if (DATE_INLINE.test(entry.text)) inlineDate.push(entry)
      else noDate.push(entry)
    }
    if (entry.date && DATE_PREFIX_AGAIN.test(entry.text)) doubledDate.push(entry)

    const status = statusOf(entry, now)
    if (status !== 'active' || LEGACY_STALE.test(entry.text)) marked.push({ entry, status })

    const age = entry.date ? (today_ - new Date(`${entry.date}T00:00:00+08:00`)) / 86400000 : null
    const imp = Number(entry.fields?.imp ?? NaN)
    if (age !== null && age >= staleDays && (Number.isNaN(imp) || imp <= 3)) stale.push({ entry, age })
  }

  const live = entries.filter((entry) => !isMerged(entry))
  const words = live.map((entry) => keywords(entry.text))
  const similar = []
  for (let i = 0; i < live.length; i += 1) {
    for (let j = i + 1; j < live.length; j += 1) {
      if (words[i].size < 3 || words[j].size < 3) continue
      const score = overlap(words[i], words[j])
      if (score < dupThreshold) continue
      similar.push({ a: live[i], b: live[j], score, shared: [...words[i]].filter((w) => words[j].has(w)) })
    }
  }
  similar.sort((x, y) => y.score - x.score)

  return { noDate, inlineDate, doubledDate, similar, marked, stale, total: entries.length }
}

function show(entry) {
  const where = entry.file.split(/[\\/]/).slice(-1)[0]
  const date = entry.date || '无日期'
  return `- \`${where}\` ${date} ${entry.text.slice(0, 90)}`
}

function main() {
  const root = process.argv[2]
  if (!root || !existsSync(root)) {
    console.error('用法：node scripts/audit.mjs <memory 目录>')
    process.exit(2)
  }
  const files = []
  for (const name of readdirSync(root)) {
    // appraisal.learned.md 是「她学到的裁判案例」（P8），格式像条目但不是记忆，别混进来。
    // 不是记忆条目的两个文件：她学到的裁判案例、真删的审计台账。
    if (name.endsWith('.md') && name !== 'appraisal.learned.md' && name !== 'forgotten.md') files.push(join(root, name))
  }
  const peopleDir = join(root, 'people')
  if (existsSync(peopleDir)) {
    for (const name of readdirSync(peopleDir)) {
      if (name.endsWith('.md')) files.push(join(peopleDir, name))
    }
  }

  const entries = []
  let tagged = 0
  for (const file of files) {
    let sectionDate = ''
    for (const line of readFileSync(file, 'utf8').split('\n')) {
      const heading = line.match(SECTION_DATE)
      if (heading) {
        sectionDate = heading[1]
        continue
      }
      // 非日期的小节（如「## 没做完的」）不继承上一节的日期，否则会给一批条目安错日期。
      if (/^##+\s/.test(line)) {
        sectionDate = ''
        continue
      }
      const entry = parseEntry(line, file)
      if (!entry) continue
      // state.md 按「## 2026-10-29」分节，行自己不写日期 —— 用节标题兜底。
      if (!entry.date && sectionDate) entry.date = sectionDate
      if (entry.fields && Object.keys(entry.fields).length > 0) tagged += 1
      entries.push(entry)
    }
  }

  const report = audit(entries)
  const out = []
  out.push(`# 记忆审计（只读）\n`)
  out.push(
    `看的是 \`${root}\`，${files.length} 个文件、${report.total} 条；其中 ${tagged} 条带字段块，` +
      `${report.total - tagged} 条只有正文（\`imp\` 未知，排序按中位处理）。**没有改任何东西。**\n`,
  )

  out.push(`## 1. 无日期（不可审计）— ${report.noDate.length} 条\n`)
  out.push(`缺日期 = 三个月后没人能判断它对不对。建议补日期，或标「日期未知」。\n`)
  for (const entry of report.noDate) out.push(show(entry))

  out.push(`\n## 1b. 日期只写在正文里 — ${report.inlineDate.length} 条\n`)
  out.push(`正文里有日期但不在行首。能救，优先级低；补到行首之后排序才算得准。\n`)
  for (const entry of report.inlineDate) out.push(show(entry))

  out.push(`\n## 2. 日期写了两次 — ${report.doubledDate.length} 条\n`)
  out.push('- 「2026-10-30 2026-10-30 …」这种，是写入时日期已经带在正文里。建议删掉正文里多余那个。\n')
  for (const entry of report.doubledDate) out.push(show(entry))

  out.push(`\n## 3. 同主题候选 — ${report.similar.length} 对\n`)
  out.push(`关键词重叠高、说法不同。**不是自动判重复**，是请人看一眼：是新值、还是同一件事写了两遍。\n`)
  for (const pair of report.similar.slice(0, 20)) {
    out.push(`- ${(pair.score * 100).toFixed(0)}% 重合（${pair.shared.slice(0, 6).join('、')}）`)
    out.push(`  - A ${show(pair.a)}`)
    out.push(`  - B ${show(pair.b)}`)
  }

  out.push(`\n## 4. 带「已过时」的行 — ${report.marked.length} 条\n`)
  out.push(
    `本来就该留着（只标不删）。这份清单给人**确认标注靠不靠谱**用，注意两种情形都要看：` +
      `「本条已被替代」（该标）与「本条里在讲一个旧值」（标的是别人，别误删）。\n`,
  )
  for (const { entry, status } of report.marked) out.push(`${show(entry)}（${status}）`)

  out.push(`\n## 5. 陈旧未提 — ${report.stale.length} 条\n`)
  out.push(`>90 天没更新、且 \`imp\` ≤3 或没写重要度。建议**标 dormant，不删**。\n`)
  for (const { entry, age } of report.stale) out.push(`${show(entry)}（${Math.round(age)} 天）`)

  console.log(out.join('\n'))
}

const invoked = (process.argv[1] || '').replace(/\\/g, '/').endsWith('/scripts/audit.mjs')
if (invoked) main()
