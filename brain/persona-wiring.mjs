// 人格与运行时记忆的**一张表**：谁必须在、谁只是期望在、哪些要写进每轮开场指令。
//
// 为什么是一张表：在这之前，`MEMORY_REQUIRED`（server.mjs:253）与 `ask()` 里那句「先读 …」
// （server.mjs:321）是两处手写的。两处手写的清单一定会漂——「清单说必须、开场指令却没提」
// 一个月后必然出现，而且是静默的（模型照常回话，只是少读一份人格）。所以 2026-10-30 定：
// 一次定义，三处消费（required / expected / promptLine）。
//
// 为什么分两级：缺 voice.md = 她在说别人的话；缺 memory.md = 她退回自己 edit 记忆文件
// （行为退化，服务还活着）。这两者的区别不是严重程度，而是**该不该让 /health 报红**。
// appraisal.md 留在 required：它缺了好感裁判整段失效，静默变成没有好恶的人，比缺 voice 更难发现
// ——「没有好恶」不会被人当成故障，只会被当成她今天心情平。

export const FILES = [
  {
    rel: 'persona/voice.md',
    level: 'required',
    inPrompt: true,
    gloss: '怎么说话、什么时候主动开口',
  },
  {
    rel: 'persona/memory.md',
    level: 'expected',
    inPrompt: true,
    gloss: '记忆四文件各管什么、写记忆的规矩',
  },
  // 下面三份是运行时读的账本与状态。进开场指令（她得读），但不加说明：
  // 每轮把「这份是你自己的账本」讲一遍，只会让她把账本念出来，而不是用它。
  { rel: 'persona/appraisal.md', level: 'required', inPrompt: false, gloss: '' },
  { rel: 'memory/state.md', level: 'required', inPrompt: true, gloss: '' },
  { rel: 'memory/facts.md', level: 'required', inPrompt: true, gloss: '' },
];

const pick = (level) => FILES.filter((f) => f.level === level).map((f) => f.rel);

/** 缺了就是异常：/memory 的 ok=false、/health 报红。 */
export const required = () => pick('required');

/** 缺了只降级：/memory 的 expected_missing 里报一句，不影响 ok。 */
export const expected = () => pick('expected');

/**
 * 每轮开场指令里那句「先读 …」。路径与说明都从 FILES 取，手写就会漂。
 * @param {string} peopleRel 这一轮的人物档案相对路径（memory/people/<qq>.md）
 */
export const promptLine = (peopleRel) =>
  '先读 brain/AGENTS.md、' +
  FILES.filter((f) => f.inPrompt)
    .map((f) => `brain/${f.rel}${f.gloss ? `（${f.gloss}）` : ''}`)
    .join('、') +
  `；如果 ${peopleRel} 存在也读它。`;
