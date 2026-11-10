// 叫法（小名）：她可以学，因为「叫这个名字时该不该应」不等于「把谁升到要紧位置」。
//
// 存在 `memory/aliases.md` 而不是 `persona/people.seed.json`：
//   · `persona/` 是 `:ro` 挂载 + `root:root`，她写会 EROFS（P8 实测过）；
//   · `memory/` 是 `10001` + rw，而且进 `pull-brain-memory.sh` 快照 —— 熟了的东西要能恢复。
//
// 一行一个人：
//   - 100000000 老张、张哥（群昵称，2026-10-31）
// 故意不存「最后用过的时间」：匹配发生在 app 侧，她不知道什么时候被叫过；
// 编一个假时间比没有更糟。清理靠三条明路：他说「别这么叫」、她自己删、人工删文件。
import { existsSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const ALIAS_FILE = 'aliases.md'
export const ALIAS_MAX = 6
export const ALIAS_LEN_MAX = 12
const HEADER = '# 叫法（她自己记的，可以删；一行一个人）'
const LINE = /^-\s*(\d{5,12})\s+(.+?)\s*$/
const TAIL = /[（(]([^（()）]*)[）)]\s*$/

export function aliasFileOf(memoryDir) {
  return join(memoryDir, ALIAS_FILE)
}

// `- qq 老张、张哥（群昵称，2026-10-31）` → { qq, aliases, source, at, raw }
export function parseAliasLine(line) {
  const m = LINE.exec(String(line ?? '').trim())
  if (!m) return null
  let body = m[2]
  let meta = ''
  const tail = TAIL.exec(body)
  if (tail) {
    meta = tail[1].trim()
    body = body.slice(0, tail.index).trim()
  }
  const aliases = body
    .split(/[、,，/]/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (!aliases.length) return null
  const [source = '', at = ''] = meta.split(/[,，]/).map((s) => s.trim())
  return { qq: m[1], aliases, source, at, raw: String(line).trim() }
}

// 详细的内部视角（文件路径、原始行、是否存在）。**不导出给宿主**：
// 宿主只要「谁有几个叫法」，多给的字段迟早会被误用成第二份真相。
export function readAliasFile(memoryDir) {
  const file = aliasFileOf(memoryDir)
  const list = []
  if (!existsSync(file)) return { file, list, map: new Map(), present: false }
  const map = new Map()
  for (const line of readFileSync(file, 'utf8').split('\n')) {
    const one = parseAliasLine(line)
    if (!one) continue
    list.push(one)
    map.set(one.qq, one)
  }
  return { file, list, map, present: true }
}

// 给宿主（`brain/server.mjs` 的 `GET /aliases`）的契约，只有这一条：
//   readAliases(memoryDir) → { "100000000": ["老张", "张哥"] }
// 文件不存在 → `{}`；坏行跳过；**任何情况都不抛**。
// 解析只有这一份 —— 宿主再写一遍就是 ORDER 事故那样，两份格式一定会漂。
export function readAliases(memoryDir) {
  const out = {}
  let rows = []
  try {
    rows = readAliasFile(memoryDir).list
  } catch {
    return out
  }
  for (const one of rows) {
    if (!one?.qq || !Array.isArray(one.aliases) || !one.aliases.length) continue
    out[one.qq] = [...one.aliases]
  }
  return out
}

export function aliasesFor(memoryDir, qq) {
  const { map } = readAliasFile(memoryDir)
  return map.get(String(qq ?? ''))?.aliases ?? []
}

function writeLines(file, lines) {
  const tmp = `${file}.tmp`
  writeFileSync(tmp, `${lines.join('\n')}\n`, 'utf8')
  renameSync(tmp, file)
}

function readRawLines(file) {
  if (!existsSync(file)) return []
  return readFileSync(file, 'utf8').split('\n').filter((l) => l.trim() !== '')
}

function formatLine(qq, aliases, source, at) {
  const meta = [source, at].filter(Boolean).join('，')
  return `- ${qq} ${aliases.join('、')}${meta ? `（${meta}）` : ''}`
}

export function addAlias({ memoryDir, qq, alias, source = '', at = '' }) {
  const who = String(qq ?? '').trim()
  const name = String(alias ?? '').trim()
  if (!/^\d{5,12}$/.test(who)) return { ok: false, message: '不知道这是谁的叫法（qq 不对）。' }
  if (!name) return { ok: false, message: '叫法是空的，这次没记。' }
  if (name.length > ALIAS_LEN_MAX) return { ok: false, message: `叫法太长（最多 ${ALIAS_LEN_MAX} 个字）。` }
  if (/[\s、,，/（）()]/.test(name)) return { ok: false, message: '叫法里不要有空格或标点。' }

  const file = aliasFileOf(memoryDir)
  const rows = readRawLines(file)
  const kept = []
  let current = null
  for (const line of rows) {
    if (line.trim() === HEADER) continue
    const one = parseAliasLine(line)
    if (!one) {
      kept.push(line)
      continue
    }
    if (one.qq === who) current = one
    else kept.push(line)
  }

  const aliases = current ? [...current.aliases] : []
  if (aliases.includes(name)) {
    return { ok: true, already: true, aliases, message: `「${name}」她本来就知道。` }
  }
  if (aliases.length >= ALIAS_MAX) {
    return { ok: false, aliases, message: `一个人最多记 ${ALIAS_MAX} 个叫法，得先删一个。` }
  }
  aliases.push(name)
  const line = formatLine(who, aliases, source || current?.source || '', at || current?.at || '')
  return { ok: true, aliases, line, message: `记下了：${who} 也可以叫「${name}」。` }
}

// 写盘与上面分开放：测试要能在不碰真文件的情况下看结果，工具调用才会落盘。
export function saveAlias({ memoryDir, qq, alias, source = '', at = '' }) {
  const res = addAlias({ memoryDir, qq, alias, source, at })
  if (!res.ok || res.already) return res
  const file = aliasFileOf(memoryDir)
  const rows = readRawLines(file)
  const kept = []
  for (const line of rows) {
    if (line.trim() === HEADER) continue
    const one = parseAliasLine(line)
    if (one && one.qq === String(qq).trim()) continue
    kept.push(line)
  }
  kept.push(res.line)
  writeLines(file, [HEADER, ...kept])
  return res
}

export function removeAlias({ memoryDir, qq, alias }) {
  const who = String(qq ?? '').trim()
  const name = String(alias ?? '').trim()
  if (!name) return { ok: false, message: '要删哪个叫法？' }
  const file = aliasFileOf(memoryDir)
  const rows = readRawLines(file)
  const kept = []
  let found = null
  let rest = []
  for (const line of rows) {
    if (line.trim() === HEADER) continue
    const one = parseAliasLine(line)
    if (one && one.qq === who && one.aliases.includes(name)) {
      found = one
      rest = one.aliases.filter((a) => a !== name)
      if (!rest.length) continue // 删到最后一个就把这行整个去掉
      kept.push(formatLine(one.qq, rest, one.source, one.at))
      continue
    }
    kept.push(line)
  }
  if (!found) return { ok: false, message: `她没有记过这个叫法：「${name}」。` }
  writeLines(file, kept.length ? [HEADER, ...kept] : [])
  return {
    ok: true,
    remaining: rest,
    message: rest.length ? `删掉了「${name}」，还剩 ${rest.join('、')}。` : `删掉了「${name}」，这个人的叫法都清空了。`,
  }
}

// 严格匹配：只认「消息开头 / @ 后面 / 标点后面」的完整叫法。
// 不做子串匹配 —— 否则群里任何含「老」「张」的字都会把她叫醒（10 分钟活跃态能吵死人）。
// 后面跟这些字也算「叫法到此为止」：`老张你在吗`、`老张呢`、`老张啊`。
// 不能放宽到任意汉字 —— `老张飞起来了` 里的「张飞」是别人，放宽了群里天天误醒。
const AFTER_OK = ' \t@，,。.！!？?、；;：:」』）)】]~～的啊呀呢吧喂哦诶你我他她它们是不在么啥'

function boundaryBefore(text, index) {
  if (index === 0) return true
  const prev = text[index - 1]
  return /[@\s]/.test(prev) || AFTER_OK.includes(prev)
}

function boundaryAfter(text, end) {
  if (end >= text.length) return true
  return AFTER_OK.includes(text[end])
}

/**
 * 这句话在叫谁（给宿主的投递过滤用）。纯函数，不抛。
 *
 *   matchesAlias('@老张 张哥呢', ['老张', '张哥']) → ['老张', '张哥']
 *   matchesAlias('老张飞起来了', ['老张'])            → []
 *   matchesAlias('老张，张哥找你', ['老张', '张哥'])  → ['老张']   ← 只有「老张」过边界
 *
 * 返回**数组**而不是第一个命中：一句话里可能同时叫到两个人（`@老张 @张哥 出来一下`、
 * `张哥呢`），宿主拿它决定这条消息投不投、以及提醒她是谁在叫她。
 * 但「同时叫到两个」**不保证**每句都成立：`张哥找你` 的「找」、`张哥也在` 的「也」
 * 都不在 `AFTER_OK` 里，那两句只有真正落在边界上的那个算数。
 * 要举例就举 `张哥呢` / `张哥在吗` / `张哥，`，别举 `张哥也在`。
 *
 * 边界规则写在上面 `AFTER_OK` 那条注释里：只认开头 / `@` 后 / 标点后的完整叫法，
 * 不做子串匹配 —— 否则「老张飞起来了」里的「张飞」会把整个群叫醒。
 * 这条是**唯一**一份实现：宿主不许再写一遍正则（两份一定漂）。
 */
export function matchesAlias(text, aliases = []) {
  if (typeof text !== 'string' || !text) return []
  const list = Array.isArray(aliases) ? aliases : []
  const out = []
  for (const raw of list) {
    const alias = String(raw ?? '').trim()
    if (!alias || out.includes(alias)) continue
    let from = 0
    for (;;) {
      const at = text.indexOf(alias, from)
      if (at < 0) break
      if (boundaryBefore(text, at) && boundaryAfter(text, at + alias.length)) {
        out.push(alias)
        break
      }
      from = at + 1
    }
  }
  return out
}
