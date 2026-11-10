import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { readSeed, favoriteOf, validateSeed, SEED_FILE } from '../src/seed.js'
import { viewOf, defaults } from '../src/state.js'
import { renderFeel } from '../src/recall.js'
import { buildInjection } from '../src/index.js'

const tmp = () => mkdtempSync(join(tmpdir(), 'seed-'))

function writeSeed(dir, value) {
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, SEED_FILE), typeof value === 'string' ? value : JSON.stringify(value), 'utf8')
  return dir
}

test('没有名单文件 = 空名单，不是错误', () => {
  const dir = tmp()
  const { seed, present, error } = readSeed(dir)
  assert.deepEqual(seed, { allowed: [], favorites: [] })
  assert.equal(present, false)
  assert.equal(error, null)
  assert.equal(favoriteOf(seed, '100000000'), null)
})

test('正常名单：allowed 与 favorites 都读出来', () => {
  const dir = writeSeed(tmp(), { allowed: ['100000000'], favorites: [{ qq: '100000000', rank: 1 }] })
  const { seed, present, error } = readSeed(dir)
  assert.equal(present, true)
  assert.equal(error, null)
  assert.deepEqual(seed.allowed, ['100000000'])
  assert.equal(favoriteOf(seed, '100000000'), 1)
  assert.equal(favoriteOf(seed, '999888777'), null)
})

test('名单写坏了不连带她不能说话：退回空名单并把原因带出来', () => {
  const dir = writeSeed(tmp(), '{ 这不是 json')
  const { seed, present, error } = readSeed(dir)
  assert.equal(present, true)
  assert.deepEqual(seed.favorites, [])
  assert.match(error, /读不了 people\.seed\.json/)
})

test('未知键、rank 非整数、重复 qq、重复 rank 都报错', () => {
  assert.throws(() => validateSeed({ favorites: [], favourite: 1 }), /不认识的键/)
  assert.throws(() => validateSeed({ favorites: [{ qq: '1', rank: 1, memo: 'x' }] }), /不认识的键/)
  assert.throws(() => validateSeed({ favorites: [{ qq: '1', rank: 1.5 }] }), /必须是 ≥1 的整数/)
  assert.throws(() => validateSeed({ favorites: [{ qq: '1', rank: 0 }] }), /必须是 ≥1 的整数/)
  assert.throws(() => validateSeed({ favorites: [{ qq: '1', rank: 1 }, { qq: '1', rank: 2 }] }), /出现了两次/)
  assert.throws(() => validateSeed({ favorites: [{ qq: '1', rank: 1 }, { qq: '2', rank: 1 }] }), /同一个名次/)
  assert.throws(() => validateSeed({ allowed: [1] }), /allowed 必须是 QQ 号字符串数组/)
})

test('名单上的人：顶格用心，但分数照旧由时间定（不豁免衰减）', () => {
  const now = Date.parse('2026-10-30T12:00:00.000Z')
  const fields = { ...defaults(now), affinity: -80, firstMet: now - 400 * 86400000, positiveWeight: 60 }
  const offList = viewOf(fields, now)
  const onList = viewOf(fields, now, 1)
  assert.equal(onList.favoriteRank, 1)
  assert.equal(onList.effortLevel, 4)
  assert.equal(onList.complexity, 0.85)
  assert.ok(offList.effortLevel < 4, `不在名单上不该顶格（实际 ${offList.effortLevel}）`)
  // 划重点：负面好感照旧生效 —— 名单不等于免罚。
  assert.ok(onList.affinity < 0)
  assert.equal(viewOf(fields, now).favoriteRank, null)
})

test('名次只进措辞，不改数值', () => {
  const base = { affinity: 0, level: 2, pinned: false, favoriteRank: null }
  const say = (view) => renderFeel({ view: { ...base, ...view }, worthEffort: false, appraisal: '' })[0]
  assert.match(say({ favoriteRank: 1 }), /最要紧的那个/)
  assert.match(say({ favoriteRank: 2 }), /很要紧/)
  assert.doesNotMatch(say({ favoriteRank: 2 }), /最要紧/)
  assert.match(say({ pinned: true }), /最要紧/)
  assert.doesNotMatch(say({}), /要紧/)
})

test('注入里出现「最要紧」，且没有名单文件时不出现', () => {
  const root = mkdtempSync(join(tmpdir(), 'seed-inj-'))
  const memory = join(root, 'memory')
  const persona = join(root, 'persona')
  mkdirSync(join(memory, 'people'), { recursive: true })
  writeFileSync(join(memory, 'people', '100000000.md'), '<!-- persona: affinity=0 mood=0 turns=3 -->\n- 2026-10-27 他喝咖啡只喝冰美式 <!-- subj=他.drink pred=coffee val=冰美式 imp=8 -->\n', 'utf8')

  process.env.BOT_CHAT = 'private:100000000'
  process.env.BOT_TEXT = '咖啡'
  try {
    const before = buildInjection({ root: memory })
    assert.doesNotMatch(before, /最要紧/)
    writeSeed(persona, { allowed: ['100000000'], favorites: [{ qq: '100000000', rank: 1 }] })
    const after = buildInjection({ root: memory })
    assert.match(after, /最要紧/)
    assert.match(after, /\[感觉\]/)
  } finally {
    delete process.env.BOT_CHAT
    delete process.env.BOT_TEXT
  }
})
