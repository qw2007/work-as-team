import assert from 'node:assert/strict'
import test from 'node:test'

import {
  fit,
  isMerged,
  isStale,
  overlap,
  rank,
  renderAbstention,
  renderInjection,
  renderLastSeen,
  renderStale,
  scoreOf,
  staleOf,
  unknownTopics,
} from '../src/recall.js'
import { parseEntry } from '../src/store.js'

const entry = (date, text, imp) =>
  parseEntry(
    `- ${date} ${text}${imp ? ` <!-- imp=${imp} -->` : ''}`,
    'people.md',
  )

test('总分 = 0.5*imp + 0.3*recency + 0.2*overlap，权重和不超过 1', () => {
  const fresh = entry('2026-10-29', '他喝冰美式，不加糖', 9)
  const score = scoreOf(fresh, { now: Date.parse('2026-10-29T12:00:00+08:00'), query: '冰美式' })
  assert.ok(score > 0.8 && score <= 1.0)

  const noQuery = scoreOf(fresh, { now: Date.parse('2026-10-29T12:00:00+08:00') })
  assert.ok(noQuery < score, '对得上原话的排前面')
})

test('缺日期的老行给中位 recency，不被时间踩到底', () => {
  const undated = entry('', '没写日期的一条', 5)
  const old = entry('2025-01-01', '一年前的一条', 5)
  const now = Date.parse('2026-10-29T12:00:00+08:00')
  assert.ok(scoreOf(undated, { now }) > scoreOf(old, { now }))
})

test('superseded 与 invalid 不参与排序，但也没被删', () => {
  const entries = [
    parseEntry('- 2026-10-20 旧值 <!-- pred=coffee val=拿铁 superseded_by=2026-10-28 -->', 'f'),
    parseEntry('- 2026-10-20 到期 <!-- pred=coffee val=美式 invalid_at=2026-10-28 -->', 'f'),
    parseEntry('- 2026-10-29 现在的值 <!-- pred=coffee val=冰美式 -->', 'f'),
  ]
  const ranked = rank(entries, {})
  assert.equal(ranked.length, 1)
  assert.match(ranked[0].entry.text, /现在的值/)
})

test('装填按整行算，不截半句', () => {
  const ranked = rank(
    [entry('2026-10-29', '第一句话很长很长很长', 9), entry('2026-10-28', '第二句', 5)],
    {},
  )
  const tight = fit(ranked, 10)
  assert.equal(tight.lines.length, 0, '一条都放不下就一条都不放')
  const wide = fit(ranked, 200)
  assert.equal(wide.lines.length, 2)
  assert.ok(wide.lines.every((line) => line.startsWith('- ')))
})

test('last_seen 分档', () => {
  const now = Date.now()
  assert.match(renderLastSeen(now - 60_000), /刚刚/)
  assert.match(renderLastSeen(now - 30 * 60_000), /30 分钟前/)
  assert.match(renderLastSeen(now - 5 * 3600_000), /5 小时前/)
  assert.match(renderLastSeen(now - 3 * 86_400_000), /3 天前/)
  assert.match(renderLastSeen(now - 100 * 86_400_000), /3 个月前/)
  assert.match(renderLastSeen(undefined), /第一次/)
})

test('overlap 认中文双字与英文，空 query 不贡献分', () => {
  assert.equal(overlap('他喝冰美式', ''), 0)
  assert.ok(overlap('他喝冰美式不加糖', '冰美式') > 0.9)
  assert.equal(overlap('他喝冰美式', '拿铁'), 0)
})

test('没记过的主题进 abstention 清单，记过的就不提', () => {
  const entries = [entry('2026-10-27', '他喝冰美式不加糖', 8)]
  const missing = unknownTopics(entries, ['冰美式', '他做后端'])
  assert.deepEqual(missing, ['他做后端'])

  const text = renderInjection({
    who: '100000000',
    personLines: ['- 2026-10-27 他喝冰美式不加糖'],
    factLines: [],
    lastSeenText: '他上次说话是 2 小时前。',
    unknown: missing,
  })
  assert.match(text, /在跟 100000000 说话/)
  assert.match(text, /关于他：/)
  assert.match(text, /他做后端/)
  assert.match(text, /只.*remember/, '写记忆只走工具，不直接改文件')
  assert.match(text, /直接说不知道/)
})

test('过期的条目被单独挑出来，按日期新的在前、带日期出门、有上限', () => {
  const entries = [
    parseEntry('- 2026-10-20 很早的旧值 <!-- pred=a val=x superseded_by=2026-10-21 -->', 'f'),
    parseEntry('- 2026-10-27 看不到图片 <!-- pred=vision val=无 superseded_by=2026-10-28 -->', 'f'),
    parseEntry('- 2026-10-28 能看图了 <!-- pred=vision val=能 -->', 'f'),
    parseEntry('- 2026-10-26 到期的 <!-- pred=b val=y invalid_at=2026-10-27 -->', 'f'),
  ]
  const stale = staleOf(entries)
  assert.equal(stale.length, 3, 'superseded 与 invalid 都算过期的，有效的那个不算')
  assert.match(stale[0].text, /看不到图片/, '日期新的排在前面')

  const lines = renderStale(stale, 240)
  assert.ok(lines.length > 0)
  assert.match(lines[0], /^\- 2026-10-27 看不到图片（旧的，可能已经变了）$/)
  assert.ok(lines.every((line) => /旧的，可能已经变了/.test(line)))
  assert.deepEqual(renderStale(stale, 5), [], '装不下就一条都不放，不截半句')
  assert.deepEqual(staleOf(entries, { limit: 1 }).length, 1, '进门就有上限')
})

test('就地标「（已过时：…）」的老行也算过期 —— 线上就是这么标的', () => {
  const entries = [
    parseEntry('- 2026-10-27 妲霏雨 目前看不到图片。（已过时：2026-10-28 已能看图。）', 'facts.md'),
    parseEntry('- 2026-10-28 妲霏雨 能看图了。', 'facts.md'),
  ]
  assert.equal(isStale(entries[0]), true)
  assert.equal(isStale(entries[1]), false)
  assert.equal(rank(entries, {}).length, 1, '正文里标过时的不再当「现在的事实」排进去')
  assert.match(staleOf(entries)[0].text, /看不到图片/)
})

test('「不知道」分三种：没有记忆 / 记忆过期 / 外面的事不在记忆里', () => {
  const plain = renderAbstention({ unknown: [], hasStale: false, canSearch: false })
  assert.equal(plain.length, 4, '标题 + 三条')
  assert.match(plain[0], /分三种/)
  assert.match(plain[1], /记忆里没有/)
  assert.match(plain[2], /也算①/, '没有过期条目时，第②条并到第①条')
  assert.match(plain[3], /没有联网查的能力/)

  const withStale = renderAbstention({ unknown: ['他做后端'], hasStale: true, canSearch: true })
  assert.match(withStale[2], /必须带时间/)
  assert.match(withStale[3], /web_search/)
  assert.match(withStale[4], /他做后端/)
})

test('完全空记忆也给出「不知道就说不知道」', () => {
  const text = renderInjection({ personLines: [], factLines: [], lastSeenText: '', unknown: [] })
  assert.match(text, /不知道/)
  assert.ok(text.length < 400, `空记忆也要短，实测 ${text.length}`)
})

test('并档的条目不进排序、也不进「旧的」', () => {
  const entries = [
    { raw: 'a', date: '2026-10-27', text: '王谦喝咖啡只喝冰美式。（已并到：memory/people/100000000.md）', fields: {} },
    { raw: 'b', date: '2026-10-28', text: '他喜欢直接给结论。', fields: { imp: 9 } },
  ]
  assert.equal(isMerged(entries[0]), true)
  assert.equal(rank(entries, { now: Date.now() }).length, 1)
  assert.equal(staleOf(entries).length, 0)
})

test('过时与并档不能混：过时的还要能说「那是 X 月的事」', () => {
  const stale = { raw: 'c', date: '2026-10-27', text: '她还看不到图片。（已过时：2026-10-28 已能看图。）', fields: {} }
  assert.equal(isStale(stale), true)
  assert.equal(isMerged(stale), false)
  assert.equal(staleOf([stale]).length, 1)
})
