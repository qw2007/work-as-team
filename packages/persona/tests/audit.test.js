import { test } from 'node:test'
import assert from 'node:assert/strict'
import { audit, keywords } from '../scripts/audit.mjs'
import { parseEntry } from '../src/store.js'

const line = (text) => parseEntry(`- ${text}`, 'facts.md')

test('关键词取中文双字与英文 token，常见虚词不算', () => {
  const words = keywords('2026-10-27 王谦喝咖啡只喝冰美式，不加糖。BOT_CHAT')
  assert.ok(words.has('咖啡'))
  assert.ok(words.has('冰美'))
  assert.ok(words.has('bot_chat'))
  assert.ok(!words.has('我们'))
})

test('带冒号的常设行不算「无日期」，真缺日期的才算', () => {
  const report = audit([
    line('称呼：直接叫「你」。'),
    line('群聊里只读（能不能动手看 BOT_OPERATOR_GROUPS）。'),
  ])
  assert.equal(report.noDate.length, 1)
  assert.match(report.noDate[0].text, /群聊里只读/)
})

test('日期写在正文里（行首没写）走 1b，不算彻底无日期', () => {
  const report = audit([line('2026-10-28/29 他习惯先拿图试边界。')])
  assert.equal(report.noDate.length, 0)
  assert.equal(report.inlineDate.length, 1)
})

test('日期写了两次能被认出来', () => {
  const report = audit([line('2026-10-30 2026-10-30 权限收口：只能写 memory。')])
  assert.equal(report.doubledDate.length, 1)
})

test('「已过时」既认字段也认正文里的旧写法', () => {
  const report = audit([
    line('2026-10-27 看不到图片。（已过时：2026-10-28 已能看图。）'),
    line('2026-10-27 旧的 <!-- pred=vision val=none superseded_by=2026-10-28 -->'),
    line('2026-10-27 这条是好的。'),
  ])
  assert.equal(report.marked.length, 2)
  assert.equal(report.marked.find((item) => item.status === 'superseded').entry.date, '2026-10-27')
})

test('同一件事写了两遍会被配对，不相干的不会', () => {
  const report = audit([
    line('2026-10-27 王谦喝咖啡只喝冰美式，不加糖。'),
    line('2026-10-27 喝的：咖啡只喝冰美式，不加糖。'),
    line('2026-10-28 门禁是流水线每阶段跑的真命令检查。'),
  ])
  const pair = report.similar.find(
    (item) => /咖啡/.test(item.a.text) && /咖啡/.test(item.b.text),
  )
  assert.ok(pair, '两句讲咖啡的应该配上')
  assert.equal(pair.score > 0.34, true)
})

test('陈旧未提只挑又老又没写重要度的', () => {
  const report = audit(
    [
      line('2026-01-01 很早的一条。'),
      line('2026-01-01 很早但重要 <!-- imp=8 -->'),
      line('2026-10-29 昨天的一条。'),
    ],
    { now: '2026-10-30', staleDays: 90 },
  )
  assert.equal(report.stale.length, 1)
  assert.match(report.stale[0].entry.text, /很早的一条/)
})

test('并档的条目不当重复候选，也不进「带已过时」清单', () => {
  const report = audit([
    line('2026-10-27 王谦喝咖啡只喝冰美式不加糖。'),
    line('2026-10-27 咖啡只喝冰美式，不加糖。（已并到：memory/people/100000000.md）'),
  ])
  assert.equal(report.similar.length, 0, '并档那条只剩指针，不该再配出重复')
  assert.equal(report.marked.length, 0, '「已并到」不是「已过时」')
})
