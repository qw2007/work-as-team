import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { apply, buildInjection, personOf } from '../src/index.js'
import { fmtDay, fmtStamp } from '../src/state.js'

function fixture() {
  const root = mkdtempSync(join(tmpdir(), 'persona-root-'))
  mkdirSync(join(root, 'people'), { recursive: true })
  // 线上真实文件的样子：文件名是裸 QQ 号，正文没有字段块
  writeFileSync(
    join(root, 'people', '100000000.md'),
    [
      '# 100000000',
      '',
      '- 2026-10-25 他直接叫我名字，不要称呼他「您」',
      '- 2026-10-27 王谦喝咖啡只喝冰美式不加糖',
      '',
    ].join('\n'),
    'utf8',
  )
  writeFileSync(
    join(root, 'facts.md'),
    ['# 事实', '', '- 2026-10-29 机器 4 核 7.7G，磁盘只剩 20G', ''].join('\n'),
    'utf8',
  )
  return root
}

function ghostCtx() {
  const sections = []
  const tools = []
  return {
    sections,
    tools,
    ctx: {
      systemPrompt: { section: (s) => sections.push(s) },
      tools: { register: (t) => tools.push(t), get: () => undefined },
    },
  }
}

test('personOf：带前缀的 chat key 都归到裸 QQ 号', () => {
  assert.equal(personOf('private:100000000'), '100000000')
  assert.equal(personOf('proactive:100000000'), '100000000')
  assert.equal(personOf('100000000'), '100000000')
  assert.equal(personOf('group:123'), '123')
})

test('apply 注册一个 prompt section 和七个工具', () => {
  const { ctx, sections, tools } = ghostCtx()
  apply(ctx, { root: fixture() })
  assert.equal(sections.length, 1)
  assert.equal(sections[0].name, 'memory:person')
  assert.deepEqual(tools.map((t) => t.name), ['remember', 'recall', 'supersede', 'learn_case', 'forget', 'promise', 'rotate_session', 'alias'])
  for (const tool of tools) {
    assert.equal(typeof tool.execute, 'function')
    assert.equal(tool.parameters.type, 'object')
    assert.equal(tool.parameters.additionalProperties, false)
    assert.ok(Array.isArray(tool.parameters.required))
  }
})

test('带 private: 前缀的 chat 真的能读到 people/<qq>.md（P0 那个 bug 的验收）', () => {
  const root = fixture()
  const previous = { chat: process.env.BOT_CHAT, text: process.env.BOT_TEXT }
  process.env.BOT_CHAT = 'private:100000000'
  process.env.BOT_TEXT = '我喝咖啡要加糖吗'
  try {
    const text = buildInjection({ root })
    assert.match(text, /冰美式/, '命中人物档案')
    assert.match(text, /磁盘只剩 20G/, 'fact 也进来了')
    assert.match(text, /在跟 100000000 说话/, '说清楚现在在跟谁说话（否则会写进别人的档案）')
    assert.match(text, /不知道/, 'abstention 段落始终在')
    assert.ok(text.length <= 1500, `预算 1500，实测 ${text.length}`)
  } finally {
    process.env.BOT_CHAT = previous.chat
    process.env.BOT_TEXT = previous.text
    if (previous.chat === undefined) delete process.env.BOT_CHAT
    if (previous.text === undefined) delete process.env.BOT_TEXT
  }
})

test('没有 BOT_CHAT 时 section 是空串，不污染别人的 prompt', () => {
  const previous = process.env.BOT_CHAT
  delete process.env.BOT_CHAT
  try {
    assert.equal(buildInjection({ root: fixture() }), '')
  } finally {
    if (previous !== undefined) process.env.BOT_CHAT = previous
  }
})

test('注入里有「感觉」、[[aff …]] 协议行与裁判规则；好感高分档到「挺喜欢」', () => {
  const base = mkdtempSync(join(tmpdir(), 'persona-feel-'))
  const root = join(base, 'memory')
  mkdirSync(join(root, 'people'), { recursive: true })
  mkdirSync(join(base, 'persona'), { recursive: true })
  writeFileSync(join(base, 'persona', 'appraisal.md'), '骂人会让你难受。', 'utf8')
  const now = Date.now()
  writeFileSync(
    join(root, 'people', '100000000.md'),
    [
      `<!-- persona: affinity=60 mood=60 mood_ts=${fmtStamp(now)} last_seen=${fmtStamp(now)} first_met=${fmtStamp(now)} positive_weight=40 turns=3 day=${fmtDay(now)} day_sum=0 pinned=false -->`,
      '- 2026-10-27 王谦喝咖啡只喝冰美式不加糖',
      '',
    ].join('\n'),
    'utf8',
  )
  const previous = { chat: process.env.BOT_CHAT, text: process.env.BOT_TEXT }
  process.env.BOT_CHAT = 'private:100000000'
  process.env.BOT_TEXT = '今天好累'
  try {
    const text = buildInjection({ root })
    assert.match(text, /\[感觉\] 他：挺喜欢/, '好感 60 应落在「挺喜欢」这一档')
    assert.match(text, /你跟他：(熟|很熟|老熟人)/, '熟悉度按累计权重 + 认识时长给')
    assert.match(text, /\[\[aff \+2 一句理由\]\]/, '告诉模型怎么落账（由 server.mjs 剥掉）')
    assert.match(text, /骂人会让你难受/, '裁判规则从 persona/appraisal.md 读进来')
    assert.match(text, /不要说出口/, '感觉只说给模型听，不进回话')
    assert.ok(text.length <= 1500, `预算 1500，实测 ${text.length}`)
  } finally {
    process.env.BOT_CHAT = previous.chat
    process.env.BOT_TEXT = previous.text
    if (previous.chat === undefined) delete process.env.BOT_CHAT
    if (previous.text === undefined) delete process.env.BOT_TEXT
  }
})

test('不知道分三种：过期的要带日期说，外面的事按有没有联网能力给不同走法', () => {
  const base = mkdtempSync(join(tmpdir(), 'persona-abs-'))
  const root = join(base, 'memory')
  mkdirSync(join(root, 'people'), { recursive: true })
  writeFileSync(
    join(root, 'people', '100000000.md'),
    [
      // 线上真实的那一对：先说看不到图，第二天说能看了。旧那条被 supersede 标过。
      '- 2026-10-27 妲霏雨 目前看不到图片 <!-- subj=妲霏雨.vision pred=vision val=无 imp=5 src=user superseded_by=2026-10-28 已能看图 -->',
      '- 2026-10-28 妲霏雨 能看图了 <!-- subj=妲霏雨.vision pred=vision val=能 imp=5 src=user -->',
      '',
    ].join('\n'),
    'utf8',
  )
  const previous = { chat: process.env.BOT_CHAT, text: process.env.BOT_TEXT }
  process.env.BOT_CHAT = 'private:100000000'
  process.env.BOT_TEXT = '你现在能看图吗'
  try {
    const offline = buildInjection({ root }, { canSearch: false })
    assert.match(offline, /\[旧的\]/, '被接替的条目要露面，不能整条消失')
    assert.match(offline, /2026-10-27 妲霏雨 目前看不到图片（旧的，可能已经变了）/, '旧的必须带日期出门')
    assert.match(offline, /必须带时间/, '告诉她怎么说：带时间，别说成现在')
    assert.match(offline, /没有联网查的能力/, '没有 search 时不许承诺去查')
    assert.ok(offline.length <= 1500, `预算 1500，实测 ${offline.length}`)

    const online = buildInjection({ root }, { canSearch: true })
    assert.match(online, /web_search/, '有 search 时才让她去查')
    assert.doesNotMatch(online, /没有联网查的能力/)
  } finally {
    process.env.BOT_CHAT = previous.chat
    process.env.BOT_TEXT = previous.text
    if (previous.chat === undefined) delete process.env.BOT_CHAT
    if (previous.text === undefined) delete process.env.BOT_TEXT
  }
})

test('remember → 写进去；再说一遍 → NOOP；换个值 → CONFLICT，不覆盖', async () => {
  const root = fixture()
  const { ctx, tools } = ghostCtx()
  apply(ctx, { root })
  const remember = tools.find((t) => t.name === 'remember')
  const previous = process.env.BOT_CHAT
  process.env.BOT_CHAT = 'private:100000000'
  try {
    const first = await remember.execute({
      text: '他做后端，用 Python',
      subj: '王谦.work',
      pred: 'job',
      val: '后端',
      imp: 7,
    })
    assert.equal(first.action, 'ADD')

    const again = await remember.execute({
      text: '他做后端，用 Python',
      subj: '王谦.work',
      pred: 'job',
      val: '后端',
    })
    assert.equal(again.action, 'NOOP')

    const changed = await remember.execute({
      text: '他现在做前端了',
      subj: '王谦.work',
      pred: 'job',
      val: '前端',
    })
    assert.equal(changed.action, 'CONFLICT')
    assert.match(changed.message, /supersede/)
  } finally {
    if (previous === undefined) delete process.env.BOT_CHAT
    else process.env.BOT_CHAT = previous
  }
})

test('supersede 接替旧值：旧行留着并标 superseded_by', async () => {
  const root = fixture()
  const { ctx, tools } = ghostCtx()
  apply(ctx, { root })
  const supersede = tools.find((t) => t.name === 'supersede')
  const previous = process.env.BOT_CHAT
  process.env.BOT_CHAT = 'private:100000000'
  try {
    await tools.find((t) => t.name === 'remember').execute({
      text: '他要装第二个模型',
      subj: '王谦.plan',
      pred: 'model',
      val: '第二个模型',
    })
    const result = await supersede.execute({
      text: '他先不装第二个模型了',
      subj: '王谦.plan',
      pred: 'model',
      val: '暂缓',
      reason: '磁盘不够',
    })
    assert.equal(result.action, 'SUPERSEDE')
    assert.match(result.message, /接替完成/)

    const recall = tools.find((t) => t.name === 'recall')
    const found = await recall.execute({ query: '模型' })
    assert.ok(found.count > 0)
    assert.ok(
      found.hits.every((hit) => !hit.text.includes('他要装第二个模型')),
      '被接替的旧值不再出现在检索结果里',
    )
    assert.ok(found.hits.some((hit) => hit.text.includes('他先不装第二个模型了')))
  } finally {
    if (previous === undefined) delete process.env.BOT_CHAT
    else process.env.BOT_CHAT = previous
  }
})

test('预算紧张时先丢通用事实，不丢「关于他」——2026-10-30 线上踩到的那个顺序', () => {
  const base = mkdtempSync(join(tmpdir(), 'persona-budget-'))
  const root = join(base, 'memory')
  mkdirSync(join(root, 'people'), { recursive: true })
  mkdirSync(join(base, 'persona'), { recursive: true })
  // 裁判规则写满 400 字上限，把预算挤掉一大截
  writeFileSync(join(base, 'persona', 'appraisal.md'), '规则。'.repeat(140), 'utf8')
  writeFileSync(
    join(root, 'people', '100000000.md'),
    [
      '- 2026-10-27 王谦喝咖啡只喝冰美式不加糖',
      '- 2026-10-28 他讨厌铺垫和客套，一句话给结论',
      '- 2026-10-29 他问「能不能」通常是在问边界在哪',
      '',
    ].join('\n'),
    'utf8',
  )
  // 一堆高 imp 的通用事实，专门来抢预算
  const facts = Array.from({ length: 20 }, (_, i) => `- 2026-10-29 通用事实第 ${i + 1} 条，占地方用了 <!-- imp=9 -->`)
  writeFileSync(join(root, 'facts.md'), ['# 事实', '', ...facts, ''].join('\n'), 'utf8')

  const previous = { chat: process.env.BOT_CHAT, text: process.env.BOT_TEXT }
  process.env.BOT_CHAT = 'private:100000000'
  process.env.BOT_TEXT = '我喝咖啡加糖吗'
  try {
    const text = buildInjection({ root })
    assert.match(text, /冰美式/, '关于他的条目必须先保下来')
    assert.ok(text.length <= 1500, `预算 1500，实测 ${text.length}`)
  } finally {
    process.env.BOT_CHAT = previous.chat
    process.env.BOT_TEXT = previous.text
    if (previous.chat === undefined) delete process.env.BOT_CHAT
    if (previous.text === undefined) delete process.env.BOT_TEXT
  }
})

test('注入里出现 [称呼] 一行；名字改 pack.json 就跟着变（唯一来源）', () => {
  const base = mkdtempSync(join(tmpdir(), 'persona-identity-'))
  const root = join(base, 'memory')
  mkdirSync(join(root, 'people'), { recursive: true })
  mkdirSync(join(base, 'persona'), { recursive: true })
  writeFileSync(join(base, 'persona', 'pack.json'),
    JSON.stringify({ identity: { name: '小满', address: '喂' }, traits: { humor: 0.9 } }), 'utf8')
  writeFileSync(join(root, 'people', '100000000.md'),
    '- 2026-10-27 他喝咖啡只喝冰美式\n', 'utf8')
  const previous = process.env.BOT_CHAT
  process.env.BOT_CHAT = '100000000'
  try {
    const text = buildInjection({ root })
    assert.match(text, /\[称呼\] 你叫小满，跟他说话直接叫「喂」。/)
    assert.match(text, /\[性子\] 可以贫一句/, '八个轴里只有 humor 偏离，就只说它')
    assert.doesNotMatch(text, /妲霏雨/, '出厂名字不许漏进来')
    assert.ok(text.length <= 1500, `注入超预算：${text.length}`)
  } finally {
    if (previous === undefined) delete process.env.BOT_CHAT
    else process.env.BOT_CHAT = previous
  }
})

test('她自己记的称呼（pred=call_name）压过包里的 address，旧的与作废的不算', () => {
  const base = mkdtempSync(join(tmpdir(), 'persona-callname-'))
  const root = join(base, 'memory')
  mkdirSync(join(root, 'people'), { recursive: true })
  mkdirSync(join(base, 'persona'), { recursive: true })
  writeFileSync(join(base, 'persona', 'pack.json'),
    JSON.stringify({ identity: { name: '小满', address: '你' } }), 'utf8')
  writeFileSync(join(root, 'people', '100000000.md'), [
    '- 2026-10-20 他让我叫他老王 <!-- subj=x.address pred=call_name val=老王 imp=5 src=user -->',
    '- 2026-10-28 他又说要叫老张 <!-- subj=x.address pred=call_name val=老张 imp=5 src=user -->',
    '- 2026-10-29 改口叫阿张 <!-- subj=x.address pred=call_name val=阿张 imp=5 src=user superseded_by=改叫 qw -->',
    '- 2026-10-31 要叫 qw <!-- subj=x.address pred=call_name val=qw imp=7 src=user -->',
    '- 2026-10-31 王谦是占位名 <!-- subj=x.identity pred=name val=不是王谦 imp=8 src=user -->',
    '',
  ].join('\n'), 'utf8')
  const previous = process.env.BOT_CHAT
  process.env.BOT_CHAT = '100000000'
  try {
    const text = buildInjection({ root })
    const call = (text.match(/\[称呼\].*/) || [''])[0]
    assert.match(call, /直接叫「qw」/)
    assert.match(call, /以这里为准/)
    assert.doesNotMatch(call, /直接叫「你」/, '包里的全局默认不许盖住她记的')
    assert.doesNotMatch(call, /老王|老张|阿张/, '[称呼] 只认最新那条有效记录')
    // 老称呼作为「关于他」的历史条目仍然可以在记忆里出现，但不许回到 [称呼]
    assert.doesNotMatch(text, /\[称呼\] 你叫小满，跟他说话直接叫「你」/)
  } finally {
    if (previous === undefined) delete process.env.BOT_CHAT
    else process.env.BOT_CHAT = previous
  }
})
