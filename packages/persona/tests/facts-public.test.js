// D-2 批（facts 分级）：群聊只认 `facts.public.md`，没有就是没有 —— 不回落私聊那份。
//
// `facts.md` 里全是「不方便当着外人摊开」的东西（root@…、机器参数、项目状态、
// 谁的话不能转给谁）。群友 @ 她一次，那些就会进上下文，所以这一层不是优化，是围栏。

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { apply, buildInjection, factsFileOf } from '../src/index.js'

// 路走 apply 注册的真实工具，不直接拿工厂函数：工具清单的真实性也要被这组测试守到。
function toolsOf(config) {
  const registered = new Map()
  const ctx = {
    systemPrompt: { section: () => () => {} },
    tools: { register: (tool) => registered.set(tool.name, tool) },
  }
  apply(ctx, config)
  return registered
}

const PRIVATE_FACT = '- 2026-10-27 机器是 root@203.0.113.10，别记死 <!-- subj=机器.host pred=ip val=203.0.113.10 imp=7 -->'
const PUBLIC_FACT = '- 2026-10-31 群里聊技术，用中文就行 <!-- subj=群.lang pred=zh val=中文 imp=5 -->'

function sandbox() {
  const root = mkdtempSync(join(tmpdir(), 'dsh-facts-'))
  mkdirSync(join(root, 'people'), { recursive: true })
  writeFileSync(join(root, 'facts.md'), `# 长期事实\n${PRIVATE_FACT}\n`, 'utf8')
  writeFileSync(join(root, 'state.md'), '# 状态\n', 'utf8')
  return root
}

function withEnv(chat, text, fn) {
  const prevChat = process.env.BOT_CHAT
  const prevText = process.env.BOT_TEXT
  process.env.BOT_CHAT = chat
  process.env.BOT_TEXT = text
  try {
    return fn()
  } finally {
    if (prevChat === undefined) delete process.env.BOT_CHAT
    else process.env.BOT_CHAT = prevChat
    if (prevText === undefined) delete process.env.BOT_TEXT
    else process.env.BOT_TEXT = prevText
  }
}

test('factsFileOf：群聊走 public，私聊走 facts', () => {
  const paths = { facts: '/m/facts.md', factsPublic: '/m/facts.public.md' }
  assert.equal(factsFileOf('group:123456', paths), '/m/facts.public.md')
  assert.equal(factsFileOf('private:100000000', paths), '/m/facts.md')
  assert.equal(factsFileOf('proactive:100000000', paths), '/m/facts.md')
})

test('群聊注入里不许出现私聊 facts（public 版不存在时也不回落）', () => {
  const root = sandbox()
  const out = withEnv('group:123456', '在吗', () => buildInjection({ root }))
  assert.ok(out.includes('在跟'), '群聊该有注入')
  assert.ok(!out.includes('root@203.0.113.10'), '私聊 facts 泄露进了群聊')
  assert.ok(!out.includes('长期事实'), '不该有 facts 段')
})

test('群聊只注入 public 版；私聊注入两份里只有 facts', () => {
  const root = sandbox()
  writeFileSync(join(root, 'facts.public.md'), `# 可以公开的\n${PUBLIC_FACT}\n`, 'utf8')
  const group = withEnv('group:123456', '在吗', () => buildInjection({ root }))
  assert.ok(group.includes('群里聊技术'), 'public 版该进群聊')
  assert.ok(!group.includes('root@203.0.113.10'), '私聊 facts 进了群聊')
  const priv = withEnv('private:100000000', '在吗', () => buildInjection({ root }))
  assert.ok(priv.includes('root@203.0.113.10'), '私聊照旧读 facts.md')
  assert.ok(!priv.includes('群里聊技术'), 'public 版不该混进私聊')
})

test('remember(where=facts) 在群里写到 facts.public.md，私聊写 facts.md', async () => {
  const root = sandbox()
  const tool = toolsOf({ root }).get('remember')
  const before = readFileSync(join(root, 'facts.md'), 'utf8')
  const out = await withEnv('group:123456', '', () =>
    tool.execute({ text: '群里只聊技术', subj: '群.topic', pred: 'only', val: '技术', where: 'facts' }),
  )
  assert.equal(out.action, 'ADD')
  assert.equal(out.file, join(root, 'facts.public.md'))
  assert.equal(readFileSync(join(root, 'facts.md'), 'utf8'), before, '私聊那份一个字都不许动')
  assert.match(readFileSync(join(root, 'facts.public.md'), 'utf8'), /群里只聊技术/)
})
