import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import {
  appendEntry,
  decide,
  isActive,
  normVal,
  parseEntry,
  readEntries,
  setField,
  statusOf,
} from '../src/store.js'

function workdir() {
  return mkdtempSync(join(tmpdir(), 'persona-'))
}

test('老行没有字段块也能读：日期在开头 / 在括号里 / 完全没有', () => {
  const a = parseEntry('- 2026-10-27 王谦喝咖啡只喝冰美式不加糖', 'facts.md')
  assert.equal(a.date, '2026-10-27')
  assert.equal(a.text, '王谦喝咖啡只喝冰美式不加糖')

  const b = parseEntry('- 上次聊到（2026-10-26）他说要改网关', 'people.md')
  assert.equal(b.date, '2026-10-26')
  assert.equal(b.text, '上次聊到（2026-10-26）他说要改网关')

  const c = parseEntry('- 没写完的：记忆回传脚本', 'state.md')
  assert.equal(c.date, '')
  assert.equal(c.text, '没写完的：记忆回传脚本')
})

test('字段块能读出来，带引号的值能还原空格', () => {
  const line =
    '- 2026-10-27 王谦喝咖啡只喝冰美式 <!-- subj=王谦.drink pred=coffee val="冰美式 不加糖" imp=8 src=user -->'
  const entry = parseEntry(line, 'people.md')
  assert.equal(entry.text, '王谦喝咖啡只喝冰美式')
  assert.equal(entry.fields.subj, '王谦.drink')
  assert.equal(entry.fields.pred, 'coffee')
  assert.equal(entry.fields.val, '冰美式 不加糖')
  assert.equal(entry.fields.imp, '8')
})

test('superseded_by 与 invalid_at 只降级不删除', () => {
  const now = '2026-10-29'
  assert.equal(statusOf(parseEntry('- 2026-10-20 旧值 <!-- subj=a.b val=x -->', 'f'), now), 'active')
  assert.equal(
    statusOf(parseEntry('- 2026-10-20 旧值 <!-- subj=a.b val=x superseded_by=2026-10-28 -->', 'f'), now),
    'superseded',
  )
  assert.equal(
    statusOf(parseEntry('- 2026-10-20 到期的 <!-- subj=a.b val=x invalid_at=2026-10-28 -->', 'f'), now),
    'invalid',
  )
  assert.equal(
    statusOf(parseEntry('- 2026-10-20 还没到期的 <!-- subj=a.b val=x invalid_at=2026-11-30 -->', 'f'), now),
    'active',
  )
})

test('decide：同值 NOOP / 异值 CONFLICT / 新键 ADD / 老行按文字去重', () => {
  const file = 'facts.md'
  const entries = [
    parseEntry('- 2026-10-27 咖啡 <!-- subj=王谦.drink pred=coffee val=冰美式 -->', file),
    parseEntry('- 2026-10-27 没写完的：记忆回传脚本', file),
  ]
  const base = (val, subj = '王谦.drink', pred = 'coffee', text = '咖啡') => ({
    date: '2026-10-29',
    text,
    subj,
    pred,
    val,
  })

  assert.equal(decide(entries, base('冰美式')).action, 'NOOP')
  assert.equal(decide(entries, base('冰美式。')).action, 'NOOP', '标点空格不算新值')
  const conflict = decide(entries, base('拿铁'))
  assert.equal(conflict.action, 'CONFLICT')
  assert.equal(conflict.existing.fields.val, '冰美式')
  assert.equal(decide(entries, base('冰美式', '王谦.work', 'job', '他做后端')).action, 'ADD')
  assert.equal(
    decide(entries, base('x', 'a.b', 'c', '没写完的：记忆回传脚本')).action,
    'NOOP',
    '没有结构化字段的老行按文字去重',
  )
})

test('写进去再读回来是同一件事，改字段不动正文', () => {
  const dir = workdir()
  const file = join(dir, 'people', '100000000.md')
  mkdirSync(join(dir, 'people'), { recursive: true })
  writeFileSync(file, '# 100000000\n\n- 2026-10-25 他直接叫我名字\n', 'utf8')

  appendEntry(file, {
    date: '2026-10-27',
    text: '王谦喝咖啡只喝冰美式',
    subj: '王谦.drink',
    pred: 'coffee',
    val: '冰美式 不加糖',
    imp: 8,
    src: 'user',
  })

  const entries = readEntries(file)
  assert.equal(entries.length, 2)
  const coffee = entries[1]
  assert.equal(coffee.fields.val, '冰美式 不加糖')
  assert.equal(isActive(coffee), true)

  assert.equal(setField(file, coffee, 'superseded_by', '2026-10-29 他现在喝热美式了'), true)
  const reread = readEntries(file).at(-1)
  assert.equal(reread.text, '王谦喝咖啡只喝冰美式', '正文不变')
  assert.equal(reread.fields.superseded_by, '2026-10-29 他现在喝热美式了')
  assert.equal(isActive(reread), false)
  assert.match(readFileSync(file, 'utf8'), /他直接叫我名字/, '别的行也没动')
})

test('normVal 抹平全角半角与标点', () => {
  assert.equal(normVal('冰美式，不加糖'), normVal('冰美式 不加糖'))
  assert.equal(normVal('ＩＣＥ'), normVal('ice'))
  assert.notEqual(normVal('冰美式'), normVal('拿铁'))
})
