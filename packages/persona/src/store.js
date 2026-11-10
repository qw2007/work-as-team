// 记忆文件的读写与「写之前先判一次」。
//
// 文件是真相，这份代码只是解析器：markdown 行里内嵌一小段 HTML 注释当字段，
// 不引入数据库、不引入向量库（§2 三铁律）。
//
// 行格式：
//   - 2026-10-27 王谦喝咖啡只喝冰美式不加糖 <!-- subj=王谦.drink pred=coffee val=冰美式 imp=8 src=user -->
// 没有那段注释的老行也必须能读：缺字段 = 未知，不排序、不删（§3.4）。

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'

const DATE_AT_START = /^(\d{4}-\d{2}-\d{2})\s+/
const DATE_ANYWHERE = /[（(](\d{4}-\d{2}-\d{2})[）)]/
const FIELD_BLOCK = /\s*<!--\s*([^>]*?)\s*-->\s*$/
const FIELD_PAIR = /([A-Za-z_]\w*)=("[^"]*"|[^\s]+)/g

export function normVal(value) {
  return String(value ?? '')
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[\s\p{P}\p{S}]/gu, '')
}

export function today() {
  return new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
}

function parseFields(block) {
  const fields = {}
  if (!block) return fields
  for (const match of block.matchAll(FIELD_PAIR)) {
    const key = match[1].toLowerCase()
    let value = match[2]
    if (value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1)
    fields[key] = value
  }
  return fields
}

export function parseEntry(line, file) {
  const trimmed = line.replace(/\s+$/, '')
  const bullet = trimmed.match(/^\s*[-*]\s+(.*)$/)
  if (!bullet) return null
  let rest = bullet[1]
  let fields = {}
  const block = rest.match(FIELD_BLOCK)
  if (block) {
    fields = parseFields(block[1])
    rest = rest.slice(0, block.index).trim()
  }
  let date = ''
  const atStart = rest.match(DATE_AT_START)
  if (atStart) {
    date = atStart[1]
    rest = rest.slice(atStart[0].length).trim()
  } else {
    const anywhere = rest.match(DATE_ANYWHERE)
    if (anywhere) date = anywhere[1]
  }
  if (!rest) return null
  return { raw: trimmed, line, date, text: rest, fields, file }
}

export function readEntries(file) {
  if (!existsSync(file)) return []
  const content = readFileSync(file, 'utf8')
  const entries = []
  for (const line of content.split('\n')) {
    const entry = parseEntry(line, file)
    if (entry) entries.push(entry)
  }
  return entries
}

// superseded_by 是判断性过时（人点头），invalid_at 是机械过期（日期到了）。
// 两者都只标不删。
export function statusOf(entry, now = today()) {
  const f = entry.fields || {}
  if (f.superseded_by) return 'superseded'
  if (f.invalid_at && f.invalid_at <= now) return 'invalid'
  return 'active'
}

export function isActive(entry, now = today()) {
  return statusOf(entry, now) === 'active'
}

// 「并档」和「过时」不是一回事，混在一起会两头出错：
//   过时（已过时：…）→ 内容变了，要能说「那是 X 月的事」（进 [旧的] 段）
//   并档（已并到：…）→ 同一件事已经在别处有正本，这里只剩个指针 —— 哪个段都不该出现，
//                        否则同一个事实在 prompt 里出现两遍（2026-10-30 实测的重复源）
export function isMerged(entry) {
  const f = entry.fields || {}
  return Boolean(f.merged_into) || /（已并到/.test(entry.text || '')
}

// ADD / NOOP / CONFLICT —— 判据是字符串比对，不叫模型（§3.2）。
export function decide(entries, candidate) {
  const active = entries.filter((e) => isActive(e))
  const key = (e) =>
    `${normVal(e.fields?.subj)}|${normVal(e.fields?.pred)}`
  const mine = `${normVal(candidate.subj)}|${normVal(candidate.pred)}`
  const haveSubj = Boolean(normVal(candidate.subj) && normVal(candidate.pred))

  if (haveSubj) {
    const same = active.filter((e) => key(e) === mine)
    if (same.length > 0) {
      const sameVal = same.find((e) => normVal(e.fields?.val) === normVal(candidate.val))
      if (sameVal) return { action: 'NOOP', existing: sameVal }
      return { action: 'CONFLICT', existing: same[0] }
    }
  }

  // 没有结构化字段的老行只能按文字比
  const dup = active.find((e) => normVal(e.text) === normVal(candidate.text))
  if (dup) return { action: 'NOOP', existing: dup }
  return { action: 'ADD' }
}

export function formatEntry(entry) {
  const pairs = []
  // invalid_at 是机械过期的唯一生产者（P10）：只由 remember 的 until 参数写进来，别的都不写。
  for (const key of ['subj', 'pred', 'val', 'imp', 'src', 'invalid_at']) {
    const value = entry[key] ?? entry.fields?.[key]
    if (value === undefined || value === null || value === '') continue
    const text = String(value)
    pairs.push(`${key}=${/\s/.test(text) ? `"${text}"` : text}`)
  }
  const block = pairs.length > 0 ? ` <!-- ${pairs.join(' ')} -->` : ''
  const date = entry.date ? `${entry.date} ` : ''
  return `- ${date}${entry.text}${block}`
}

function writeAtomic(file, content) {
  mkdirSync(dirname(file), { recursive: true })
  const temp = `${file}.tmp-${process.pid}`
  writeFileSync(temp, content, 'utf8')
  renameSync(temp, file)
}

export function appendEntry(file, entry) {
  const existing = existsSync(file) ? readFileSync(file, 'utf8') : ''
  const prefix = existing === '' || existing.endsWith('\n') ? existing : `${existing}\n`
  writeAtomic(file, `${prefix}${formatEntry(entry)}\n`)
  return true
}

// 真删（2026-10-30 用户拍板：`forget` 要能真删，不是标个 forgotten_at）。
// 真删的代价是切断接替链，所以必须留一行审计：谁、哪天、删了哪句原话、为什么。
// 审计落 memory/forgotten.md —— 它在 gitignore 里，不随记忆入库，但随快照备份。
export const AUDIT_FILE = 'forgotten.md'

export function removeLine(file, entry) {
  if (!existsSync(file)) return false
  const lines = readFileSync(file, 'utf8').split('\n')
  const index = lines.findIndex((line) => line.replace(/\s+$/, '') === entry.raw)
  if (index === -1) return false
  lines.splice(index, 1)
  writeAtomic(file, lines.join('\n'))
  return true
}

export function appendAudit(root, { date, who, raw, reason, at }) {
  const file = join(root, AUDIT_FILE)
  const head = existsSync(file) ? readFileSync(file, 'utf8') : '# 删掉的记忆\n\n谁删的、哪天删的、删了哪句原话、为什么。真删之前的那一句留着，事后能追问。\n'
  const line = `- ${date} ${who || '?'} 删了「${raw}」${reason ? ` ← ${reason}` : ''}${at ? ` (${at})` : ''}\n`
  writeAtomic(file, head.endsWith('\n') ? `${head}${line}` : `${head}\n${line}`)
  return file
}
// 只改字段块，不动正文 —— 「（已过时：…）」那类标注就落在这里。
export function setField(file, entry, key, value) {
  if (!existsSync(file)) return false
  const content = readFileSync(file, 'utf8')
  const lines = content.split('\n')
  const index = lines.findIndex((line) => line.replace(/\s+$/, '') === entry.raw)
  if (index === -1) return false
  const line = lines[index]
  const block = line.match(FIELD_BLOCK)
  const fields = parseFields(block ? block[1] : '')
  fields[key.toLowerCase()] = value
  const body = block ? line.slice(0, block.index) : line
  const pairs = Object.entries(fields).map(([k, v]) =>
    `${k}=${/\s/.test(String(v)) ? `"${v}"` : v}`,
  )
  lines[index] = `${body.replace(/\s+$/, '')} <!-- ${pairs.join(' ')} -->`
  writeAtomic(file, lines.join('\n'))
  return true
}
