import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { buildInjection, isGroupChat, speakerOf, spokeHere, apply } from '../src/index.js'

// 群号尾巴故意用 123456：如果哪天认错成「群号就是人」，people/123456.md 会露出来。
const GROUP = 'group:123456'

function fixture() {
  const base = mkdtempSync(join(tmpdir(), 'speaker-'))
  const root = join(base, 'memory')
  mkdirSync(join(root, 'people'), { recursive: true })
  writeFileSync(join(root, 'facts.md'), '# 事实\n\n- 2026-10-31 机器 4 核 7.7G\n', 'utf8')
  writeFileSync(
    join(root, 'people', '555000111.md'),
    '- 2026-10-31 他上周说过在学吉他，还不想让人知道\n',
    'utf8',
  )
  return { base, root }
}

// 这些测试要动 BOT_CHAT / BOT_FROM，跑完必须原样放回去，否则同进程里的别的用例会跟着变。
async function withEnv(pairs, fn) {
  const saved = {}
  for (const [key, value] of Object.entries(pairs)) {
    saved[key] = process.env[key]
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  try {
    return await fn()
  } finally {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  }
}

test('speakerOf：群聊认 BOT_FROM，私聊不让外部变量覆盖', () => {
  assert.equal(isGroupChat(GROUP), true)
  assert.equal(isGroupChat('private:100000000'), false)
  assert.equal(speakerOf(GROUP, { BOT_FROM: '555000111' }), '555000111')
  // 群里没传发言人就只剩群号——这是「不知道是谁」的状态，不是某个人
  assert.equal(speakerOf(GROUP, {}), '123456')
  assert.equal(speakerOf(GROUP, { BOT_FROM: '不是号码' }), '123456')
  assert.equal(speakerOf(GROUP, { BOT_FROM: '   ' }), '123456')
  // 私聊的末段本来就是那个人，别让 BOT_FROM 把它顶掉
  assert.equal(speakerOf('private:100000000', { BOT_FROM: '999888777' }), '100000000')
  assert.equal(speakerOf('proactive:100000000', { BOT_FROM: '999888777' }), '100000000')
})

test('spokeHere：只有「群聊 + 有发言人」才算他真的说过话', () => {
  assert.equal(spokeHere(GROUP, { BOT_FROM: '555000111' }), true)
  assert.equal(spokeHere(GROUP, {}), false)
  assert.equal(spokeHere('private:100000000', { BOT_FROM: '555000111' }), false)
})

test('群聊注入读的是发言人的档案，不是群号', async () => {
  const { root } = fixture()
  await withEnv({ BOT_CHAT: GROUP, BOT_FROM: '555000111', BOT_TEXT: '你还记得我在学什么吗' }, () => {
    const text = buildInjection({ root })
    assert.match(text, /学吉他/)
    assert.match(text, /555000111/)
    // 群号不是人：不许在 people/ 下留档
    assert.equal(existsSync(join(root, 'people', '123456.md')), false)
  })
})

test('群里陌生人也建一条空档案（first_met 从这一刻起算），但群号仍然不建', async () => {
  const { root } = fixture()
  const file = join(root, 'people', '555000999.md')
  assert.equal(existsSync(file), false)
  await withEnv({ BOT_CHAT: GROUP, BOT_FROM: '555000999', BOT_TEXT: '你好' }, () => {
    buildInjection({ root })
  })
  assert.equal(existsSync(file), true)
  const raw = readFileSync(file, 'utf8')
  assert.match(raw, /<!-- persona: affinity=0 /)
  assert.match(raw, /first_met=/)
  assert.equal(existsSync(join(root, 'people', '123456.md')), false)
})

test('群里没有发言人（没人 @ 到具体的人）时，一个字都不写', async () => {
  const { root } = fixture()
  await withEnv({ BOT_CHAT: GROUP, BOT_FROM: undefined, BOT_TEXT: '你好' }, () => {
    buildInjection({ root })
  })
  assert.equal(existsSync(join(root, 'people', '123456.md')), false)
})

test('私聊照旧：BOT_FROM 存在也不改档案指向', async () => {
  const { root } = fixture()
  writeFileSync(join(root, 'people', '100000000.md'), '- 2026-10-25 他爱喝冰美式\n', 'utf8')
  await withEnv({ BOT_CHAT: 'private:100000000', BOT_FROM: '555000111', BOT_TEXT: '我喝什么' }, () => {
    const text = buildInjection({ root })
    assert.match(text, /冰美式/)
    assert.doesNotMatch(text, /学吉他/)
  })
})

test('群里 remember 写到发言人档案上，不写到群号上', async () => {
  const { root } = fixture()
  const tools = []
  apply(
    {
      systemPrompt: { section: () => {} },
      tools: { register: (t) => tools.push(t), get: () => undefined },
    },
    { root },
  )
  const remember = tools.find((t) => t.name === 'remember')
  await withEnv({ BOT_CHAT: GROUP, BOT_FROM: '555000999' }, async () => {
    await remember.execute({
      text: '他在群里说下周三要去成都出差',
      subj: '555000999',
      pred: 'trip',
      val: '下周三去成都出差',
      imp: 5,
    })
  })
  const mine = readFileSync(join(root, 'people', '555000999.md'), 'utf8')
  assert.match(mine, /成都出差/)
  // 群号不是人：它下面不该有一份带正文的档案
  assert.equal(existsSync(join(root, 'people', '123456.md')), false)
})
