// dsh-memory-persona —— 人格 / 记忆 / 记忆连续的插件入口。
// 规格：docs/bot-persona-memory-design.md §8。
//
// 刻意零 @deepseek-ai/* 依赖：第三方插件越出自身包去解析 dsh 内部包并不可靠，
// registry 接受裸 JSON Schema（同一个理由写在 dsh-crop-zoom 里，它在本容器里跑着）。
//
// 这个插件替代的是「让模型每轮自己 read 三个文件」：注入由服务端拼，模型只需要说话。
// 写入仍然只有一条路：本插件提供的受约束工具（没有第二个参数能指到 /brain 的别处）。

import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'

import { readEntries, decide, appendEntry, setField, normVal, removeLine, appendAudit, isActive } from './store.js'
import { ensurePersonFile, readPersona, viewOf } from './state.js'
import { resolvePack, personaDirOf } from './pack.js'
import { readSeed, favoriteEntryOf } from './seed.js'
import { appendCase, readCases, renderCases, CASE_LIMIT_PER_DAY } from './cases.js'
import { makeRotateTool } from './rotate.js'
import {
  rank,
  fit,
  overlap,
  staleOf,
  renderStale,
  renderLastSeen,
  renderInjection,
  renderFeel,
  renderTraits,
  renderIdentity,
  renderSeedNote,
  renderKnownAliases,
  unknownTopics,
  DEFAULT_UNKNOWN_TOPICS,
} from './recall.js'
import { makePromiseTool } from './promise.js'
import { aliasesFor, matchesAlias, readAliases, removeAlias, saveAlias } from './aliases.js'
import { isGroupChat, personOf, speakerOf, spokeHere } from './chat.js'

export const name = 'memory-persona'
export const inject = ['tools', 'systemPrompt']

const today = () => new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })

// `private:100000000` / `proactive:100000000` / `group:123` 都要落到同一个人身上。
// people 下的文件名是裸 QQ 号 —— 带前缀的路径以前从来没命中过（§1.3）。
// 判据本身搬到 `chat.js`：宿主（`ledger.js`）也要用同一份，两份一定漂。见 §11.18。
export { isGroupChat, personOf, speakerOf, spokeHere } from './chat.js'

function resolvePaths(config) {
  const root = config.root || join(process.env.BRAIN_DIR || process.cwd(), 'memory')
  return {
    root,
    facts: join(root, 'facts.md'),
    factsPublic: join(root, 'facts.public.md'),
    peopleDir: join(root, 'people'),
  }
}

// 群聊只认 `facts.public.md`，私聊才认 `facts.md`（2026-10-31，D-2 批）。
// **群聊里没有 public 版就是没有 facts**：绝不回落到私聊那份 ——
// `facts.md` 里有 `root@…`、机器参数、项目状态，群友 @ 一次就全进上下文。
export function factsFileOf(chat, paths) {
  return isGroupChat(chat) ? paths.factsPublic : paths.facts
}

// 没有 persona 行时，退回「最新一条带日期的记忆」当作上次说话时间。
function newestEntryStamp(entries) {
  return (
    entries
      .map((e) => (e.date ? Date.parse(`${e.date}T23:59:59+08:00`) : NaN))
      .filter(Number.isFinite)
      .sort((a, b) => b - a)[0] ?? null
  )
}

// 她记下的称呼（档案里 `pred=call_name` 那条，取最新的有效条目）。
// 只认 call_name：`王谦.address` 里的 address 是老写法，别让「pred 长得像」就混进来。
function callNameOf(entries) {
  const found = entries
    .filter((e) => e.fields && e.fields.pred === 'call_name' && !e.fields.superseded_by)
    .map((e) => ({ val: String(e.fields.val ?? '').trim(), at: e.date || '' }))
    .filter((x) => x.val.length > 0)
    .sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0))
  return found[0]?.val ?? ''
}

// 裁判规则：决定「这算好事还是坏事、该加多少」。人可以改这个文件，不用改代码。
function readAppraisal(config, root, budget = 400) {
  const file = config.appraisalPath || join(dirname(root), 'persona', 'appraisal.md')
  try {
    return readFileSync(file, 'utf8').trim().slice(0, budget)
  } catch {
    return ''
  }
}

// pack.json 坏了只记一次，别每轮刷屏。
let packErrorLogged = false
let seedErrorLogged = false

function buildInjection(config, opts = {}) {
  const chatKey = config.envChatKey || 'BOT_CHAT'
  const chat = process.env[chatKey]
  if (!chat) return ''
  // 群里有人 @ 她时，`BOT_FROM` 是发言人 qq；私聊没有也照样回落。
  const spoken = spokeHere(chat)
  const person = speakerOf(chat)
  if (!person) return ''

  const paths = resolvePaths(config)
  // 数值全部来自 pack.json（P7）：缺键即出厂值，写错键名会在这里抛、由下面的 try 兜住。
  const resolved = resolvePack({ root: paths.root, config })
  const nums = resolved.numbers
  if (resolved.error && !packErrorLogged) {
    packErrorLogged = true
    console.error(`[memory-persona] ${resolved.error}`)
  }
  const budget = nums.budgets.inject
  const halfLifeDays = nums.affinity.likeHalfLifeDays
  const query = process.env[config.envTextKey || 'BOT_TEXT'] || ''
  const canSearch = Boolean(opts.canSearch ?? config.canSearch)

  const personFile = join(paths.peopleDir, `${person}.md`)
  // 群聊只注入 `facts.public.md`；没有就是没有（不回落私聊那份，见 factsFileOf 的注释）。
  const factsFile = factsFileOf(chat, paths)
  let personEntries = []
  let factEntries = []
  try {
    personEntries = readEntries(personFile)
    factEntries = readEntries(factsFile)
  } catch {
    // 读不到就当没有记忆：空 section 不贡献任何东西，比报错好
    return ''
  }

  const now = Date.now()
  const personFit = fit(rank(personEntries, { now, query, halfLifeDays }), nums.budgets.person)
  const factFit = fit(rank(factEntries, { now, query, halfLifeDays }), nums.budgets.facts)
  const staleLines = renderStale(staleOf(personEntries), nums.budgets.stale)

  // 账本：好感 / 熟悉度在 people 文件首行，缺了就是默认值（刚认识、无感）。
  // 名单先读，因为「名单是权威」（2026-10-31 拍板的 A 方案）：
  // 名单上的人若连档案都没有，补一份空档案，否则好感永远落不了盘、first_met 也算不出来。
  // 群里的人不在名单上，但他确实说过话 —— 也补一份空档案（2026-10-31 拍板）：
  // 「认识的人」不等于「要紧的人」，`spoken` 只决定建不建档案，不决定名次。
  const named = readSeed(personaDirOf(paths.root))
  const favorite = favoriteEntryOf(named.seed, person)
  const { fields } = ensurePersonFile(personFile, now, Boolean(favorite) || spoken)
  // 读坏了退回空名单，只在 stderr 喊一次。
  if (named.error && !seedErrorLogged) {
    seedErrorLogged = true
    console.error(`[memory-persona] ${named.error}`)
  }
  const view = viewOf(fields, now, favorite ? favorite.rank : null)
  const lastSeenText = renderLastSeen(fields.lastSeen ?? newestEntryStamp(personEntries))
  // 复杂度 = 概率提升，不是字数（§6.7）。掷骰在这里，模型只看到「是/否」。
  const worthEffort = Math.random() < view.complexity
  const appraisal = readAppraisal(config, paths.root, nums.budgets.appraisal)
  // 她学到的案例（P8）：与规则同源、分文件、可整文件删掉回滚。
  // 落在 memory/ 而不是 persona/：persona/ 在容器里是 ro 挂载（2026-10-30 实测 EROFS），
  // 而且「她学到的」本来就不该跟「包里的东西」混在一个目录。
  const caseLines = renderCases(readCases(paths.root), nums.budgets.learned)
  // 名字与称呼（P11）：唯一来源是 pack.json 的 identity，缺了就退回出厂。
  // 名单里人写的 note 跟它一档：说错称呼比语气不对严重，都不许被预算挤掉。
  // 他自己的叫法（P18-C）也放这一档：她叫错名字比多说一句更像机器。
  const knownAliases = aliasesFor(paths.root, person)
  // 她面记下的称呼（若有）压过一切：包里的 address、以及人写在名单里的 note。
  const learnedCallName = callNameOf(personEntries)
  const identityLines = [
    ...renderIdentity(nums.identity, learnedCallName),
    ...renderSeedNote(favorite?.note, { learned: learnedCallName }),
    ...renderKnownAliases(knownAliases),
  ]
  // 人格轴（P7 四个 → P11 八个）：同样是人格，装不下时跟 feel 一起留。
  const traitLines = renderTraits(nums.traits)
  // 账本是可选的。装不下时的顺序：案例 → 裁判规则 → 通用事实 → 关于他的条目。
  // 感觉那几行、以及「怎么算不知道」那一段永远留着 —— 那是人格本身，不是装饰。
  const feelVariants = []
  if (appraisal) feelVariants.push(renderFeel({ view, worthEffort, appraisal }))
  feelVariants.push(renderFeel({ view, worthEffort, appraisal: '' }))
  const feelLineVariants = [
    ...(caseLines.length
      ? feelVariants.map((lines) => [...identityLines, ...lines, ...caseLines, ...traitLines])
      : []),
    ...feelVariants.map((lines) => [...identityLines, ...lines, ...traitLines]),
  ]

  const unknown = unknownTopics(
    [...personEntries, ...factEntries],
    config.unknownTopics || DEFAULT_UNKNOWN_TOPICS,
  )

  // 装不下的优先级：先丢通用事实，再丢关于他的条目，最后才丢裁判规则。
  // 反过来的顺序（先丢人物）会让「关于他」被 400 字的通用规则挤掉 —— 2026-10-30 实测踩到：
  // 预算 1200 时人物段整个消失，她连「他喝咖啡不加糖」都拿不到。
  for (const feelLines of feelLineVariants) {
    for (let people = personFit.lines.length; people >= 0; people -= 1) {
      for (let facts = factFit.lines.length; facts >= 0; facts -= 1) {
        const text = renderInjection({
          who: person,
          personLines: personFit.lines.slice(0, people),
          factLines: factFit.lines.slice(0, facts),
          lastSeenText,
          unknown,
          feelLines,
          staleLines,
          canSearch,
        })
        if (text.length <= budget) return text
      }
    }
  }
  return ''
}

// 2026-10-29 实测：没有这行日志，分不清「模型根本没调工具」和「调了但没写进去」。
// 注意 server.mjs 会把子进程 stderr 收进变量、只在失败时打出来，所以线上的这些行
// 进不了 docker logs；直接跑 `dsh --profile headless` 时才看得到。
function note(tool, detail) {
  console.error(`[memory-persona] ${tool} ${detail}`)
}

function readAll(config, chat) {
  const paths = resolvePaths(config)
  // 工具写入也认发言人：群里 @ 她时 `remember` 该记在那个人身上，不是群号上。
  const person = speakerOf(chat)
  const personFile = person ? join(paths.peopleDir, `${person}.md`) : null
  const about = personFile ? readEntries(personFile) : []
  // 群聊只读 public 版；没有就是空，不回落私聊那份。
  const factsFile = factsFileOf(chat, paths)
  let facts = []
  try {
    facts = readEntries(factsFile)
  } catch {
    facts = []
  }
  return { paths, personFile, person: about, facts, factsFile }
}

function makeRememberTool(config) {
  return {
    name: 'remember',
    description: [
      '把一条「以后还用得上」的事实写进长期记忆。人在读这些文件，所以要写成人能读的一句中文。',
      '',
      '只记稳定的东西：他的习惯、偏好、边界、身份、纠正过你的地方。',
      '不要记一次性闲聊（「今天聊了图片」这种），不要记口令、token、手机号等凭据。',
      '',
      '写入前会先比对已有记忆：同一个 subj+pred 已经有一个不同的 val，会拒绝并让你决定，',
      '那说明新旧两个值可能都曾为真 —— 用 supersede 接替，不要硬写第二次。',
    ].join('\n'),
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        text: { type: 'string', description: '人读的那一句，例如「他喝咖啡只喝冰美式不加糖」。' },
        subj: { type: 'string', description: '主语，小写点号路径，形如 <对方>.<维度>，例如 drink、vision。' },
        pred: { type: 'string', description: '谓词，一个小写英文词，例如 coffee、vision。' },
        val: { type: 'string', description: '值，例如 冰美式。同一 subj+pred 只能有一个有效值。' },
        imp: { type: 'integer', minimum: 1, maximum: 9, description: '重要度 1–9，缺省 3。' },
        where: {
          type: 'string',
          enum: ['person', 'facts'],
          description: 'person（默认）= 关于当前聊天对象的档案；facts = 与谁无关的稳定事实。',
        },
        until: {
          type: 'string',
          description: '这条事实从哪天起不再成立（YYYY-MM-DD）。只写有明确期限的：「明天拉进群测试」这类。没期限就别填。',
        },
      },
      required: ['text', 'subj', 'pred', 'val'],
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          action: { type: 'string' },
          file: { type: 'string' },
          message: { type: 'string' },
        },
        required: ['action', 'file', 'message'],
      },
      render: (_args, value) => [{ type: 'text', text: value.message }],
    },
    async execute(args) {
      note('remember', `${args.subj}.${args.pred}=${args.val}`)
      const { personFile, person, facts, factsFile } = readAll(config, process.env[config.envChatKey || 'BOT_CHAT'])
      const file = args.where === 'facts' ? factsFile : personFile
      const entries = args.where === 'facts' ? facts : person
      if (!file) {
        return { action: 'ERROR', file: '', message: '不知道这是写给谁的：BOT_CHAT 没设置，这次没写。' }
      }
      const candidate = {
        date: today(),
        text: String(args.text).trim(),
        subj: String(args.subj).trim(),
        pred: String(args.pred).trim(),
        val: String(args.val).trim(),
        imp: args.imp,
        src: 'user',
      }
      // 机械过期（待办 8）：只有带明确期限的才写 invalid_at，到了那天自动降级成 [旧的]，标不删。
      const until = typeof args.until === 'string' ? args.until.trim() : ''
      if (until) {
        if (!/^\d{4}-\d{2}-\d{2}$/.test(until)) {
          return { action: 'ERROR', file, message: `until 要写成 2026-11-01 这样（YYYY-MM-DD），收到「${until}」，这次没写。` }
        }
        candidate.invalid_at = until
      }
      const verdict = decide(entries, candidate)
      if (verdict.action === 'NOOP') {
        return {
          action: 'NOOP',
          file,
          message: `已经知道了，没有重复写：${verdict.existing.text}`,
        }
      }
      if (verdict.action === 'CONFLICT') {
        return {
          action: 'CONFLICT',
          file,
          message:
            `${candidate.subj}.${candidate.pred} 已有值「${verdict.existing.fields.val}」（${verdict.existing.date || '日期未知'}），` +
            `你这次写的是「${candidate.val}」，两者可能都曾为真。要用 supersede 接替旧值，还是这次算了？`,
        }
      }
      appendEntry(file, candidate)
      return { action: 'ADD', file, message: `记住了：${candidate.text}` }
    },
  }
}

function makeSupersedeTool(config) {
  return {
    name: 'supersede',
    description: [
      '用新值接替旧值。旧行不删，只在行尾标 superseded_by —— 她以后还能说出「以前是那样，后来变了」。',
      '只在 remember 报 CONFLICT 之后用；两者都曾为真就必须接替，不能就地改掉旧值。',
    ].join('\n'),
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        text: { type: 'string', description: '新的那一句，人能读。' },
        subj: { type: 'string', description: '同 remember。' },
        pred: { type: 'string', description: '同 remember。' },
        val: { type: 'string', description: '新的值。' },
        imp: { type: 'integer', minimum: 1, maximum: 9 },
        where: { type: 'string', enum: ['person', 'facts'] },
        reason: { type: 'string', description: '为什么它过时了，例如「他现在能看图了」。' },
      },
      required: ['text', 'subj', 'pred', 'val'],
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          action: { type: 'string' },
          file: { type: 'string' },
          old: { type: 'string' },
          message: { type: 'string' },
        },
        required: ['action', 'file', 'old', 'message'],
      },
      render: (_args, value) => [{ type: 'text', text: value.message }],
    },
    async execute(args) {
      note('supersede', `${args.subj}.${args.pred}=${args.val}`)
      const { personFile, person, facts, factsFile } = readAll(config, process.env[config.envChatKey || 'BOT_CHAT'])
      const file = args.where === 'facts' ? factsFile : personFile
      const entries = args.where === 'facts' ? facts : person
      if (!file) {
        return { action: 'ERROR', file: '', old: '', message: '不知道这是写给谁的：BOT_CHAT 没设置，这次没改。' }
      }
      const candidate = {
        date: today(),
        text: String(args.text).trim(),
        subj: String(args.subj).trim(),
        pred: String(args.pred).trim(),
        val: String(args.val).trim(),
        imp: args.imp,
        src: 'user',
      }
      const verdict = decide(entries, candidate)
      if (verdict.action === 'NOOP') {
        return { action: 'NOOP', file, old: verdict.existing.text, message: `已经是这个值了，没有改：${verdict.existing.text}` }
      }
      if (verdict.action === 'ADD') {
        appendEntry(file, candidate)
        return { action: 'ADD', file, old: '', message: `没有旧值可接替，直接记下了：${candidate.text}` }
      }
      appendEntry(file, candidate)
      const reason = args.reason ? ` ${String(args.reason).trim()}` : ''
      setField(file, verdict.existing, 'superseded_by', `${candidate.date}${reason}`)
      return {
        action: 'SUPERSEDE',
        file,
        old: verdict.existing.text,
        message: `接替完成：原来「${verdict.existing.fields.val}」→ 现在「${candidate.val}」。旧那条还留着，标了 superseded_by。`,
      }
    },
  }
}

// 真删（待办 7，2026-10-30 用户拍板：forget 要能真删，不是标个 forgotten_at）。
// 真删的代价是切断接替链，所以配套两条：命中必须唯一（模糊命中就拒绝并列出候选），
// 以及删前把原话写进 memory/forgotten.md —— 人能看到「哪天删了哪句、为什么」。
function makeForgetTool(config) {
  return {
    name: 'forget',
    description: [
      '把一条记忆真删掉（不是标记成过时）。只在人明确要求忘掉某件事、或者一条记忆确实是错的时候用。',
      '',
      '找不到就什么都不删；命中两条以上也什么都不删，会把候选列出来让你说得更准。',
      '删掉的原话会留一行审计（哪天、删了哪句、为什么），人在 memory/forgotten.md 里看得到。',
      '只是「变了」而不是「错了」的，用 supersede，别用这个。',
    ].join('\n'),
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        subj: { type: 'string', description: '主语，与 remember 时写的一致，形如 <对方>.<维度>。' },
        pred: { type: 'string', description: '谓词，例如 coffee。' },
        text: { type: 'string', description: '按正文片段找：原话里包含这几个字。' },
        where: {
          type: 'string',
          enum: ['any', 'person', 'facts'],
          description: '在哪儿找：any（默认，他的档案 + 长期事实）、person、facts。',
        },
        reason: { type: 'string', description: '为什么删，一句话。会写进审计。' },
      },
      // 空数组是故意的：subj+pred 与 text 二选一，没有哪个「必须」。真正的要求在 execute 里
      // 用一句话拒绝（「要给一个找得到的条件」），比让 schema 说不清更好。
      required: [],
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          action: { type: 'string' },
          file: { type: 'string' },
          message: { type: 'string' },
        },
        required: ['action', 'file', 'message'],
      },
      render: (_args, value) => [{ type: 'text', text: value.message }],
    },
    async execute(args) {
      const chat = process.env[config.envChatKey || 'BOT_CHAT']
      note('forget', `${args.subj ?? ''}.${args.pred ?? ''} ${args.text ?? ''}`)
      const { paths, personFile, person, facts, factsFile } = readAll(config, chat)
      const scope = args.where || 'any'
      const subj = normVal(args.subj)
      const pred = normVal(args.pred)
      const needle = typeof args.text === 'string' ? args.text.trim() : ''
      if (!needle && !(subj && pred)) {
        return { action: 'ERROR', file: '', message: '要给一个找得到的条件：subj + pred，或者 text 里的几个字。' }
      }
      const pools = []
      if (scope !== 'facts' && personFile) pools.push([personFile, person])
      if (scope !== 'person') pools.push([factsFile, facts])
      const hits = []
      for (const [poolFile, entries] of pools) {
        for (const entry of entries) {
          const byField = Boolean(subj && pred) && normVal(entry.fields?.subj) === subj && normVal(entry.fields?.pred) === pred
          const byText = Boolean(needle) && (entry.text || '').includes(needle)
          if (byField || byText) hits.push({ file: poolFile, entry })
        }
      }
      if (hits.length === 0) {
        return { action: 'NOT_FOUND', file: '', message: `没找到符合条件的记忆，什么都没删（找的是：${needle || `${subj}.${pred}`}）。` }
      }
      if (hits.length > 1) {
        const list = hits.slice(0, 3).map((hit) => `· ${hit.entry.text}`).join('\n')
        return { action: 'AMBIGUOUS', file: '', message: `命中 ${hits.length} 条，什么都没删。说得更准一点再来：\n${list}` }
      }
      const hit = hits[0]
      if (!removeLine(hit.file, hit.entry)) {
        return { action: 'ERROR', file: hit.file, message: '那一行不见了（可能刚被改过），这次没删。' }
      }
      appendAudit(paths.root, {
        date: today(),
        who: speakerOf(chat),
        raw: hit.entry.raw,
        reason: typeof args.reason === 'string' ? args.reason.trim() : '',
      })
      return { action: 'FORGOTTEN', file: hit.file, message: `删了：${hit.entry.text}。原话留在审计里，要找回来能查。` }
    },
  }
}

function makeAliasTool(config) {
  return {
    name: 'alias',
    description: [
      '记住别人怎么叫他：群昵称、小名。记下来之后，群里出现这个名字时她会被叫醒。',
      '',
      '**方向别记反**：这里记的是「别人喊他什么」（老张、张哥），不是「你该怎么称呼他」。',
      '他要是说「你以后叫我 qw」，那是称呼问题——按注入里给你的 [备注]/[称呼] 办就行，不用调这个工具；',
      '那份名单是人写的，你改不了。',
      '',
      '只在人明确说了「群里都叫我 Y」「大家都喊我 Z」，或者他自我介绍时用。别从上下文里猜。',
      '一个人最多 6 个叫法；他说「别这么叫」就用 op=forget 删掉。',
      '这不是好感名单（那份是人写的，在 persona/people.seed.json，你改不了）。',
    ].join('\n'),
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        op: {
          type: 'string',
          enum: ['add', 'forget'],
          description: 'add 记一个叫法，forget 删一个叫法。默认 add。',
        },
        name: { type: 'string', description: '叫法本身，例如 老张、张哥。不带空格和标点。' },
        qq: { type: 'string', description: '这是谁的叫法。默认就是正在跟你说话的人。' },
        source: { type: 'string', description: '哪来的，比如「群昵称」「他自己说的」。会写进文件，方便以后核对。' },
      },
      required: ['name'],
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          action: { type: 'string' },
          aliases: { type: 'array', items: { type: 'string' } },
          message: { type: 'string' },
        },
        required: ['action', 'message'],
      },
      render: (_args, value) => [{ type: 'text', text: value.message }],
    },
    async execute(args) {
      const chat = process.env[config.envChatKey || 'BOT_CHAT']
      const { root } = resolvePaths(config)
      const who = String(args.qq ?? '').trim() || speakerOf(chat)
      const name = typeof args.name === 'string' ? args.name.trim() : ''
      note('alias', `${args.op || 'add'} ${who} ${name}`)
      if (args.op === 'forget') {
        const out = removeAlias({ memoryDir: root, qq: who, alias: name })
        return { action: out.ok ? 'REMOVED' : 'ERROR', aliases: out.remaining ?? [], message: out.message }
      }
      const out = saveAlias({
        memoryDir: root,
        qq: who,
        alias: name,
        source: typeof args.source === 'string' ? args.source.trim() : '',
        at: today(),
      })
      return { action: out.ok ? (out.already ? 'EXISTS' : 'ADDED') : 'ERROR', aliases: out.aliases ?? [], message: out.message }
    },
  }
}

function makeRecallTool(config) {
  return {
    name: 'recall',
    description: [
      '在长期记忆里找条目，返回原文。被问「你记得我什么」时用它，不要凭印象编。',
      '返回空就是真的没有 —— 那就说不记得，不要猜。',
    ].join('\n'),
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        query: { type: 'string', description: '要找什么，用他原话里的词。留空 = 按重要度和新近程度列。' },
        limit: { type: 'integer', minimum: 1, maximum: 20, description: '最多几条，默认 8。' },
      },
      required: ['query'],
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          count: { type: 'integer' },
          hits: {
            type: 'array',
            items: {
              type: 'object',
              properties: {
                date: { type: 'string' },
                text: { type: 'string' },
                file: { type: 'string' },
              },
              required: ['date', 'text', 'file'],
            },
          },
          message: { type: 'string' },
        },
        required: ['count', 'hits', 'message'],
      },
      render: (_args, value) => [{ type: 'text', text: value.message }],
    },
    async execute(args) {
      const { person, facts } = readAll(config, process.env[config.envChatKey || 'BOT_CHAT'])
      const all = [...person, ...facts]
      const limit = args.limit || 8
      const ranked = rank(all, { query: String(args.query || ''), halfLifeDays: config.halfLifeDays || 30 })
        .filter((r) => r.score > 0.25)
        .slice(0, limit)
      const hits = ranked.map(({ entry }) => ({ date: entry.date || '', text: entry.text, file: entry.file }))
      const message =
        hits.length === 0
          ? '记忆里没有对得上的条目。'
          : hits.map((h) => (h.date ? `${h.date} ${h.text}` : h.text)).join('\n')
      return { count: hits.length, hits, message }
    },
  }
}

// 学到的裁判案例（P8）：只能追加到 appraisal.learned.md，动不了人定的 appraisal.md。
function makeLearnCaseTool(config) {
  return {
    name: 'learn_case',
    description: [
      '当你觉得某类事该加分还是减分、而现行规矩没写清时，把它记成一条案例，以后遇到同类事有先例。',
      '',
      '只在「他做了什么」让你产生判断时记，不要因为发了消息就记。',
      `一天最多 ${CASE_LIMIT_PER_DAY} 条，到上限会被拒绝 —— 那就别记了（拒绝也是正常结果，不是错误）。`,
      '这个文件人可以直接删掉，删了就等于回到出厂规矩，所以别怕记错，也不要试图改规矩本身。',
      '要记的是事实（他喝咖啡不加糖）就用 remember，不要用这个。',
    ].join('\n'),
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        delta: { type: 'integer', minimum: -5, maximum: 5, description: '这类事该算几分，负数是不喜欢。' },
        event: { type: 'string', description: '一句话说清是什么事，例如「他花十分钟解释为什么不该让模型改文件」。' },
        reason: { type: 'string', description: '为什么这么算（可选）。' },
      },
      required: ['delta', 'event'],
    },
    output: {
      schema: {
        type: 'object',
        properties: {
          ok: { type: 'boolean' },
          count: { type: 'integer' },
          message: { type: 'string' },
        },
        required: ['ok', 'count', 'message'],
      },
      render: (_args, value) => [{ type: 'text', text: value.message }],
    },
    async execute(args) {
      const root = resolvePaths(config).root
      const result = appendCase({
        memoryDir: root,
        delta: args.delta,
        event: args.event,
        reason: args.reason,
      })
      note('learn_case', `${args.delta} ${result.ok ? 'OK' : 'REFUSED'} ${String(args.event).slice(0, 40)}`)
      return { ok: result.ok, count: result.count, message: result.message }
    },
  }
}

// 「不知道」的第三种（外面的事）走哪条路，取决于这台机器上到底有没有联网查的能力。
// 报一个不存在的能力比没有能力更糟：她会答应「我去查」，然后什么也查不到。
function hasSearchTool(ctx) {
  for (const name of ['web_search', 'web-search', 'webSearch', 'search_web']) {
    try {
      if (ctx.tools.get(name)) return true
    } catch {
      // 没有这个工具，继续试下一个名字
    }
  }
  return false
}

export function apply(ctx, config = {}) {
  const canSearch = hasSearchTool(ctx)
  try {
    ctx.systemPrompt.section({
      name: 'memory:person',
      // 放在整份 prompt 的末尾：写在前面会被 AGENTS.md 里「读 people 文件」的旧习惯盖掉（2026-10-29 实测）。
      order: 9100,
      text: () => buildInjection(config, { canSearch }),
    })
  } catch (error) {
    console.error(`[memory-persona] prompt section skipped: ${error}`)
  }

  for (const tool of [
    makeRememberTool(config),
    makeRecallTool(config),
    makeSupersedeTool(config),
    makeLearnCaseTool(config),
    makeForgetTool(config),
    makePromiseTool(config),
    makeRotateTool(config),
    makeAliasTool(config),
  ]) {
    try {
      ctx.tools.register(tool)
    } catch (error) {
      // 一个工具坏了也不许拦住 harness 启动
      console.error(`[memory-persona] ${tool.name} registration skipped: ${error}`)
    }
  }
}

// 给测试用的纯导出（不走 cordis）
export { buildInjection, newestEntryStamp, hasSearchTool, makeLearnCaseTool, makePromiseTool, makeRotateTool, makeAliasTool, normVal, overlap }
export { addPromise, promiseChatOf, brainUrlOf } from './promise.js'
export { requestRotate, readMarker, clearMarker, markerNameOf, markerPathOf, insertCarryLine } from './rotate.js'
export { aliasesFor, matchesAlias, readAliases, removeAlias, saveAlias } from './aliases.js'
