import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import test from 'node:test'

import { addPromise, brainUrlOf, promiseChatOf, makePromiseTool } from '../src/promise.js'

// 真的起一个 HTTP 服务，而不是打桩 fetch：这一层的错误全在「约定」上
// （状态码含义、字段名、body 形状），打桩会把约定本身也桩掉。
async function withBrain(handler, fn) {
  const seen = []
  const server = createServer((req, res) => {
    let raw = ''
    req.on('data', (c) => {
      raw += c
    })
    req.on('end', () => {
      let body = null
      try {
        body = JSON.parse(raw)
      } catch {
        body = raw
      }
      seen.push({ url: req.url, method: req.method, body })
      const { status, payload } = handler({ url: req.url, body })
      res.writeHead(status, { 'content-type': 'application/json' })
      res.end(JSON.stringify(payload))
    })
  })
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  try {
    return await fn({ url: `http://127.0.0.1:${port}`, seen })
  } finally {
    await new Promise((resolve) => server.close(resolve))
  }
}

test('chat key 归一：private:/proactive: 去掉前缀，group: 保留', () => {
  assert.equal(promiseChatOf('private:100000000'), '100000000')
  assert.equal(promiseChatOf('proactive:100000000'), '100000000')
  assert.equal(promiseChatOf('100000000'), '100000000')
  assert.equal(promiseChatOf('group:123456'), 'group:123456')
  assert.equal(promiseChatOf(''), '')
})

test('brainUrlOf：config 优先，其次 BRAIN_URL，最后 BRAIN_PORT 拼 127.0.0.1', () => {
  const before = { url: process.env.BRAIN_URL, port: process.env.BRAIN_PORT }
  try {
    delete process.env.BRAIN_URL
    delete process.env.BRAIN_PORT
    assert.equal(brainUrlOf({}), 'http://127.0.0.1:8080')
    assert.equal(brainUrlOf({ brainUrl: 'http://x:9/' }), 'http://x:9')
    process.env.BRAIN_URL = 'http://env:7'
    assert.equal(brainUrlOf({}), 'http://env:7')
    delete process.env.BRAIN_URL
    process.env.BRAIN_PORT = '9099'
    assert.equal(brainUrlOf({}), 'http://127.0.0.1:9099')
  } finally {
    if (before.url === undefined) delete process.env.BRAIN_URL
    else process.env.BRAIN_URL = before.url
    if (before.port === undefined) delete process.env.BRAIN_PORT
    else process.env.BRAIN_PORT = before.port
  }
})

test('201 = 新记一条，body 是账本的字段名（不带私有前缀）', async () => {
  await withBrain(
    () => ({ status: 201, payload: { ok: true, dup: false, row: { id: 'ab12cd34', matter: '那个报错最后修好了吗' } } }),
    async ({ url, seen }) => {
      const r = await addPromise({ chat: 'private:100000000', matter: '那个报错最后修好了吗', config: { brainUrl: url } })
      assert.equal(r.ok, true)
      assert.equal(r.dup, false)
      assert.match(r.message, /记下了/)
      assert.equal(seen[0].url, '/promise-add')
      assert.deepEqual(seen[0].body, { chat: '100000000', matter: '那个报错最后修好了吗', kind: 'promise' })
    },
  )
})

test('200 = 去重命中，不当成错误（同一件事只记一条是 brain 的规矩）', async () => {
  await withBrain(
    () => ({ status: 200, payload: { ok: true, dup: true, row: { id: 'ab12cd34' } } }),
    async ({ url }) => {
      const r = await addPromise({ chat: '100000000', matter: '那批图跑完了吗', config: { brainUrl: url } })
      assert.equal(r.ok, true)
      assert.equal(r.dup, true)
      assert.match(r.message, /已经有了/)
    },
  )
})

test('brain 拒绝时把原因原样带回来，不抛', async () => {
  await withBrain(
    () => ({ status: 400, payload: { ok: false, detail: '今天已经记了 3 条，上限 3' } }),
    async ({ url }) => {
      const r = await addPromise({ chat: '100000000', matter: 'x', config: { brainUrl: url } })
      assert.equal(r.ok, false)
      assert.match(r.message, /今天已经记了 3 条/)
    },
  )
})

test('账本连不上：返回一句话，绝不把这一轮聊天弄崩', async () => {
  // 1 号端口几乎不可能有人监听；比「随机闭端口」稳。
  const r = await addPromise({ chat: '100000000', matter: 'x', config: { brainUrl: 'http://127.0.0.1:1' } })
  assert.equal(r.ok, false)
  assert.match(r.message, /没连上/)
})

test('没有 chat / 空事情 / 坏 kind 都在本地被挡下，不发请求', async () => {
  let called = 0
  const fetchImpl = async () => {
    called += 1
    return new Response('{}', { status: 201 })
  }
  const a = await addPromise({ chat: '', matter: 'x', fetchImpl })
  const b = await addPromise({ chat: '100000000', matter: '   ', fetchImpl })
  const c = await addPromise({ chat: '100000000', matter: 'x', kind: 'chore', fetchImpl })
  assert.equal(a.ok || b.ok || c.ok, false)
  assert.match(a.message, /不知道该记给谁/)
  assert.match(b.message, /空的/)
  assert.match(c.message, /kind 只能是/)
  assert.equal(called, 0)
})

test('due_at / ttl_h 只在给了的时候才出现在 body 里', async () => {
  await withBrain(
    ({ body }) => ({ status: 201, payload: { ok: true, dup: false, row: { matter: body.matter } } }),
    async ({ url, seen }) => {
      await addPromise({ chat: '100000000', matter: 'a', config: { brainUrl: url } })
      await addPromise({
        chat: '100000000',
        matter: 'b',
        dueAt: '2026-11-01T10:00:00.000Z',
        ttlH: 12,
        config: { brainUrl: url },
      })
      assert.equal('due_at' in seen[0].body, false)
      assert.equal(seen[1].body.due_at, '2026-11-01T10:00:00.000Z')
      assert.equal(seen[1].body.ttl_h, 12)
    },
  )
})

test('工具：从 BOT_CHAT 取 chat，返回给人看的一句话', async () => {
  await withBrain(
    () => ({ status: 201, payload: { ok: true, dup: false, row: { id: 'aa11', matter: '周报发出去了吗' } } }),
    async ({ url }) => {
      const previous = process.env.BOT_CHAT
      process.env.BOT_CHAT = 'private:100000000'
      try {
        const tool = makePromiseTool({ brainUrl: url })
        assert.equal(tool.name, 'promise')
        assert.deepEqual(tool.parameters.required, ['matter'])
        assert.equal(tool.parameters.additionalProperties, false)
        const out = await tool.execute({ matter: '周报发出去了吗' })
        assert.match(out, /记下了/)
      } finally {
        if (previous === undefined) delete process.env.BOT_CHAT
        else process.env.BOT_CHAT = previous
      }
    },
  )
})
