// 名单（P9）：谁在她的「最喜欢的人」名单里，以及哪些 QQ 能跟她说话。
//
// 归属：这是**人定的**，跟 appraisal.md 同一类，所以放 persona/。
// 容器里 persona/ 是 ro 挂载（P8 实测 EROFS），但那不影响读 —— 只有运行时写回才会撞墙。
// 运行时学的东西（好感分数）在 memory/people/<qq>.md 首行，不在这里。
//
// 为什么名单在这里、分数在那里：名单是「她认谁」，人说了算；分数是「她怎么觉得」，
// 时间说了算。混在一起就会出现「人把某人删出名单，顺手把他的分数也清了」这种事故。
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

export const SEED_FILE = 'people.seed.json'

const TOP_KEYS = new Set(['allowed', 'favorites'])

function upperBound(favorites) {
  // rank 只用来排先后（1 = 最要紧），所以允许 1..N 连续但不强制连续。
  const ranks = favorites.map((f) => f.rank)
  const dup = ranks.find((r, i) => ranks.indexOf(r) !== i)
  if (dup !== undefined) throw new Error(`名单里 rank ${dup} 写了两次：同一个名次只能有一个人`)
  const qqs = favorites.map((f) => f.qq)
  const dupQq = qqs.find((q, i) => qqs.indexOf(q) !== i)
  if (dupQq !== undefined) throw new Error(`名单里 ${dupQq} 出现了两次`)
}

// 坏配置必须看得见（跟 pack.json 一样）：未知键报错，不静默忽略。
export function validateSeed(raw) {
  if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('people.seed.json 顶层必须是一个对象')
  }
  for (const key of Object.keys(raw)) {
    if (!TOP_KEYS.has(key)) throw new Error(`people.seed.json 里有不认识的键 ${JSON.stringify(key)}（只认 ${[...TOP_KEYS].join(' / ')}）`)
  }
  const allowed = raw.allowed ?? []
  if (!Array.isArray(allowed) || allowed.some((q) => typeof q !== 'string' || !q.trim())) {
    throw new Error('people.seed.json 的 allowed 必须是 QQ 号字符串数组')
  }
  const favorites = raw.favorites ?? []
  if (!Array.isArray(favorites)) throw new Error('people.seed.json 的 favorites 必须是数组')
  for (const item of favorites) {
    if (item === null || typeof item !== 'object' || Array.isArray(item)) {
      throw new Error('people.seed.json 的 favorites 每一项都得是 { qq, rank } 对象')
    }
    for (const key of Object.keys(item)) {
      if (key !== 'qq' && key !== 'rank' && key !== 'note') {
        throw new Error(`favorites 里有不认识的键 ${JSON.stringify(key)}（只认 qq / rank / note）`)
      }
    }
    if (typeof item.qq !== 'string' || !item.qq.trim()) throw new Error('favorites 每一项都要有 qq（字符串）')
    if (!Number.isInteger(item.rank) || item.rank < 1) throw new Error(`favorites 里 ${item.qq} 的 rank 必须是 ≥1 的整数`)
    // note 是人写的先验（「大学同学，别叫他老王」）：随名单进注入，她不许覆盖。
    if (item.note !== undefined && (typeof item.note !== 'string' || !item.note.trim())) {
      throw new Error(`favorites 里 ${item.qq} 的 note 得是一句非空的话（不写就别写这个键）`)
    }
  }
  upperBound(favorites)
  return {
    allowed: allowed.map((q) => q.trim()),
    favorites: favorites.map((f) => {
      const item = { qq: f.qq.trim(), rank: f.rank }
      if (f.note !== undefined) item.note = f.note.trim()
      return item
    }),
  }
}

// 读不到 = 空名单（不是错误）：没有名单照样能聊天，只是没有「最要紧的那个」。
export function readSeed(personaDir) {
  const file = join(personaDir, SEED_FILE)
  if (!existsSync(file)) return { seed: { allowed: [], favorites: [] }, file, present: false, error: null }
  try {
    return { seed: validateSeed(JSON.parse(readFileSync(file, 'utf8'))), file, present: true, error: null }
  } catch (error) {
    // 名单写坏了不许连带她不能说话：退回空名单，把原因带出去让人看得见。
    return { seed: { allowed: [], favorites: [] }, file, present: true, error: `读不了 ${SEED_FILE}：${error.message}` }
  }
}

// null = 不在名单上。1 = 最要紧。
export function favoriteOf(seed, qq) {
  const hit = favoriteEntryOf(seed, qq)
  return hit ? hit.rank : null
}

// 整条名单项（含人写的 note）。null = 不在名单上。
export function favoriteEntryOf(seed, qq) {
  if (!seed || !qq) return null
  return (seed.favorites ?? []).find((f) => f.qq === String(qq)) ?? null
}
