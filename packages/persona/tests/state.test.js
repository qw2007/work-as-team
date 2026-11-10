import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { DAY } from '../src/affinity.js'
import { applyNote, defaults, readPersona, touch, viewOf, writePersona } from '../src/state.js'

function tempPerson(body = '') {
  const dir = mkdtempSync(join(tmpdir(), 'persona-state-'))
  const file = join(dir, '100000000.md')
  writeFileSync(file, body, 'utf8')
  return file
}

const BODY = ['# 100000000', '', '- 2026-10-27 王谦喝咖啡只喝冰美式不加糖', ''].join('\n')

test('没有 persona 行的老档案 → 全部默认值，且正文照样能读', () => {
  const file = tempPerson(BODY)
  const { fields, present } = readPersona(file)
  assert.equal(present, false)
  assert.equal(fields.affinity, 0)
  assert.equal(fields.pinned, false)
  assert.match(readFileSync(file, 'utf8'), /冰美式/, '读账本不改正文')
})

test('写回只动首行，正文一字不差', () => {
  const file = tempPerson(BODY)
  writePersona(file, { ...defaults(), affinity: -12.5, turns: 7, pinned: true })
  const raw = readFileSync(file, 'utf8')
  assert.ok(raw.startsWith('<!-- persona: '), '账本行在文件最前')
  assert.ok(raw.includes('- 2026-10-27 王谦喝咖啡只喝冰美式不加糖'), '正文保留')
  const { fields } = readPersona(file)
  assert.equal(fields.affinity, -12.5)
  assert.equal(fields.turns, 7)
  assert.equal(fields.pinned, true)
})

test('再写一次不会叠出两行 person', () => {
  const file = tempPerson(BODY)
  writePersona(file, { ...defaults(), affinity: 4 })
  writePersona(file, { ...defaults(), affinity: 9 })
  const raw = readFileSync(file, 'utf8')
  assert.equal(raw.match(/<!-- persona:/g).length, 1)
  assert.equal(readPersona(file).fields.affinity, 9)
})

test('30 天不说话，好感按半衰期掉一半（读的时候算，不改文件）', () => {
  const now = Date.now()
  const file = tempPerson(BODY)
  writePersona(file, {
    ...defaults(now - 30 * DAY),
    affinity: 20,
    mood: 20,
    moodTs: now - 30 * DAY,
    lastSeen: now - 30 * DAY,
    firstMet: now - 30 * DAY,
  })
  const view = viewOf(readPersona(file, now).fields, now)
  assert.ok(Math.abs(view.affinity - 10) < 0.5, `期望约 10，实测 ${view.affinity}`)
})

test('单次增量有正负不对称的硬顶：正 3、负 5', () => {
  const now = Date.now()
  const up = tempPerson(BODY)
  assert.equal(applyNote({ file: up, delta: 9, at: now }).applied, 3)
  const down = tempPerson(BODY)
  // 无历史时 mood=0，阻尼为 1，所以直接就是硬顶
  assert.equal(applyNote({ file: down, delta: -9, at: now }).applied, -5)
})

test('日累计到 ±15 就不再变（防驯化）', () => {
  const now = Date.now()
  const file = tempPerson(BODY)
  const results = []
  for (let i = 0; i < 8; i += 1) results.push(applyNote({ file, delta: 3, at: now }).applied)
  const total = results.reduce((a, b) => a + b, 0)
  assert.equal(Math.round(total), 15)
  assert.deepEqual(results.slice(5), [0, 0, 0], '封顶之后再记不涨')
})

test('好感高时同一件坏事掉得少（缓冲与绝对值正相关）', () => {
  const now = Date.now()
  const warm = tempPerson(BODY)
  writePersona(warm, { ...defaults(now), affinity: 90, mood: 90, moodTs: now, lastSeen: now })
  const cold = tempPerson(BODY)
  writePersona(cold, { ...defaults(now), affinity: 30, mood: 30, moodTs: now, lastSeen: now })
  const a = Math.abs(applyNote({ file: warm, delta: -5, at: now }).applied)
  const b = Math.abs(applyNote({ file: cold, delta: -5, at: now }).applied)
  assert.ok(a < b, `好感 90 应掉得比 30 少：${a} vs ${b}`)
})

test('touch 只更新上次说话与次数，不动分数', () => {
  const now = Date.now()
  const file = tempPerson(BODY)
  writePersona(file, { ...defaults(now - DAY), affinity: 12, turns: 3 })
  touch(file, now)
  const { fields } = readPersona(file, now)
  assert.equal(fields.affinity, 12, '分数不变')
  assert.equal(fields.turns, 4)
  assert.ok(Math.abs(fields.lastSeen - now) < 1000)
})

test('熟悉度随天数涨、等级跟着升，但没有互动会压一级', () => {
  const now = Date.now()
  const file = tempPerson(BODY)
  const base = { ...defaults(now - 40 * DAY), positiveWeight: 25, firstMet: now - 40 * DAY, lastSeen: now }
  writePersona(file, base)
  const active = viewOf(readPersona(file, now).fields, now)
  writePersona(file, { ...base, lastSeen: now - 20 * DAY })
  const cold = viewOf(readPersona(file, now).fields, now)
  assert.ok(active.familiarity > 25, '有认识时长的加成')
  assert.ok(active.level > cold.level, `活跃应比长期不联系高一级：${active.level} vs ${cold.level}`)
})
