import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import {
  DEFAULT_PACK,
  decayAffinity,
  configure,
  numbers,
  DAY,
} from '../src/affinity.js'
import { validatePack, mergePack, readPack, resolvePack, personaDirOf } from '../src/pack.js'
import { renderTraits, renderIdentity, TRAIT_MAX_CLAUSES } from '../src/recall.js'
import { buildInjection } from '../src/index.js'

const repoRoot = new URL('..', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')

// 每个用例前面都回到出厂值：configure 是模块级状态，漏了这条会让后面的用例互相污染。
function reset() {
  configure(null)
}

function withPack(content) {
  const root = mkdtempSync(join(tmpdir(), 'persona-pack-'))
  mkdirSync(join(root, 'persona'), { recursive: true })
  if (content !== undefined) {
    writeFileSync(join(root, 'persona', 'pack.json'),
      typeof content === 'string' ? content : JSON.stringify(content), 'utf8')
  }
  return { root, personaDir: join(root, 'persona') }
}

test('packs/default.json 与代码里的出厂值一致（改了一边另一边必须跟上）', () => {
  const shipped = JSON.parse(readFileSync(join(repoRoot, 'packs', 'default.json'), 'utf8'))
  // identity.alias 是唯一允许不同的键：出厂默认必须是空（换人不继承旧名），
  // 而仓库里这份模板带着真实旧名 omo，方便人照着改。
  assert.deepEqual(Object.keys(shipped.identity), Object.keys(DEFAULT_PACK.identity))
  const strip = (p) => ({ ...p, identity: { ...p.identity, alias: '' } })
  assert.deepEqual(strip(shipped), strip(DEFAULT_PACK))
})

test('未知顶层键报错，不静默忽略', () => {
  assert.throws(() => validatePack({ afinity: { likeHalfLifeDays: 10 } }),
    /未知键：afinity/)
})

test('未知嵌套键也报错（写错 traits 的键名比缺一个键更难发现）', () => {
  assert.throws(() => validatePack({ traits: { temper: 0.9 } }),
    /traits\.temper/)
})

test('thresholds 必须严格递增，且与等级数对齐', () => {
  assert.throws(() => validatePack({ familiarity: { thresholds: [30, 10, 60, 100] } }),
    /严格递增/)
  assert.throws(() => validatePack({ familiarity: { thresholds: [10, 30, 60] } }),
    /应有 4 个/)
})

test('complexity 必须与 levels 等长且落在 0..1', () => {
  assert.throws(() => validatePack({ complexity: [0.1, 0.2, 0.3] }), /应有 5 项/)
  assert.throws(() => validatePack({ complexity: [0.1, 0.2, 0.4, 0.65, 1.5] }), /超出范围/)
})

test('数值型字段不接受字符串', () => {
  assert.throws(() => validatePack({ mood: { tauDays: '3' } }), /必须是数字/)
})

test('部分覆盖真的生效：半衰期改 60 天，衰减明显变慢', () => {
  try {
    reset()
    const fast = decayAffinity(40, 0, 30 * DAY)  // 出厂 30 天半衰期 → 剩一半
    configure(mergePack(DEFAULT_PACK, { affinity: { likeHalfLifeDays: 60 } }))
    const slow = decayAffinity(40, 0, 30 * DAY)  // 60 天半衰期 → 只掉到 2^(-0.5)
    assert.equal(fast, 20)
    assert.equal(slow, 28.28)
    assert.equal(numbers().affinity.dislikeHalfLifeDays, 60, '没覆盖的键仍是出厂值')
  } finally {
    reset()
  }
})

test('configure(null) 回到出厂值（回滚通道）', () => {
  configure(mergePack(DEFAULT_PACK, { caps: { posMax: 9 } }))
  assert.equal(numbers().caps.posMax, 9)
  reset()
  assert.equal(numbers().caps.posMax, 3)
})

test('pack.json 不存在 = 全用出厂值，不是错误', () => {
  const { personaDir } = withPack(undefined)
  const got = readPack(personaDir)
  assert.equal(got.pack, null)
  const resolved = resolvePack({ personaDir })
  assert.equal(resolved.present, false)
  assert.equal(resolved.error, '')
  assert.deepEqual(resolved.numbers, DEFAULT_PACK)
  reset()
})

test('pack.json 存在时覆盖，缺失的键补出厂值', () => {
  const { personaDir } = withPack({ caps: { daily: 30 } })
  const resolved = resolvePack({ personaDir })
  assert.equal(resolved.present, true)
  assert.equal(resolved.numbers.caps.daily, 30)
  assert.equal(resolved.numbers.caps.negMax, 5)
  reset()
})

test('坏 JSON 不抛到调用方：退回出厂值并把原因带出来', () => {
  const { personaDir } = withPack('{ oops')
  const resolved = resolvePack({ personaDir })
  assert.equal(resolved.present, false)
  assert.match(resolved.error, /pack\.json 读不了/)
  assert.deepEqual(resolved.numbers, DEFAULT_PACK)
  reset()
})

test('运维 config 覆盖优先于 pack.json', () => {
  const { personaDir } = withPack({ affinity: { likeHalfLifeDays: 60 }, budgets: { inject: 900 } })
  const resolved = resolvePack({ personaDir, config: { halfLifeDays: 15, injectBudgetChars: 1200 } })
  assert.equal(resolved.numbers.affinity.likeHalfLifeDays, 15)
  assert.equal(resolved.numbers.budgets.inject, 1200)
  reset()
})

test('personaDirOf 指向 memory 的兄弟目录', () => {
  assert.equal(personaDirOf('/brain/memory').replaceAll('\\', '/'), '/brain/persona')
})

test('renderTraits：出厂 0.5 不说话，偏出去才加一行', () => {  assert.deepEqual(renderTraits(DEFAULT_PACK.traits), [])
  const verb = renderTraits({ ...DEFAULT_PACK.traits, verbosity: 0.8 })
  assert.equal(verb.length, 1)
  assert.match(verb[0], /话可以多一点/)
  const pride = renderTraits({ ...DEFAULT_PACK.traits, pride: 0.2 })
  assert.match(pride[0], /被夸就认/)
  const both = renderTraits({ verbosity: 0.9, warmth: 0.1, pride: 0.9, jealousy: 0.9 })
  assert.match(both[0], /话可以多一点.*不主动反问.*有点拽.*不太高兴/)
})
test('renderTraits：formality 的方向不许反（affinity.js 说 0=口语 / 1=讲究）', () => {
  // 2026-10-31 修：这两句从 P11 起对调，0.2 渲染出「用词讲究」，与参数意图相反且不报错。
  assert.match(renderTraits({ formality: 0.8 })[0], /用词讲究一点/, 'formality 高 = 讲究')
  assert.match(renderTraits({ formality: 0.2 })[0], /用词随意/, 'formality 低 = 口语')
})
test('注入端到端：pack.json 的 traits 与预算真的生效', () => {
  const { root } = withPack({ traits: { verbosity: 0.9 }, budgets: { inject: 1500 } })
  mkdirSync(join(root, 'memory', 'people'), { recursive: true })
  writeFileSync(join(root, 'memory', 'people', '123.md'),
    '<!-- persona: affinity=60 mood=60 mood_ts=2026-10-30T00:00:00.000Z last_seen=2026-10-30T00:00:00.000Z first_met=2026-10-20T00:00:00.000Z positive_weight=40 turns=5 day=2026-10-30 day_sum=0 pinned=false -->\n- 2026-10-27 他喝咖啡只喝冰美式\n', 'utf8')
  writeFileSync(join(root, 'memory', 'facts.md'), '- 2026-10-29 机器 4 核\n', 'utf8')

  const saved = { chat: process.env.BOT_CHAT, text: process.env.BOT_TEXT }
  process.env.BOT_CHAT = 'private:123'
  process.env.BOT_TEXT = ''
  try {
    const out = buildInjection({ root: join(root, 'memory') })
    assert.match(out, /\[性子\] 话可以多一点/)
    assert.match(out, /\[感觉\]/, '性子那行不能把感觉段挤掉')
    assert.ok(out.length <= 1500)

    // 预算压到 300：宁可整段空着，也不许超预算。
    writeFileSync(join(root, 'persona', 'pack.json'), JSON.stringify({ budgets: { inject: 300 } }), 'utf8')
    const tight = buildInjection({ root: join(root, 'memory') })
    assert.ok(tight.length <= 300, `压到 300 后实际 ${tight.length}`)
  } finally {
    if (saved.chat === undefined) delete process.env.BOT_CHAT; else process.env.BOT_CHAT = saved.chat
    if (saved.text === undefined) delete process.env.BOT_TEXT; else process.env.BOT_TEXT = saved.text
    reset()
  }
})

test('proactive：出厂 10 条 / 22→8，可被 pack.json 覆盖', () => {
  const { personaDir } = withPack({ proactive: { perDay: 4, quietStart: 23, quietEnd: 9 } })
  const out = resolvePack({ personaDir })
  assert.deepEqual(out.numbers.proactive, { perDay: 4, quietStart: 23, quietEnd: 9 })
  assert.equal(out.error, '')
  reset()
  // 没写就提出厂值，而不是 undefined（app 那边不必再兜一层）。
  assert.deepEqual(numbers().proactive, { perDay: 10, quietStart: 22, quietEnd: 8 })
})

test('proactive：超出范围与写错的键都报错', () => {
  assert.throws(() => validatePack({ proactive: { perDay: 20 } }), /perDay 超出范围 \[0, 18\]/)
  assert.throws(() => validatePack({ proactive: { perDay: 3.5 } }), /perDay 必须是整数/)
  assert.throws(() => validatePack({ proactive: { quietStart: 24 } }), /quietStart 超出范围 \[0, 23\]/)
  assert.throws(() => validatePack({ proactive: { quietStart: 8, quietEnd: 8 } }), /不能相同/)
  assert.throws(() => validatePack({ proactive: { perDays: 3 } }), /proactive\.perDays/)
})
test('identity：名字是唯一来源，缺名字就报错而不是静默用出厂值', () => {
  assert.throws(() => validatePack({ identity: { name: '' } }), /identity\.name/)
  assert.throws(() => validatePack({ identity: { name: '   ' } }), /identity\.name/)
  assert.throws(() => validatePack({ identity: { name: '小满', nickname: '阿岚' } }), /identity\.nickname/)
  assert.deepEqual(renderIdentity({}), [])
  assert.deepEqual(renderIdentity({ name: '小满' }), ['[称呼] 你叫小满，跟他说话直接叫「你」。'])
  assert.deepEqual(renderIdentity({ name: '小满', alias: '阿岚', address: '喂' }),
    ['[称呼] 你叫小满（以前叫阿岚），跟他说话直接叫「喂」。'])
  // 她记下的称呼压过包里那个全局默认，并且带一句「以这里为准」
  assert.deepEqual(renderIdentity({ name: '小满', address: '你' }, 'qw'), [
    '[称呼] 你叫小满，跟他说话直接叫「qw」。这是他自己后来定下的；别处的称呼说法跟它冲突时，以这里为准。',
  ])
  assert.deepEqual(renderIdentity({ name: '小满', address: '你' }, '   '),
    ['[称呼] 你叫小满，跟他说话直接叫「你」。'])
})

test('八轴：全部偏离也只输出四句，挑偏离最远的那四条', () => {
  const all = Object.fromEntries(Object.keys(DEFAULT_PACK.traits).map((k) => [k, 0.95]))
  const lines = renderTraits(all)
  assert.equal(lines.length, 1)
  assert.equal((lines[0].match(/；/g) || []).length, TRAIT_MAX_CLAUSES - 1)
  // 只把 humor 拉满：只出一句，且必须是它
  const onlyHumor = renderTraits({ ...DEFAULT_PACK.traits, humor: 0.9 })
  assert.deepEqual(onlyHumor, ['[性子] 可以贫一句、拿他开个玩笑，别过火。'])
})

test('八轴覆盖大五的每一维，且每轴都有高/低两侧措辞', () => {
  const keys = Object.keys(DEFAULT_PACK.traits)
  assert.deepEqual(keys, ['verbosity', 'warmth', 'pride', 'jealousy', 'humor', 'volatility', 'formality', 'curiosity'])
  for (const k of keys) {
    const high = renderTraits({ [k]: 1 })
    const low = renderTraits({ [k]: 0 })
    assert.equal(high.length, 1, `${k} 高侧没有措辞`)
    assert.equal(low.length, 1, `${k} 低侧没有措辞`)
    assert.notEqual(high[0], low[0], `${k} 高低两侧是同一句话`)
  }
})
