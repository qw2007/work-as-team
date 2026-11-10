// 账本状态住在 people 文件的第一行：一行 `<!-- persona: ... -->`。
// 只读写这一行，正文一个字都不碰 —— 记忆正文仍然是人能读、git 能 diff 的东西。
//
// 为什么不落一个 .json：派生物和真相放两个文件，早晚会漂。这一行丢了也只是「不知道」，
// 不会让记忆本身读不出来。

import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import {
  DAY,
  applyEvent,
  decayAffinity,
  effortLevelOf,
  familiarityOf,
  levelOf,
  complexityProbability,
} from './affinity.js'

const MARK = /<!--\s*persona:\s*([\s\S]*?)-->/

// 字段真名 ↔ 文件里写的名字 ↔ 类型。写成一张表，是因为 2026-10-30 踩过一次：
// ORDER 里写的是 snake_case、对象里存的是 camelCase，于是 last_seen / day 这些字段
// 每次写都被静默跳过，账本永远停在初始值（日累计上限就从来没生效过）。
const FIELDS = [
  ['affinity', 'affinity', 'number'],
  ['mood', 'mood', 'number'],
  ['moodTs', 'mood_ts', 'stamp'],
  ['lastSeen', 'last_seen', 'stamp'],
  ['firstMet', 'first_met', 'stamp'],
  ['positiveWeight', 'positive_weight', 'number'],
  ['turns', 'turns', 'number'],
  ['day', 'day', 'string'],
  ['daySum', 'day_sum', 'number'],
  ['pinned', 'pinned', 'bool'],
]

const WIRE = new Map(FIELDS.map(([key, wire, type]) => [wire, [key, type]]))

export function fmtStamp(ms) {
  return new Date(ms).toISOString()
}

export function fmtDay(ms) {
  return new Date(ms).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
}

export function parseStamp(text) {
  const ms = Date.parse(text)
  return Number.isFinite(ms) ? ms : null
}

export function defaults(now = Date.now()) {
  return {
    affinity: 0,
    mood: 0,
    moodTs: now,
    lastSeen: now,
    firstMet: now,
    positiveWeight: 0,
    turns: 0,
    day: fmtDay(now),
    daySum: 0,
    pinned: false,
  }
}

const round = (n) => Math.round(n * 100) / 100

export function formatPersona(fields) {
  const pairs = []
  for (const [key, wire, type] of FIELDS) {
    const value = fields[key]
    if (value === undefined || value === null) continue
    if (type === 'stamp') pairs.push(`${wire}=${fmtStamp(value)}`)
    else if (type === 'bool') pairs.push(`${wire}=${value ? 'true' : 'false'}`)
    else if (type === 'string') pairs.push(`${wire}=${String(value)}`)
    else pairs.push(`${wire}=${round(Number(value))}`)
  }
  return `<!-- persona: ${pairs.join(' ')} -->`
}

function parsePersona(line) {
  const fields = {}
  for (const token of line.trim().split(/\s+/)) {
    const eq = token.indexOf('=')
    if (eq < 0) continue
    const entry = WIRE.get(token.slice(0, eq))
    if (!entry) continue
    const [key, type] = entry
    const raw = token.slice(eq + 1)
    if (type === 'stamp') {
      const ms = parseStamp(raw)
      if (ms !== null) fields[key] = ms
    } else if (type === 'bool') {
      fields[key] = raw === 'true'
    } else if (type === 'string') {
      fields[key] = raw
    } else {
      const n = Number(raw)
      if (Number.isFinite(n)) fields[key] = n
    }
  }
  return fields
}

// 读不到文件 / 没有那一行 → 全部走默认值。缺 = 未知，不当成 0 分去排序。
export function readPersona(file, now = Date.now()) {
  let raw = ''
  try {
    raw = readFileSync(file, 'utf8')
  } catch {
    return { fields: defaults(now), present: false }
  }
  const match = raw.match(MARK)
  if (!match) return { fields: defaults(now), present: false }
  return { fields: { ...defaults(now), ...parsePersona(match[1]) }, present: true }
}

export function writePersona(file, fields) {
  let raw = ''
  try {
    raw = readFileSync(file, 'utf8')
  } catch {
    raw = ''
  }
  const body = raw.replace(MARK, '').replace(/^\n+/, '')
  const next = `${formatPersona(fields)}${body ? `\n${body}` : '\n'}`
  const tmp = `${file}.tmp`
  writeFileSync(tmp, next, 'utf8')
  renameSync(tmp, file)
}

// A 方案（2026-10-31 拍板）：名单（persona/people.seed.json）是权威。
// 名单上的人如果连档案文件都没有，补一份只有首行的空档案 —— 否则
//   · ledger 的「文件不存在就不结算」会让好感永远是 0，顶格用心也落不了地；
//   · first_met 永远算不出来，时间感是空的。
// 只有**名单上的人**才补；陌生人照旧不建档案（探针号不许造垃圾文件）。
// 失败只返回 created:false —— 注入这条路不许因为一个 mkdir 失败而断。
export function ensurePersonFile(file, now = Date.now(), enabled = false) {
  if (!enabled) return { created: false, fields: readPersona(file, now).fields }
  const current = readPersona(file, now)
  if (current.present) return { created: false, fields: current.fields }
  try {
    mkdirSync(dirname(file), { recursive: true })
    writePersona(file, defaults(now))
    return { created: true, fields: defaults(now) }
  } catch {
    return { created: false, fields: current.fields }
  }
}
// 注入用的一眼看法。数值是给代码看的，注入里只说人话（数字不外泄）。
// favoriteRank（P9）：她在「最喜欢的人」名单上的名次，1 = 最要紧，null = 不在名单上。
// 名单是人定的（persona/people.seed.json），分数是时间定的（people/<qq>.md 首行），
// 这里只把两者合到一起看：名单上的人永远顶格用心，但**不豁免衰减**。
export function viewOf(fields, now = Date.now(), favoriteRank = null) {
  const affinity = round(decayAffinity(fields.affinity ?? 0, fields.lastSeen ?? now, now))
  const familiarity = familiarityOf(fields.positiveWeight ?? 0, fields.firstMet ?? now, now)
  const recent = now - (fields.lastSeen ?? now) <= 7 * DAY ? 2 : 0
  const level = levelOf(familiarity, recent)
  const pinned = Boolean(fields.pinned) || favoriteRank !== null
  // 说出口的「熟不熟」只看熟悉度；决定这轮掷不掷得中的，是再叠了喜恶修正的档位。
  const effortLevel = effortLevelOf({ level, affinity, pinned })
  return {
    affinity,
    familiarity: round(familiarity),
    level,
    effortLevel,
    complexity: complexityProbability(effortLevel),
    pinned,
    favoriteRank: favoriteRank ?? null,
    lastSeen: fields.lastSeen ?? null,
    turns: fields.turns ?? 0,
  }
}

// 每轮都调：只更新「上次说话」和互动次数，不动分数。
export function touch(file, now = Date.now()) {
  const { fields } = readPersona(file, now)
  writePersona(file, { ...fields, lastSeen: now, turns: (fields.turns ?? 0) + 1 })
  return fields
}

// 一次好感事件：衰减 → 阻尼 → 单次顶 → 日累计顶 → 写回。
// 正事件同时累加熟悉度权重（熟悉度只升不降）。算式全部在 affinity.js 里，这里不复制常量。
// maxDelta（D 批）：群聊的单次增量另有更紧的上限，由调用方按场景传进来（null = 不分场景）。
export function applyNote({ file, delta, reason = '', at = Date.now(), maxDelta = null }) {
  const { fields } = readPersona(file, at)
  const day = fmtDay(at)
  const todaySum = fields.day === day ? (fields.daySum ?? 0) : 0
  const ceiling = Number.isFinite(maxDelta) && maxDelta > 0 ? maxDelta : null
  const base = ceiling ? Math.max(-ceiling, Math.min(ceiling, delta)) : delta

  const next = applyEvent(
    {
      affinity: fields.affinity ?? 0,
      mood: fields.mood ?? fields.affinity ?? 0,
      moodTs: fields.moodTs ?? fields.lastSeen ?? at,
      lastSeen: fields.lastSeen ?? at,
    },
    { at, base, todaySum },
  )

  const applied = next.delta
  const out = {
    ...fields,
    affinity: next.affinity,
    mood: next.mood,
    moodTs: next.moodTs,
    lastSeen: next.lastSeen,
    positiveWeight: round((fields.positiveWeight ?? 0) + Math.max(0, applied)),
    turns: (fields.turns ?? 0) + 1,
    day,
    daySum: round(todaySum + applied),
  }
  writePersona(file, out)
  return { fields: out, applied, mood: round(next.mood), reason }
}

export { MARK, FIELDS }
