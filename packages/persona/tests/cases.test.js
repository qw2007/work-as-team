// P8 裁判层分级：AI 只能往 appraisal.learned.md 追加案例，动不了 appraisal.md。
// 验收（设计文档 §11.9 P8）：一天最多 3 条、进不了 appraisal.md、删 learned 回到基线。

import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { appendCase, countToday, parseCase, readCases, renderCases, CASE_LIMIT_PER_DAY } from '../src/cases.js'
import { apply, buildInjection, makeLearnCaseTool } from '../src/index.js'

// 平台目录：memory/ 的兄弟
function fixture() {
  const root = mkdtempSync(join(tmpdir(), 'persona-cases-'))
  mkdirSync(join(root, 'memory', 'people'), { recursive: true })
  mkdirSync(join(root, 'persona'), { recursive: true })
  writeFileSync(
    join(root, 'memory', 'people', '100000000.md'),
    '<!-- persona: affinity=60 mood=60 mood_ts=2026-10-30T00:00:00.000Z last_seen=2026-10-30T00:00:00.000Z first_met=2026-10-20T00:00:00.000Z positive_weight=40 turns=5 day=2026-10-30 day_sum=0 pinned=false -->\n- 2026-10-27 他喝咖啡只喝冰美式\n',
    'utf8',
  )
  writeFileSync(join(root, 'memory', 'facts.md'), '- 2026-10-29 机器 4 核\n', 'utf8')
  writeFileSync(join(root, 'persona', 'appraisal.md'), '# 什么算数\n- 记得你说过的事 +2\n', 'utf8')
  return { root, personaDir: join(root, 'persona'), memory: join(root, 'memory') }
}

test('parseCase：一行一条，日期 + 分值 + 事件 + 依据', () => {
  assert.deepEqual(parseCase('- 2026-10-30 +2 他花十分钟讲清楚为什么 | 依据：他在教我'), {
    date: '2026-10-30',
    delta: 2,
    text: '他花十分钟讲清楚为什么 | 依据：他在教我',
  })
  assert.equal(parseCase('- 2026-10-30 -3 拿这个踩人').delta, -3)
  assert.equal(parseCase('# 标题不算条目'), null)
  assert.equal(parseCase('- 没有日期的行'), null)
})

test('追加一条：写进 learned，日期与分值都对，文本是开头不是空文件', () => {
  const { memory } = fixture()
  const r = appendCase({ memoryDir: memory, delta: 2, event: '他花十分钟解释为什么不该让模型改文件', reason: '他在教', at: Date.parse('2026-10-30T02:00:00+08:00') })
  assert.equal(r.ok, true)
  assert.equal(r.count, 1)
  const text = readFileSync(join(memory, 'appraisal.learned.md'), 'utf8')
  assert.match(text, /^# 她学到的裁判案例/)
  assert.match(text, /- 2026-10-30 \+2 他花十分钟解释为什么不该让模型改文件 \| 依据：他在教/)
  assert.deepEqual(readCases(memory).map((c) => [c.date, c.delta]), [['2026-10-30', 2]])
})

test(`同一天到第 ${CASE_LIMIT_PER_DAY} 条就拒，文件不再变`, () => {
  const { memory } = fixture()
  const at = Date.parse('2026-10-30T10:00:00+08:00')
  for (let i = 1; i <= CASE_LIMIT_PER_DAY; i += 1) {
    assert.equal(appendCase({ memoryDir: memory, delta: 1, event: `第 ${i} 件事`, at }).ok, true)
  }
  const before = readFileSync(join(memory, 'appraisal.learned.md'), 'utf8')
  const refused = appendCase({ memoryDir: memory, delta: 1, event: '第 4 件事', at })
  assert.equal(refused.ok, false)
  assert.match(refused.message, /上限|上限了/)
  assert.equal(readFileSync(join(memory, 'appraisal.learned.md'), 'utf8'), before)
  assert.equal(countToday(readCases(memory), '2026-10-30'), CASE_LIMIT_PER_DAY)
  // 第二天重新有额度
  assert.equal(appendCase({ memoryDir: memory, delta: 1, event: '第二天的事', at: Date.parse('2026-10-31T10:00:00+08:00') }).ok, true)
})

test('分值非法 / 事件为空：拒绝但不抛（拒绝是正常结果）', () => {
  const { memory } = fixture()
  for (const delta of [9, -9, 1.5, 'x', NaN]) {
    const r = appendCase({ memoryDir: memory, delta, event: '某件事', at: Date.now() })
    assert.equal(r.ok, false, `delta=${delta} 该被拒`)
  }
  assert.equal(appendCase({ memoryDir: memory, delta: 1, event: '   ', at: Date.now() }).ok, false)
  assert.equal(existsSync(join(memory, 'appraisal.learned.md')), false, '被拒时不许留下空文件')
})

test('人定的 appraisal.md 一个字都不动（P8 的核心边界）', () => {
  const { root, memory } = fixture()
  const before = readFileSync(join(root, 'persona', 'appraisal.md'), 'utf8')
  appendCase({ memoryDir: memory, delta: -4, event: '拿这个踩人', at: Date.now() })
  assert.equal(readFileSync(join(root, 'persona', 'appraisal.md'), 'utf8'), before)
})

test('renderCases：从新的往前取，装不下就一条都不放', () => {
  assert.deepEqual(renderCases([], 300), [])
  const cases = [
    { date: '2026-10-28', delta: 2, text: '他帮了忙' },
    { date: '2026-10-29', delta: -3, text: '拿这个踩人' },
  ]
  const lines = renderCases(cases, 300)
  assert.equal(lines[0], '[案例] 你自己记下的（不是人定的规矩）：')
  assert.deepEqual(lines.slice(1), ['- 2026-10-28 +2 他帮了忙', '- 2026-10-29 -3 拿这个踩人'])
  // 只够放一条时，留的是新的那条
  assert.deepEqual(renderCases(cases, 30).slice(1), ['- 2026-10-29 -3 拿这个踩人'])
  assert.deepEqual(renderCases(cases, 5), [])
})

test('注入里出现 [案例]（与 [感觉] 并存），删掉 learned 就回到基线', () => {
  const { root, memory } = fixture()
  const saved = { chat: process.env.BOT_CHAT, text: process.env.BOT_TEXT }
  process.env.BOT_CHAT = 'private:100000000'
  process.env.BOT_TEXT = ''
  try {
    assert.doesNotMatch(buildInjection({ root: memory }), /\[案例\]/, '还没有案例时不该有这一段')
    appendCase({ memoryDir: memory, delta: 2, event: '他花十分钟解释为什么不该让模型改文件', at: Date.now() })
    const withCase = buildInjection({ root: memory })
    assert.match(withCase, /\[案例\] 你自己记下的/)
    assert.match(withCase, /他花十分钟解释为什么不该让模型改文件/)
    assert.match(withCase, /\[感觉\]/, '案例不许把感觉段挤掉')
    // 删掉 = 回到只用 appraisal.md 的基线
    rmSync(join(memory, 'appraisal.learned.md'))
    assert.doesNotMatch(buildInjection({ root: memory }), /\[案例\]/)
    assert.match(readFileSync(join(root, 'persona', 'appraisal.md'), 'utf8'), /记得你说过的事/)
  } finally {
    if (saved.chat === undefined) delete process.env.BOT_CHAT; else process.env.BOT_CHAT = saved.chat
    if (saved.text === undefined) delete process.env.BOT_TEXT; else process.env.BOT_TEXT = saved.text
  }
})

test('learn_case 工具：走通一次，且注册进 apply 的工具表', async () => {
  const { root, memory } = fixture()
  const tool = makeLearnCaseTool({ root: memory })
  const value = await tool.execute({ delta: 3, event: '他记得我上次说的口味', reason: '这是真的记得' })
  assert.equal(value.ok, true)
  assert.equal(value.count, 1)
  assert.match(value.message, /今天第 1\/3 条/)
  assert.match(readFileSync(join(memory, 'appraisal.learned.md'), 'utf8'), /\+3 他记得我上次说的口味/)

  const registered = []
  apply(
    { systemPrompt: { section: () => {} }, tools: { register: (t) => registered.push(t.name), get: () => undefined } },
    { root: join(root, 'memory') },
  )
  assert.deepEqual(registered, ['remember', 'recall', 'supersede', 'learn_case', 'forget', 'promise', 'rotate_session', 'alias'])
})
