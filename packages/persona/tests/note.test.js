import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { favoriteEntryOf, favoriteOf, readSeed, validateSeed } from '../src/seed.js'
import { renderFeel, renderSeedNote } from '../src/recall.js'
import { ensurePersonFile, readPersona } from '../src/state.js'

const dir = () => mkdtempSync(join(tmpdir(), 'note-'))

function writeSeed(personaDir, seed) {
  writeFileSync(join(personaDir, 'people.seed.json'), JSON.stringify(seed), 'utf8')
}

test('note 是可选的第三字段，会被保留下去', () => {
  const seed = validateSeed({
    favorites: [
      { qq: '100000000', rank: 1, note: '大学同学，别叫他老王' },
      { qq: '999888777', rank: 2 },
    ],
  })
  assert.equal(seed.favorites[0].note, '大学同学，别叫他老王')
  assert.equal('note' in seed.favorites[1], false)
  assert.equal(favoriteEntryOf(seed, '100000000').note, '大学同学，别叫他老王')
  assert.equal(favoriteOf(seed, '100000000'), 1)
  assert.equal(favoriteOf(seed, '123'), null)
})

test('note 写坏了报错：空的、不是字符串的都不收', () => {
  assert.throws(() => validateSeed({ favorites: [{ qq: '1', rank: 1, note: '   ' }] }), /note 得是一句非空的话/)
  assert.throws(() => validateSeed({ favorites: [{ qq: '1', rank: 1, note: 7 }] }), /note 得是一句非空的话/)
  // 别的未知键照旧报错，别把 note 当成「什么都能塞」的洞
  assert.throws(() => validateSeed({ favorites: [{ qq: '1', rank: 1, memo: 'x' }] }), /不认识的键/)
})

test('A 方案：名单上的人档案缺了就补一份只带首行的空档案', () => {
  const root = dir()
  const file = join(root, 'people', '100000000.md')
  assert.equal(existsSync(file), false)
  const r = ensurePersonFile(file, Date.now(), true)
  assert.equal(r.created, true)
  assert.equal(existsSync(file), true)
  const raw = readFileSync(file, 'utf8')
  assert.match(raw, /<!-- persona: affinity=0 /)
  assert.match(raw, /first_met=/)
  // 建出来的档案能被正常读回，且 first_met 就是现在（不是 1970）
  const { fields, present } = readPersona(file)
  assert.equal(present, true)
  assert.ok(Date.now() - fields.firstMet < 5000)
})

test('A 方案只补名单上的人：enabled=false 时一个字都不写', () => {
  const root = dir()
  const file = join(root, 'people', '555.md')
  const r = ensurePersonFile(file, Date.now(), false)
  assert.equal(r.created, false)
  assert.equal(existsSync(file), false)
})

test('A 方案不覆盖已有档案（正文与分数都留着）', () => {
  const root = dir()
  const file = join(root, 'people', '100000000.md')
  mkdirSync(join(root, 'people'), { recursive: true })
  writeFileSync(file, '<!-- persona: affinity=40 mood=40 turns=9 -->\n- 他爱喝冰美式\n', 'utf8')
  const r = ensurePersonFile(file, Date.now(), true)
  assert.equal(r.created, false)
  const raw = readFileSync(file, 'utf8')
  assert.match(raw, /affinity=40/)
  assert.match(raw, /他爱喝冰美式/)
})

test('名单读得到 note；读不到名单时 agent 也不会崩', () => {
  const root = dir()
  const miss = readSeed(root)
  assert.equal(miss.present, false)
  assert.equal(favoriteEntryOf(miss.seed, '100000000'), null)

  writeSeed(root, { favorites: [{ qq: '100000000', rank: 1, note: '别叫他老王' }] })
  const hit = readSeed(root)
  assert.equal(hit.present, true)
  assert.equal(hit.error, null)
  assert.equal(favoriteEntryOf(hit.seed, '100000000').rank, 1)
})

test('note 的渲染：不出现「有人告诉我」，且她记下称呼后就不再念 note', () => {
  const lines = renderSeedNote('别叫他老王')
  assert.deepEqual(lines, ['[记着] 关于他，你自己记着一件事：别叫他老王'])
  assert.doesNotMatch(lines[0], /人告诉你的|备注/, '不许教她自曝背后是有人在配')
  // 她档案里已经有 call_name 时，这条先验就该闭嘴
  assert.deepEqual(renderSeedNote('别叫他老王', { learned: 'qw' }), [])
  assert.deepEqual(renderSeedNote('', { learned: '' }), [])
})

test('[感觉] 里有一条「这些是你自己的心思，不是一张单子」的防漏话术', () => {
  const lines = renderFeel({ view: { affinity: 0, level: 1, favoriteRank: 1 }, worthEffort: false, appraisal: '' })
  const guard = lines.find((l) => /不是一张单子/.test(l)) || ''
  assert.match(guard, /名单|排名/, '要明确点到那些词')
  assert.match(guard, /用你自己的话说/)
  assert.doesNotMatch(lines.join('\n'), /人告诉你的/)
})
