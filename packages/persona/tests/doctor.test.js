import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { doctor, renderDoctor, flatKeys } from '../src/doctor.js'
import { DEFAULT_PACK } from '../src/affinity.js'

const tmp = () => mkdtempSync(join(tmpdir(), 'doctor-'))

// 造一个最小 brain 树：persona/ 与 memory/ 两个兄弟目录。
function brain({ pack, voice = 'v', appraisal = 'a', seed, memory = true } = {}) {
  const root = tmp()
  const persona = join(root, 'persona')
  const mem = join(root, 'memory')
  mkdirSync(persona, { recursive: true })
  if (memory) mkdirSync(mem, { recursive: true })
  if (voice) writeFileSync(join(persona, 'voice.md'), voice, 'utf8')
  if (appraisal) writeFileSync(join(persona, 'appraisal.md'), appraisal, 'utf8')
  if (pack !== undefined) writeFileSync(join(persona, 'pack.json'), typeof pack === 'string' ? pack : JSON.stringify(pack), 'utf8')
  if (seed !== undefined) writeFileSync(join(persona, 'people.seed.json'), JSON.stringify(seed), 'utf8')
  if (memory) writeFileSync(join(mem, 'facts.md'), 'f', 'utf8')
  return root
}

test('flatKeys 把嵌套摊成点号，数组当叶子', () => {
  const got = new Map(flatKeys({ a: { b: 1, c: [1, 2] }, d: 'x' }))
  assert.equal(got.get('a.b'), 1)
  assert.deepEqual(got.get('a.c'), [1, 2])
  assert.equal(got.get('d'), 'x')
})

test('有 pack.json：写了的键标文件、没写的标出厂，缺的键都列得出来', () => {
  const root = brain({ pack: { identity: { name: '小满', alias: '', address: '你' } } })
  const r = doctor({ brainRoot: root })
  assert.equal(r.present, true)
  assert.equal(r.error, '')
  const name = r.keys.find((k) => k.key === 'identity.name')
  assert.equal(name.value, '小满')
  assert.equal(name.source, 'file')
  const traits = r.keys.find((k) => k.key === 'traits.humor')
  assert.equal(traits.source, 'factory')
  assert.equal(traits.value, DEFAULT_PACK.traits.humor)
  // 只写了一个键，其余全是出厂值——这就是换人格时最容易漏的那一片。
  assert.ok(r.missingInFile.includes('traits.humor'))
  assert.ok(!r.missingInFile.includes('identity.name'))
})

test('完全没有 pack.json：整套出厂值，并明确警告', () => {
  const root = brain({ voice: 'v', appraisal: 'a' })
  const r = doctor({ brainRoot: root })
  assert.equal(r.present, false)
  assert.equal(r.keys.length, flatKeys(DEFAULT_PACK).length)
  assert.ok(r.keys.every((k) => k.source === 'factory'))
  assert.ok(r.warnings.some((w) => w.includes('整套数值都是出厂值')))
})

test('pack.json 写坏了：报告里留下原因，但不抛', () => {
  const root = brain({ pack: '{ 这不是 json' })
  const r = doctor({ brainRoot: root })
  assert.equal(r.present, false)
  assert.match(r.error, /.+/)
  assert.ok(r.warnings.some((w) => w.includes('读不了')))
})

test('包里写了不认识的键：读的时候就被拦下，报告里留下原因（不是静默忽略）', () => {
  const root = brain({ pack: { identity: { name: 'X', alias: '', address: '你' }, traits: { humor: 0.5, 撒谎: 1 } } })
  const r = doctor({ brainRoot: root })
  assert.equal(r.present, false)
  assert.match(r.error, /未知键|不认识的键/)
  assert.ok(r.warnings.some((w) => w.includes('读不了')))
})

test('必填文件与期望文件分开报（缺 state.md 报红，缺 facts.public.md 只降级）', () => {
  const root = brain({ pack: { identity: { name: 'X', alias: '', address: '你' } } })
  const r = doctor({ brainRoot: root })
  assert.deepEqual(r.requiredMissing.sort(), ['memory/state.md'])
  assert.ok(r.expectedMissing.includes('memory/facts.public.md'))
})

test('名单：没有文件给警告，写坏了把错误带出来', () => {
  const none = doctor({ brainRoot: brain({ pack: { identity: { name: 'X', alias: '', address: '你' } } }) })
  assert.equal(none.seed.present, false)
  assert.ok(none.warnings.some((w) => w.includes('people.seed.json')))

  const root = brain({ pack: { identity: { name: 'X', alias: '', address: '你' } }, seed: { allowed: ['100000000'], favorites: [{ qq: '100000000', rank: 1, note: '大学同学' }] } })
  const r = doctor({ brainRoot: root })
  assert.equal(r.seed.present, true)
  assert.equal(r.seed.allowed, 1)
  assert.equal(r.seed.favorites, 1)

  writeFileSync(join(root, 'persona', 'people.seed.json'), JSON.stringify({ favorites: [{ qq: '1', rank: 0 }] }), 'utf8')
  const bad = doctor({ brainRoot: root })
  assert.match(bad.seed.error, /rank/)
})

test('renderDoctor 打印来源列与三段落', () => {
  const root = brain({ pack: { identity: { name: '小满', alias: '', address: '你' } } })
  const text = renderDoctor(doctor({ brainRoot: root }))
  assert.match(text, /人格包：/)
  assert.match(text, /数值：文件里写了 \d+ \/ \d+ 个键/)
  assert.match(text, /名单：/)
  assert.match(text, /她学到的案例：0 条/)
})

test('她记得的人：只读展示好感与档位，名单名次来自 people.seed.json', () => {
  const root = brain({
    pack: { identity: { name: 'X', alias: '', address: '你' } },
    seed: { allowed: ['100000000'], favorites: [{ qq: '100000000', rank: 1 }] },
  })
  // 首行是账本（ensurePersonFile 的格式），正文随便几句。
  mkdirSync(join(root, 'memory', 'people'), { recursive: true });
  writeFileSync(
    join(root, 'memory', 'people', '100000000.md'),
    '<!-- person affinity=2 familiarity=12 first_met=2026-11-01 last_seen=2026-11-10 turns=3 -->\n\n- 2026-11-01 他第一次来\n',
    'utf8',
  )
  writeFileSync(join(root, 'memory', 'people', '999888777.md'), '\n- 2026-11-02 探针号\n', 'utf8')
  const r = doctor({ brainRoot: root })
  const fav = r.people.find((p) => p.qq === '100000000')
  assert.ok(fav, '名单上的人要出现在报告里')
  assert.equal(fav.favoriteRank, 1)
  assert.equal(fav.level !== undefined, true)
  const other = r.people.find((p) => p.qq === '999888777')
  assert.equal(other.favoriteRank, null)
  assert.match(renderDoctor(r), /她记得的人/)
})
