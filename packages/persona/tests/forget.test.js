import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { parseEntry, statusOf, readEntries, AUDIT_FILE } from '../src/store.js'
import { apply } from '../src/index.js'

// 拿掉那条注释：这两件（机械过期 / 真删）都是新的写入与删除路径，必须端到端验。
const sandbox = () => {
  const root = mkdtempSync(join(tmpdir(), 'forget-'))
  mkdirSync(join(root, 'memory', 'people'), { recursive: true })
  const memory = join(root, 'memory')
  writeFileSync(
    join(memory, 'people', '100000000.md'),
    [
      '<!-- persona: affinity=10 mood=10 turns=2 -->',
      '- 2026-10-20 他喝咖啡只喝冰美式 <!-- subj=他.drink pred=coffee val=冰美式 imp=6 src=user -->',
      '- 2026-10-25 他大概明天拉我进群测试 <!-- subj=他.group pred=plan val=进群测试 imp=4 src=user invalid_at=2026-10-27 -->',
    ].join('\n') + '\n',
    'utf8',
  )
  writeFileSync(join(memory, 'facts.md'), '- 2026-10-26 机器 4 核 7.7G <!-- subj=机器 pred=cpu val=4核 imp=6 src=user -->\n', 'utf8')
  return memory
}

// 直接调工具对象：apply 注册进一个假 ctx，再按名字取回来跑，走的是真实调用路径。
function toolsOf(config) {
  const registered = new Map()
  const ctx = {
    systemPrompt: { section: () => () => {} },
    tools: { register: (tool) => registered.set(tool.name, tool) },
  }
  apply(ctx, config)
  return registered
}

const withEnv = async (chat, fn) => {
  process.env.BOT_CHAT = chat
  try {
    return await fn()
  } finally {
    delete process.env.BOT_CHAT
  }
}

test('invalid_at 到了那天就降级成 invalid，不再算 active', () => {
  const entry = parseEntry('- 2026-10-25 计划进群 <!-- subj=他.group pred=plan val=进群 imp=4 invalid_at=2026-10-27 -->', 'x.md')
  assert.equal(statusOf(entry, '2026-10-26'), 'active')
  assert.equal(statusOf(entry, '2026-10-27'), 'invalid')
  assert.equal(statusOf(entry, '2026-12-01'), 'invalid')
})

test('remember 带 until：写进字段块，过期后不再进排序', async () => {
  const memory = sandbox()
  const tools = toolsOf({ root: memory })
  const out = await withEnv('private:100000000', () =>
    tools.get('remember').execute({
      text: '他 11 月 2 号之前在外地出差',
      subj: '他.trip',
      pred: 'whereabouts',
      val: '出差',
      imp: 4,
      until: '2026-11-02',
    }),
  )
  assert.equal(out.action, 'ADD')
  assert.match(readFileSync(out.file, 'utf8'), /invalid_at=2026-11-02/)
  const written = readEntries(out.file).find((e) => e.fields?.subj === '他.trip')
  assert.equal(statusOf(written, '2026-11-01'), 'active')
  assert.equal(statusOf(written, '2026-11-02'), 'invalid')
})

test('remember 的 until 写错格式 = 报错且一个字都不写', async () => {
  const memory = sandbox()
  const before = readFileSync(join(memory, 'people', '100000000.md'), 'utf8')
  const tools = toolsOf({ root: memory })
  const out = await withEnv('private:100000000', () =>
    tools.get('remember').execute({ text: 'x', subj: 'a.b', pred: 'c', val: 'd', until: '明天' }),
  )
  assert.equal(out.action, 'ERROR')
  assert.match(out.message, /YYYY-MM-DD/)
  assert.equal(readFileSync(join(memory, 'people', '100000000.md'), 'utf8'), before)
})

test('forget 真删：那一行没了，别的行一字不动，审计留原话', async () => {
  const memory = sandbox()
  const file = join(memory, 'people', '100000000.md')
  const tools = toolsOf({ root: memory })
  const out = await withEnv('private:100000000', () =>
    tools.get('forget').execute({ subj: '他.drink', pred: 'coffee', reason: '他说记错了' }),
  )
  assert.equal(out.action, 'FORGOTTEN')
  const after = readFileSync(file, 'utf8')
  assert.doesNotMatch(after, /咖啡只喝冰美式/)
  assert.match(after, /拉我进群测试/)                       // 别的行不动
  assert.match(after, /^<!-- persona:/)                      // 首行不动
  const audit = readFileSync(join(memory, AUDIT_FILE), 'utf8')
  assert.match(audit, /删了「.*咖啡只喝冰美式.*」/)
  assert.match(audit, /他说记错了/)
})

test('forget 命中多条就什么都不删，并列出候选', async () => {
  const memory = sandbox()
  const file = join(memory, 'people', '100000000.md')
  writeFileSync(file, readFileSync(file, 'utf8') + '- 2026-10-28 他也是只喝冰美式 <!-- subj=他.coffee pref val=冰美式 imp=3 -->\n', 'utf8')
  const before = readFileSync(file, 'utf8')
  const tools = toolsOf({ root: memory })
  const out = await withEnv('private:100000000', () => tools.get('forget').execute({ text: '冰美式' }))
  assert.equal(out.action, 'AMBIGUOUS')
  assert.match(out.message, /命中 2 条/)
  assert.equal(readFileSync(file, 'utf8'), before)
  assert.equal(existsSync(join(memory, AUDIT_FILE)), false)
})

test('forget 找不到就不删；不给条件直接报错', async () => {
  const memory = sandbox()
  const file = join(memory, 'people', '100000000.md')
  const before = readFileSync(file, 'utf8')
  const tools = toolsOf({ root: memory })
  const miss = await withEnv('private:100000000', () => tools.get('forget').execute({ text: '压根没写过的东西' }))
  assert.equal(miss.action, 'NOT_FOUND')
  const bare = await withEnv('private:100000000', () => tools.get('forget').execute({}))
  assert.equal(bare.action, 'ERROR')
  assert.equal(readFileSync(file, 'utf8'), before)
  assert.equal(existsSync(join(memory, AUDIT_FILE)), false)
})

test('forget 也能删 facts 里的条目，where 能限定范围', async () => {
  const memory = sandbox()
  const tools = toolsOf({ root: memory })
  const out = await withEnv('private:100000000', () =>
    tools.get('forget').execute({ subj: '机器', pred: 'cpu', where: 'facts', reason: '核数记错了' }),
  )
  assert.equal(out.action, 'FORGOTTEN')
  assert.equal(readFileSync(join(memory, 'facts.md'), 'utf8').trim(), '')
})

test('八个工具都注册了', () => {
  const memory = sandbox()
  const tools = toolsOf({ root: memory })
  assert.deepEqual([...tools.keys()].sort(), ['alias', 'forget', 'learn_case', 'promise', 'recall', 'remember', 'rotate_session', 'supersede'])
})
