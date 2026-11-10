// 换窗：标记与要点落盘。这里测的是「协议」而不是「换成功」——
// 真正换会话发生在 server.mjs 写回前那一步，插件无权也不该有权单方面换。

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, existsSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import {
  CARRY_MAX_CHARS,
  MARKER_TTL_MS,
  clearMarker,
  insertCarryLine,
  markerNameOf,
  markerPathOf,
  readMarker,
  requestRotate,
} from '../src/rotate.js'
import { makeRotateTool } from '../src/rotate.js'

function sandbox() {
  const dir = mkdtempSync(join(tmpdir(), 'rotate-'))
  const memory = join(dir, 'memory')
  mkdirSync(memory, { recursive: true })
  return memory
}

test('chat key 变成安全文件名（冒号不能进文件名）', () => {
  assert.equal(markerNameOf('private:100000000'), '.rotate-private_100000000')
  assert.equal(markerNameOf('group:123456'), '.rotate-group_123456')
  assert.equal(markerNameOf(''), '.rotate-unknown')
})

test('今天已经有 ## 日期段：要点插在段首', () => {
  const before = '## 2026-10-31\n- 旧的一条\n\n## 没做完的\n- 等备份\n'
  const out = insertCarryLine(before, { today: '2026-10-31', carry: '在调权限收口' })
  const lines = out.split('\n')
  assert.equal(lines[0], '## 2026-10-31')
  assert.equal(lines[1], '- 2026-10-31 换窗前记下：在调权限收口')
  assert.equal(lines[2], '- 旧的一条')
})

test('今天没有段：新起一段（不塞进「没做完的」里）', () => {
  const before = '## 没做完的\n- 等备份\n'
  const out = insertCarryLine(before, { today: '2026-11-01', carry: '要换窗' })
  const lines = out.split('\n')
  assert.ok(lines.includes('## 2026-11-01'))
  const idx = lines.indexOf('## 2026-11-01')
  assert.equal(lines[idx + 1], '- 2026-11-01 换窗前记下：要换窗')
})

test('要点空着就拒绝，state.md 与标记都不动', () => {
  const memory = sandbox()
  const state = join(memory, 'state.md')
  writeFileSync(state, '## 2026-10-31\n- 原样\n', 'utf8')
  const r = requestRotate({ memoryDir: memory, chat: 'private:1', carry: '   ' })
  assert.equal(r.ok, false)
  assert.match(r.message, /必填/)
  assert.equal(readFileSync(state, 'utf8'), '## 2026-10-31\n- 原样\n')
  assert.equal(existsSync(markerPathOf(memory, 'private:1')), false)
})

test('要点太长就拒绝（不静默截断）', () => {
  const memory = sandbox()
  const r = requestRotate({ memoryDir: memory, chat: 'private:1', carry: 'x'.repeat(CARRY_MAX_CHARS + 1) })
  assert.equal(r.ok, false)
  assert.match(r.message, /太长/)
  assert.equal(existsSync(join(memory, 'state.md')), false)
})

test('正常路径：state.md 多一行，标记带 reason 与时间戳', () => {
  const memory = sandbox()
  writeFileSync(join(memory, 'state.md'), '## 没做完的\n- 等备份\n', 'utf8')
  const at = Date.parse('2026-10-31T10:00:00+08:00')
  const r = requestRotate({ memoryDir: memory, chat: 'private:100000000', carry: '在给他修记忆', reason: '这段聊太长了', at })
  assert.equal(r.ok, true)
  assert.match(readFileSync(join(memory, 'state.md'), 'utf8'), /换窗前记下：在给他修记忆/)

  const marker = readMarker(memory, 'private:100000000', { now: at + 1000 })
  assert.equal(marker.present, true)
  assert.equal(marker.stale, false)
  assert.equal(marker.data.reason, '这段聊太长了')
  assert.equal(marker.data.at, at)
})

test('标记过期（server 侧没接住）判 stale，坏 JSON 也当过期', () => {
  const memory = sandbox()
  const file = markerPathOf(memory, 'private:1')
  writeFileSync(file, JSON.stringify({ chat: 'private:1', at: 1000 }), 'utf8')
  assert.equal(readMarker(memory, 'private:1', { now: 1000 + MARKER_TTL_MS + 1 }).stale, true)
  writeFileSync(file, '{半截', 'utf8')
  assert.deepEqual(
    { present: readMarker(memory, 'private:1').present, stale: readMarker(memory, 'private:1').stale },
    { present: true, stale: true },
  )
})

test('clearMarker 清掉，再读就没有了', () => {
  const memory = sandbox()
  requestRotate({ memoryDir: memory, chat: 'private:1', carry: '要点' })
  assert.equal(readMarker(memory, 'private:1').present, true)
  assert.equal(clearMarker(memory, 'private:1'), true)
  assert.equal(readMarker(memory, 'private:1').present, false)
})

test('工具从 BOT_CHAT 取 chat，返回给模型的话里说明「下一轮」才换', async () => {
  const memory = sandbox()
  const tool = makeRotateTool({ memoryDir: memory })
  assert.deepEqual(tool.parameters.required, ['carry'])
  const prev = process.env.BOT_CHAT
  process.env.BOT_CHAT = 'private:100000000'
  try {
    const said = await tool.execute({ carry: '在测换窗', reason: '测试' })
    assert.match(said, /下一句就是新的一段/)
  } finally {
    if (prev === undefined) delete process.env.BOT_CHAT
    else process.env.BOT_CHAT = prev
  }
  assert.equal(readMarker(memory, 'private:100000000').present, true)
})
