import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import {
  ALIAS_MAX,
  addAlias,
  aliasFileOf,
  aliasesFor,
  matchesAlias,
  parseAliasLine,
  readAliases,
  removeAlias,
  saveAlias,
} from '../src/aliases.js'

function withMemory(lines = []) {
  const dir = mkdtempSync(join(tmpdir(), 'alias-'))
  if (lines.length) writeFileSync(aliasFileOf(dir), `${lines.join('\n')}\n`, 'utf8')
  return dir
}

test('行格式：qq + 多个叫法 + 元信息', () => {
  const one = parseAliasLine('- 100000000 老张、张哥（群昵称，2026-10-31）')
  assert.equal(one.qq, '100000000')
  assert.deepEqual(one.aliases, ['老张', '张哥'])
  assert.equal(one.source, '群昵称')
  assert.equal(one.at, '2026-10-31')
  assert.equal(parseAliasLine('# 叫法'), null)
  assert.equal(parseAliasLine('- 100000000'), null)
})

test('addAlias：同一个人追加，不新建第二行', () => {
  const dir = withMemory()
  const a = addAlias({ memoryDir: dir, qq: '100000000', alias: '老张', source: '群昵称', at: '2026-10-31' })
  assert.equal(a.ok, true)
  assert.deepEqual(a.aliases, ['老张'])
  const saved = saveAlias({ memoryDir: dir, qq: '100000000', alias: '老张', source: '群昵称', at: '2026-10-31' })
  assert.equal(saved.ok, true)
  const b = saveAlias({ memoryDir: dir, qq: '100000000', alias: '张哥', source: '群昵称', at: '2026-10-31' })
  assert.equal(b.ok, true)
  const text = readFileSync(aliasFileOf(dir), 'utf8')
  assert.equal(text.trim().split('\n').filter((l) => l.startsWith('- ')).length, 1)
  assert.deepEqual(aliasesFor(dir, '100000000'), ['老张', '张哥'])
})

test('addAlias：已有的叫法不重复记，也不报错', () => {
  const dir = withMemory()
  saveAlias({ memoryDir: dir, qq: '100000000', alias: '老张' })
  const again = saveAlias({ memoryDir: dir, qq: '100000000', alias: '老张' })
  assert.equal(again.ok, true)
  assert.equal(again.already, true)
  assert.equal(aliasesFor(dir, '100000000').length, 1)
})

test('addAlias：空、过长、带标点、qq 不对都拒绝', () => {
  const dir = withMemory()
  assert.equal(addAlias({ memoryDir: dir, qq: '100000000', alias: '' }).ok, false)
  assert.equal(addAlias({ memoryDir: dir, qq: '100000000', alias: '一二三四五六七八九十一二三' }).ok, false)
  assert.equal(addAlias({ memoryDir: dir, qq: '100000000', alias: '老 张' }).ok, false)
  assert.equal(addAlias({ memoryDir: dir, qq: 'abc', alias: '老张' }).ok, false)
})

test('addAlias：一个人最多 ALIAS_MAX 个', () => {
  const dir = withMemory()
  for (let i = 0; i < ALIAS_MAX; i += 1) {
    assert.equal(saveAlias({ memoryDir: dir, qq: '100000000', alias: `叫法${i}` }).ok, true)
  }
  const over = saveAlias({ memoryDir: dir, qq: '100000000', alias: '多出来的' })
  assert.equal(over.ok, false)
  assert.match(over.message, new RegExp(String(ALIAS_MAX)))
})

test('removeAlias：删一个留其余，删到最后一个整行消失', () => {
  const dir = withMemory()
  saveAlias({ memoryDir: dir, qq: '100000000', alias: '老张' })
  saveAlias({ memoryDir: dir, qq: '100000000', alias: '张哥' })
  const one = removeAlias({ memoryDir: dir, qq: '100000000', alias: '老张' })
  assert.equal(one.ok, true)
  assert.deepEqual(one.remaining, ['张哥'])
  assert.deepEqual(aliasesFor(dir, '100000000'), ['张哥'])
  const last = removeAlias({ memoryDir: dir, qq: '100000000', alias: '张哥' })
  assert.equal(last.ok, true)
  assert.deepEqual(last.remaining, [])
  assert.deepEqual(readAliases(dir), {})
})

test('removeAlias：没记过的叫法不假装删掉', () => {
  const dir = withMemory()
  saveAlias({ memoryDir: dir, qq: '100000000', alias: '老张' })
  const miss = removeAlias({ memoryDir: dir, qq: '100000000', alias: '老王' })
  assert.equal(miss.ok, false)
  assert.deepEqual(aliasesFor(dir, '100000000'), ['老张'])
})

test('matchesAlias：返回命中数组，只认开头、@ 后、标点后的完整叫法', () => {
  const aliases = ['老张', '张哥']
  assert.deepEqual(matchesAlias('老张你在吗', aliases), ['老张'])
  assert.deepEqual(matchesAlias('@老张 看看这个', aliases), ['老张'])
  assert.deepEqual(matchesAlias('在吗，老张', aliases), ['老张'])
  assert.deepEqual(matchesAlias('@张哥 这个怎么弄', aliases), ['张哥'])
  // 一句话里叫到两个人：两个都要回去（宿主才知道该提醒谁）
  assert.deepEqual(matchesAlias('@老张 @张哥 出来一下', aliases), ['老张', '张哥'])
  assert.deepEqual(matchesAlias('张哥呢', aliases), ['张哥'])
  // 但「同时叫到两个」不保证每句都成立：「找你」的「找」不在 AFTER_OK 里，
  // 这一句里只有真正落在边界上的「老张」算数（宁可漏叫一次，别把整群刷醒）。
  assert.deepEqual(matchesAlias('老张，张哥找你', aliases), ['老张'])
  // 「也在」的「也」同样不在表里 —— 所以举例别举这句，它真的不命中。
  assert.deepEqual(matchesAlias('张哥也在', aliases), [])
  // 子串不算：群里含「老」「张」的句子不许把她叫醒
  assert.deepEqual(matchesAlias('这个东西老了', aliases), [])
  assert.deepEqual(matchesAlias('我姓张', aliases), [])
  assert.deepEqual(matchesAlias('老张飞起来了', aliases), [])
  assert.deepEqual(matchesAlias('', aliases), [])
})

test('matchesAlias：坏输入一律回空数组，不抛', () => {
  assert.deepEqual(matchesAlias(undefined, ['老张']), [])
  assert.deepEqual(matchesAlias(null, ['老张']), [])
  assert.deepEqual(matchesAlias(42, ['老张']), [])
  assert.deepEqual(matchesAlias('老张', null), [])
  assert.deepEqual(matchesAlias('老张', '老张'), [])
  assert.deepEqual(matchesAlias('老张', ['', null, undefined, '  ']), [])
  assert.deepEqual(matchesAlias('老张', ['老张', '老张']), ['老张'])
})

test('readAliases：给宿主的契约 —— 文件不存在回 {}，坏行跳过，不抛', () => {
  const dir = withMemory()
  assert.deepEqual(readAliases(dir), {})
  assert.deepEqual(aliasesFor(dir, '100000000'), [])
  // 坏行不炸，好行照旧出来
  writeFileSync(aliasFileOf(dir), '# 叫法\n- 这不是一行\n- 100000000 老张、张哥（群昵称，2026-10-31）\n', 'utf8')
  assert.deepEqual(readAliases(dir), { 100000000: ['老张', '张哥'] })
})

test('alias 工具：从 BOT_CHAT 取人，写进 memory/aliases.md', async () => {
  const { makeAliasTool } = await import('../src/index.js')
  const dir = mkdtempSync(join(tmpdir(), 'alias-tool-'))
  mkdirSync(join(dir, 'memory'), { recursive: true })
  const tool = makeAliasTool({ root: join(dir, 'memory') })
  const saved = process.env.BOT_CHAT
  process.env.BOT_CHAT = 'private:100000000'
  try {
    const out = await tool.execute({ name: '老张', source: '群昵称' })
    assert.equal(out.action, 'ADDED')
    assert.deepEqual(aliasesFor(join(dir, 'memory'), '100000000'), ['老张'])
    const gone = await tool.execute({ op: 'forget', name: '老张' })
    assert.equal(gone.action, 'REMOVED')
    assert.deepEqual(aliasesFor(join(dir, 'memory'), '100000000'), [])
  } finally {
    if (saved === undefined) delete process.env.BOT_CHAT
    else process.env.BOT_CHAT = saved
  }
})
