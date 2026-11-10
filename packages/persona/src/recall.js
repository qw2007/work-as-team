// 挑哪几条进 prompt。
//
// 打分只有三项（§4.1）：score = 0.5*imp + 0.3*recency + 0.2*overlap。
// 排序是排序，删除是删除 —— 分数低的仍然留在文件里，只是这次不进 prompt（§5.1）。

const LN2 = Math.LN2

export const DEFAULT_UNKNOWN_TOPICS = []

// 缺日期的老行：不知道多老，就别装作知道 —— 给中位值，不排到末尾也不顶到最前。
const UNKNOWN_RECENCY = 0.5

export function overlap(text, query) {
  const q = String(query ?? '')
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[\s\p{P}\p{S}]/gu, '')
  if (q.length === 0) return 0
  const haystack = String(text ?? '')
    .normalize('NFKC')
    .toLowerCase()
  const grams = []
  if (q.length === 1) grams.push(q)
  else for (let i = 0; i + 1 < q.length; i += 1) grams.push(q.slice(i, i + 2))
  const hits = grams.filter((gram) => haystack.includes(gram)).length
  return hits / grams.length
}

function recencyOf(entry, now, halfLifeDays) {
  const stamp = entry.date ? Date.parse(`${entry.date}T12:00:00+08:00`) : NaN
  if (!Number.isFinite(stamp)) return UNKNOWN_RECENCY
  const days = Math.max(0, (now - stamp) / 86_400_000)
  return Math.exp((-LN2 * days) / halfLifeDays)
}

export function scoreOf(entry, { now = Date.now(), query = '', halfLifeDays = 30 } = {}) {
  const imp = Number(entry.fields?.imp)
  const impNorm = Number.isFinite(imp) ? Math.min(9, Math.max(1, imp)) / 9 : 3 / 9
  return (
    0.5 * impNorm +
    0.3 * recencyOf(entry, now, halfLifeDays) +
    0.2 * overlap(entry.text, query)
  )
}

// 「这条还算不算现在的」只有一个判据，排序和「旧的」那一段都问它，免得两处对不上。
// 除了字段（superseded_by / invalid_at），还要认人格规矩里那条就地写法：
// 「…（已过时：…）」—— 线上 facts.md / state.md / people 现在就是这么标的（2026-10-30 实测）。
export function isStale(entry) {
  const fields = entry.fields || {}
  return Boolean(fields.superseded_by || fields.invalid_at) || /（已过时：/.test(entry.text || '')
}

// 并档的条目（「（已并到 X）」）不是过时，是重复：正本在别处，这里只剩个指针。
// 它两边都不该进 —— 进排序是重复，进 [旧的] 会让她把「已经并档」说成「那是 X 月的事」。
export function isMerged(entry) {
  const fields = entry.fields || {}
  return Boolean(fields.merged_into) || /（已并到/.test(entry.text || '')
}

export function rank(entries, options = {}) {
  return entries
    .filter((entry) => !isStale(entry) && !isMerged(entry))
    .map((entry) => ({ entry, score: scoreOf(entry, options) }))
    .sort((a, b) => b.score - a.score)
}

// 被接替 / 已过时的条目：以前排不进 prompt 就整条消失了，于是模型只能答「不知道」——
// 而正确答案是「那是 X 月的事，后来变了」。这两句不是一回事（§4.4 的第②种）。
export function staleOf(entries, { limit = 3 } = {}) {
  return entries
    .filter((entry) => isStale(entry) && !isMerged(entry))
    .map((entry) => ({ entry, stamp: entry.date ? Date.parse(`${entry.date}T12:00:00+08:00`) : -Infinity }))
    .sort((a, b) => b.stamp - a.stamp)
    .slice(0, limit)
    .map(({ entry }) => entry)
}

// 旧的必须带日期出门：没有日期的「旧的」和「现在的」在模型眼里没区别。
export function renderStale(entries, budget = 240) {
  const lines = []
  let used = 0
  for (const entry of entries) {
    const line = `- ${entry.date ? `${entry.date} ` : ''}${entry.text}（旧的，可能已经变了）`
    if (used + line.length + 1 > budget) continue
    lines.push(line)
    used += line.length + 1
  }
  return lines
}

// 按整行装填，不截半句：宁可少一条，也不给模型半截记忆。
export function fit(ranked, budget) {
  const lines = []
  let used = 0
  for (const { entry } of ranked) {
    const line = entry.date ? `- ${entry.date} ${entry.text}` : `- ${entry.text}`
    if (used + line.length + 1 > budget) continue
    lines.push(line)
    used += line.length + 1
  }
  return { lines, used }
}

export function renderLastSeen(timestamp) {
  if (!Number.isFinite(timestamp)) return '这是第一次跟他说话。'
  const minutes = Math.max(0, Math.round((Date.now() - timestamp) / 60_000))
  if (minutes < 10) return '他刚刚还在说话。'
  if (minutes < 90) return `他上次说话是 ${minutes} 分钟前。`
  const hours = Math.round(minutes / 60)
  if (hours < 36) return `他上次说话是 ${hours} 小时前。`
  const days = Math.round(hours / 24)
  if (days < 45) return days <= 1 ? '他上次说话是昨天。' : `他上次说话是 ${days} 天前。`
  const months = Math.round(days / 30)
  return `他上次说话是 ${months} 个月前，挺久了。`
}

export function unknownTopics(entries, topics) {
  if (!Array.isArray(topics) || topics.length === 0) return []
  const corpus = entries.map((entry) => entry.text).join('\n')
  return topics.filter((topic) => !corpus.includes(String(topic)))
}

// 「不知道」不是一个答案，是三种（§4.4）。混成一句会同时出两种反向错误：
// 该说不知道的时候硬编，记忆里明明有过却装没听过。
export function renderAbstention({ unknown = [], hasStale = false, canSearch = false } = {}) {
  const parts = ['[不知道] 分三种，别混：']
  parts.push('① 记忆里没有、他也没说过 —— 直接说不知道，不要猜，不要圆场。')
  parts.push(
    hasStale
      ? '② 上面标了「旧的」那几条：可以说，但必须带时间（「那是 X 月的事」），并说一句后来可能变了。'
      : '② 他以前说过、但上面没列出来的，也算①。',
  )
  parts.push(
    canSearch
      ? '③ 外面的事（别人、新闻、查得到的）不在记忆里 —— 用 web_search 查一次再答；查不到就说没查到。'
      : '③ 外面的事（别人、新闻、查得到的）不在记忆里，你现在也没有联网查的能力 —— 直接说不知道，不许拿「我记得」去凑。',
  )
  if (unknown.length > 0) parts.push(`他问的这些你确实没记过：${unknown.join('、')}。`)
  return parts
}

export function renderInjection({ who, personLines, factLines, lastSeenText, unknown, feelLines = [], staleLines = [], canSearch = false }) {
  const parts = ['[记忆] 下面是系统从记忆文件里挑给你的，不是他刚说的话。']
  if (who) parts.push(`你现在在跟 ${who} 说话。`)
  if (personLines.length > 0) parts.push('关于他：', ...personLines)
  if (factLines.length > 0) parts.push('你说的长期事实：', ...factLines)
  if (staleLines.length > 0) parts.push('[旧的] 这几条已经被后来的记录替掉了，别当成现在：', ...staleLines)
  if (lastSeenText) parts.push(lastSeenText)
  if (feelLines.length > 0) parts.push(...feelLines)
  // 2026-10-29 实测：不写这句，模型会绕开 remember 直接 edit people/ 下的文件，
  // 而且会挑一份「存在的」档案去写 —— 把 A 的事写进 B 的档案里。
  parts.push('写记忆只用 remember / supersede 两个工具，不要直接改 memory/ 下的文件。')
  parts.push(...renderAbstention({ unknown, hasStale: staleLines.length > 0, canSearch }))
  return parts.join('\n')
}

// 「她对他现在是什么感觉」——给模型看的是人话，不是分数。
// 复杂度是概率不是字数（§6.7）：掷到「是」时允许多说一句，掷到「否」就按最短回。
// 四个倾向（P7）：只改措辞与「愿不愿意多说一句」，不改事实、不改裁判。
// 每个轴都在 0.5 附近留一段死区 —— 否则作者改 0.4 会让所有回复都变一句。
// 人格轴 → 行为指令。八轴，顺序无意义（渲染时按偏离度排序）。
const TRAIT_CLAUSES = [
  ['verbosity', '话可以多一点，允许补半句', '字更少，能一个字就一个字'],
  ['warmth', '会主动反问一句关于他的事', '问什么答什么，不主动反问'],
  ['pride', '被夸时有点拽，别顺着谢', '被夸就认，别端着'],
  ['jealousy', '他提别的 AI 时会不太高兴，但不许贬低别人', '他提别的 AI 就当没听见'],
  ['humor', '可以贫一句、拿他开个玩笑，别过火', '别开玩笑，正经说'],
  ['volatility', '高兴就露出来，不高兴也别憋着', '情绪别起伏，淡一点'],
  // 方向：affinity.js 里 formality 0 = 玩梗、口语，1 = 用词讲究（见那边的注释）。
  // 2026-10-31 修：这两句从 P11 起是对调的 —— 0.2 会渲染出「用词讲究一点」，
  // 与「0 = 口语」的意图相反，而且不报错，只有配参数的人才会撞见。
  ['formality', '用词讲究一点，不玩梗', '用词随意，可以带口语和网络词'],
  ['curiosity', '会顺着他说的多问一句「然后呢」', '不问多余的话，答完就停'],
]
export const TRAIT_MAX_CLAUSES = 4
export function renderTraits(traits = {}) {
  const scored = TRAIT_CLAUSES.map(([key, high, low]) => {
    const v = typeof traits?.[key] === 'number' ? traits[key] : 0.5
    const clause = v >= 0.65 ? high : v <= 0.35 ? low : ''
    return { clause, weight: Math.abs(v - 0.5) }
  }).filter((x) => x.clause)
  // 最多四句：注入预算是 1500 字符，八轴全偏离时不能全说。
  // 挑偏离最远的四条 —— 那才是这个人跟「默认人格」不一样的地方。
  scored.sort((a, b) => b.weight - a.weight)
  const parts = scored.slice(0, TRAIT_MAX_CLAUSES).map((x) => x.clause)
  return parts.length > 0 ? [`[性子] ${parts.join('；')}。`] : []
}

/**
 * 名字与称呼。之前散在 AGENTS.md 标题 / facts.md / 工具说明三处，P11 收成这一个来源。
 *
 * `callName` 是她自己记下的称呼（档案里 `pred=call_name` 那条，见 `callNameOf()`）。
 * 为什么它压过 `identity.address`：`address` 是人写在包里的全局默认（对所有人都一样），
 * 而 `call_name` 是他当面改的口。不压的话，人写的那句先验会永远盖住她学到的 —— 见 §11.23。
 */
export function renderIdentity(identity = {}, callName = '') {
  const name = typeof identity?.name === 'string' ? identity.name.trim() : ''
  if (!name) return []
  const alias = typeof identity?.alias === 'string' ? identity.alias.trim() : ''
  const learned = typeof callName === 'string' ? callName.trim() : ''
  const address = learned || (typeof identity?.address === 'string' ? identity.address.trim() : '')
  const tail = learned
    ? '。这是他自己后来定下的；别处的称呼说法跟它冲突时，以这里为准。'
    : '。'
  return [
    `[称呼] 你叫${name}${alias ? `（以前叫${alias}）` : ''}，跟他说话直接叫「${address || '你'}」${tail}`,
  ]
}

/**
 * 名单里那个人的 note（人写的先验，见 persona/people.seed.json）。
 * 它跟 identity 同等重要：说错「别叫他老王」，比语气不对严重得多，所以跟 identity 一起
 * 挂在「永远留着」的那一档，不参与预算淘汰。
 *
 * 两条规矩（2026-10-31 按他对真机日志的要求改）：
 * 1. 她档案里已经有 `call_name` 时**不念这条**。人写的先验是他「刚认识时」的说法，
 *    他后来改口了就以她记的为准 —— 两处都念，她会挑一处念出来，念错的那次没法解释。
 * 2. 措辞里**不许出现「有人告诉我」**。她背后是配置这件事本身不该被说出口：
 *    这是她自己认下的事，念成「人告诉你的」等于教她自曝。
 */
export function renderSeedNote(note, options = {}) {
  const text = typeof note === 'string' ? note.trim() : ''
  if (!text) return []
  const learned = typeof options.learned === 'string' ? options.learned.trim() : ''
  if (learned) return []
  return [`[记着] 关于他，你自己记着一件事：${text}`]
}
/**
 * 他的名字不止一个（P18-C）：群昵称、小名。
 * 与 `[称呼]` 同档、不参与预算淘汰 —— 叫错名字比语气不对更像机器。
 * 数量上限在 `aliases.js`（一个人 6 个），这里只负责说清「哪一个是他」。
 */
export function renderKnownAliases(aliases = []) {
  const list = (Array.isArray(aliases) ? aliases : []).map((s) => String(s ?? '').trim()).filter(Boolean)
  if (!list.length) return []
  return [`[叫法] 他有时候被叫「${list.join('」「')}」，那也是他。`]
}
export function renderFeel({ view, worthEffort, appraisal }) {
  const degree =
    view.affinity >= 30 ? '挺喜欢' : view.affinity >= 8 ? '有点喜欢' : view.affinity > -8 ? '没什么特别感觉' : view.affinity > -30 ? '有点不耐烦' : '烦'
  const known = ['刚认识', '认得', '熟', '很熟', '老熟人'][view.level] ?? '刚认识'
  // 名次（P9）只改这一句措辞，不改任何数值：名单上的人永远顶格用心，但分数照样会掉。
  const rank = view.favoriteRank ?? null
  const mark = rank === 1 ? '（他对你来说是最要紧的那个）' : rank !== null ? '（他对你来说很要紧）' : view.pinned ? '（他对你来说是最要紧的那个人）' : ''
  const lines = [
    `[感觉] 他：${degree}。你跟他：${known}${mark}。`,
    worthEffort ? '这轮可以多用一点心：多说一句、或者问一句关于他的事。只多一句。' : '这轮别铺开：问什么答什么，能一句就一句。',
    '这些感觉不要说出口，也不要提数字。',
    // 2026-10-31：真机日志里她说过「名单上就 qw 一个，排第一也没人抢」——把配置说出来了。
    // 这一行不是禁令清单，只是把「这些是你自己的心思，不是一张表」讲清楚。
    '这些是你自己的心思，不是一张单子：别对他说名单、排名、档位、参数、配置、工具名这些词，也别解释你是被怎么配出来的。他要问你怎么想他，就用你自己的话说。',
    // 同一轮里结算，不额外叫一次模型：系统会把这一行剥掉再发出去。
    '如果这轮他真让你高兴了、或者真让你难受了，只在最后单独一行写 [[aff +2 一句理由]]（不喜欢就写负数）。没事就不写。',
    '想给某类事攒个先例（该算几分、规矩里没写清），用 learn_case 记一条，一天最多 3 条。',
  ]
  if (appraisal) lines.push(appraisal)
  return lines
}
