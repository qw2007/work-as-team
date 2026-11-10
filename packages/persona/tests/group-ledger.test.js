// D 批（群聊好感）：结算落到「发言人」的档案上，且单次增量另有一个更紧的上限。
//
// 这两条都不是新功能，是「同一个 +3 在群里等于三倍权重」的修正：
// 群里人多话多，一句话的信息量远小于私聊。

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { fileFor, noteAffinity, touchPerson } from '../src/ledger.js'
import { ensurePersonFile, readPersona } from '../src/state.js'

function workspace() {
  const root = mkdtempSync(join(tmpdir(), 'dsh-group-'))
  mkdirSync(join(root, 'memory', 'people'), { recursive: true })
  return root
}

function withFrom(from, fn) {
  const prev = process.env.BOT_FROM
  if (from === undefined) delete process.env.BOT_FROM
  else process.env.BOT_FROM = from
  try {
    return fn()
  } finally {
    if (prev === undefined) delete process.env.BOT_FROM
    else process.env.BOT_FROM = prev
  }
}

test('fileFor：群聊按发言人取档案，私聊/主动消息不吃 BOT_FROM', () => {
  const root = workspace()
  withFrom('555000111', () => {
    assert.equal(fileFor('group:123456', root), join(root, 'memory', 'people', '555000111.md'))
    // 最关键的一条：外部变量不许把私聊的记忆写到别人档案上
    assert.equal(fileFor('private:100000000', root), join(root, 'memory', 'people', '100000000.md'))
    assert.equal(fileFor('proactive:100000000', root), join(root, 'memory', 'people', '100000000.md'))
  })
  // 没有 / 不合法的 BOT_FROM 时退回群号（那份档案一般不存在 ⇒ 结算自然落空）
  withFrom(undefined, () => {
    assert.equal(fileFor('group:123456', root), join(root, 'memory', 'people', '123456.md'))
  })
  withFrom('abc', () => {
    assert.equal(fileFor('group:123456', root), join(root, 'memory', 'people', '123456.md'))
  })
})

test('noteAffinity：群聊单次增量被 group.maxDelta 压到 2', () => {
  const root = workspace()
  const file = join(root, 'memory', 'people', '555000111.md')
  ensurePersonFile(file, Date.now(), true)
  withFrom('555000111', () => {
    // 私聊同类事件的上限是 caps.posMax = 3，群里更紧：2
    const r = noteAffinity({ chat: 'group:123456', delta: 5, reason: '群里帮了大忙', root })
    assert.ok(r, '有档案就该结算')
    assert.equal(r.applied, 2)
  })
})

test('noteAffinity：私聊仍按 caps.posMax（BOT_FROM 有值也不降档）', () => {
  const root = workspace()
  const file = join(root, 'memory', 'people', '100000000.md')
  ensurePersonFile(file, Date.now(), true)
  withFrom('555000111', () => {
    const r = noteAffinity({ chat: 'private:100000000', delta: 5, root })
    assert.ok(r)
    assert.equal(r.applied, 3)
  })
})

test('noteAffinity：群聊但发言人没有档案 ⇒ 不结算、不建档', () => {
  const root = workspace()
  withFrom('555000111', () => {
    assert.equal(noteAffinity({ chat: 'group:123456', delta: 2, root }), null)
  })
  withFrom(undefined, () => {
    // 退回群号，群号档案同样不存在
    assert.equal(noteAffinity({ chat: 'group:123456', delta: 2, root }), null)
  })
})

test('noteAffinity：pack.json 里的 group.maxDelta 能改严（1）', () => {
  const root = workspace()
  const file = join(root, 'memory', 'people', '555000111.md')
  ensurePersonFile(file, Date.now(), true)
  mkdirSync(join(root, 'persona'), { recursive: true })
  writeFileSync(
    join(root, 'persona', 'pack.json'),
    JSON.stringify({ group: { maxDelta: 1 } }),
    'utf8',
  )
  withFrom('555000111', () => {
    assert.equal(noteAffinity({ chat: 'group:123456', delta: 4, root }).applied, 1)
  })
})

test('touchPerson：群聊更新的是发言人的 last_seen，不动群号', () => {
  const root = workspace()
  const file = join(root, 'memory', 'people', '555000111.md')
  ensurePersonFile(file, Date.now() - 3 * 86400000, true)
  const before = readPersona(file, Date.now()).fields
  withFrom('555000111', () => {
    touchPerson({ chat: 'group:123456', root })
  })
  const after = readPersona(file, Date.now()).fields
  assert.equal(after.turns, (before.turns ?? 0) + 1)
  assert.ok(after.lastSeen > (before.lastSeen ?? 0))
  // 群号那份不该被造出来
  assert.throws(() => readFileSync(join(root, 'memory', 'people', '123456.md'), 'utf8'))
})
