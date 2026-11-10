// 人格与运行时记忆的**一张表** + 往这一轮上下文里塞什么（契约见 docs/persona-boundary.md）。
//
// 阶段 1（2026-11-10）从 brain/persona-wiring.mjs 与 brain/persona-api.mjs 搬进包里：
// 谁必须在、谁只是期望在、哪些写进开场指令、第一轮贴哪几份、超长怎么办——**只在这里定义一次**，
// brain 侧一行都不用知道。brain/server.mjs 现在只问 `context({...})` 与 `required/expected`。
//
// 为什么是一张表：在这之前，`MEMORY_REQUIRED`（server.mjs）与 ask() 里那句「先读 …」是两处手写的。
// 两处手写的清单一定会漂——「清单说必须、开场指令却没提」一个月后必然出现，而且是静默的
// （模型照常回话，只是少读一份人格）。所以 2026-10-30 定：一次定义，三处消费。
//
// 为什么分两级：缺 voice.md = 她在说别人的话；缺 memory.md = 她退回自己 edit 记忆文件
// （行为退化，服务还活着）。这两者的区别不是严重程度，而是**该不该让 /health 报红**。
// appraisal.md 留在 required：它缺了好感裁判整段失效，静默变成没有好恶的人，比缺 voice 更难发现。

import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

// 首轮注入的上限：AGENTS.md 约 10 KB，加 voice/state/人物档案通常 20 KB 上下。
// 超了就只留标题 + 一句「需要时自己 read」，绝不截半句（截半句比不贴更糟）。
export const INLINE_MAX = 24000;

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
    // 不是每轮都要读：不写记忆的那一轮，读它只是多一个工具轮（实测每轮 ≈ +1 秒）。
    when: '要记点什么、要整理记忆的时候',
    gloss: '记忆四文件各管什么、写记忆的规矩',
  },
  // 下面三份是运行时读的账本与状态。进开场指令（她得读），但不加说明：
  // 每轮把「这份是你自己的账本」讲一遍，只会让她把账本念出来，而不是用它。
  { rel: 'persona/appraisal.md', level: 'required', inPrompt: false, gloss: '' },
  // state.md 也是私事（项目做到哪、什么没做完）。2026-10-31 定了群里不注入它。
  // required 保留——文件没了私聊也要报红。
  // 2026-11-03 起再加 `systemOnly`：这一份是**系统内容**，只有本会话被口令解锁
  // （活跃态，默认 10 分钟）时才进开场指令。没解锁连路径都看不到。
  {
    rel: 'memory/state.md',
    level: 'required',
    inPrompt: true,
    groupHidden: true,
    systemOnly: true,
    when: '想知道自己在做什么的时候',
    gloss: '',
  },
  // 系统事实从 facts.md 搬出来（2026-11-03）：facts.md 的**内容**由插件注入（私聊每次都注入），
  // 所以系统行留在那里等于「藏不住」——只能把它们挪进这份插件不读的文件。
  {
    rel: 'memory/facts.system.md',
    level: 'expected',
    inPrompt: true,
    systemOnly: true,
    when: '只有在解锁后要谈系统/项目的时候',
    gloss: '系统事实：机器、部署、面板、任务怎么查',
  },
  // facts **故意不进开场指令**（2026-10-31，插件侧 facts 分级）：facts 由插件按场景注入
  // （私聊 facts.md / 群聊 facts.public.md，预算 500 字符）。再让她自己 read 一遍，
  // 是同一份信息读两次，**而且第二次绕过分级**——群里那一读就是泄露。
  { rel: 'memory/facts.md', level: 'required', inPrompt: false, gloss: '' },
  // 群聊那份长期事实：人维护、可能不存在（不存在＝群里就没有 facts，是设计不是故障）。
  // 所以只算 expected：丢了在 /memory 里报一句，不让 /health 变红——私聊照常工作。
  { rel: 'memory/facts.public.md', level: 'expected', inPrompt: false, gloss: '' },
];

const pick = (level) => FILES.filter((f) => f.level === level).map((f) => f.rel);

/** 缺了就是异常：/memory 的 ok=false、/health 报红。 */
export const required = () => pick('required');

/** 缺了只降级：/memory 的 expected_missing 里报一句，不影响 ok。 */
export const expected = () => pick('expected');

/** brain 的根目录：人格文件都在它下面（容器里是 `/brain`，检出里是 `brain/`）。 */
const rootOf = (root) => root || process.env.BRAIN_DIR || '/brain';

/**
 * 第一轮要**直接贴进开场指令**的那几份（与 `promptLine` 同一张表，不另写一份清单）。
 *
 * 为什么改成贴而不是让她读（2026-11-10）：实测每轮固定 3–4 次工具往返（`read voice.md`、
 * `read people/<qq>.md`、`ls people/`、`grep 火锅`），每次 ≈ +1 秒；而前两份**每轮都一样**。
 *
 * `peopleRel` 与插件的 `systemPrompt` 注入**故意重复一次**（2026-11-10 裁决，见
 * `docs/persona-boundary.md` §5.1）：插件那份按 `budgets.person 520` 排序截断、且带好感/称呼等数值，
 * 是「当轮视图」；我们这份是首轮**全文**，用来兜住被预算挤掉的边界记录（例如「他递过口令但没解开」）。
 * 代价约 300 input token（首轮量级的 1.4%），只在第一轮，不给续轮花钱。别把这条当冗余删掉。
 */
export const inlineList = (peopleRel, opts = {}) => [
  'AGENTS.md',
  ...FILES.filter(
    (f) => f.inPrompt && !(opts.group && f.groupHidden) && !(f.systemOnly && !opts.unlocked),
  ).map((f) => f.rel),
  ...(peopleRel ? [peopleRel] : []),
];

/**
 * 每轮开场指令里那句「这些你该知道的东西在哪」。
 *
 * 分两句：**每轮都读的**只留 AGENTS.md 与她这个人的档案（外加 voice.md 这种「不读就会说错话」的），
 * 其余标了 `when` 的挪到「要用的时候再读」。理由不是省字数，是省**轮次**：每多一个工具轮 ≈ +1 秒。
 *
 * 第三句（`inlined`）：内容既然已经贴进任务里，就不能再叫她「先读」——那等于同一份信息读两遍。
 * @param {string} peopleRel 这一轮的人物档案相对路径（memory/people/<qq>.md）
 * @param {{group?: boolean, unlocked?: boolean, inlined?: boolean}} [opts]
 */
export const promptLine = (peopleRel, opts = {}) => {
  const shown = FILES.filter(
    (f) => f.inPrompt && !(opts.group && f.groupHidden) && !(f.systemOnly && !opts.unlocked),
  );
  const always = shown.filter((f) => !f.when);
  const later = shown.filter((f) => f.when);
  const fmt = (f, extra) => {
    const notes = [f.gloss, extra].filter(Boolean);
    return `brain/${f.rel}${notes.length ? `（${notes.join('；')}）` : ''}`;
  };
  let line = opts.inlined
    ? '你的纪律与档案这一轮已经贴在下面（brain/AGENTS.md、' +
      always.map((f) => fmt(f)).join('、') +
      `；${peopleRel}）——不用再读一遍，直接照它说话。`
    : '你的纪律与档案跟上一轮一样，已经在你上下文里：不要为了确认它们再去读文件。';
  if (later.length) {
    line += '要用的时候再读：' + later.map((f) => fmt(f, f.when)).join('、') + '。';
  }
  return line;
};

const readBrain = (root, rel) => {
  try {
    const body = readFileSync(join(root, rel), 'utf8').trim();
    return body || null;
  } catch {
    return null;
  }
};

/**
 * 这一轮往上下文里塞什么。
 *
 * `first=true`（会话第一轮）才贴正文；后续轮只给一句「已经在你上文里，别为了确认再去读」——
 * 内容贴了还叫她先读一遍等于白贴，而每轮重复灌 20 KB 是拿延迟换更差的输入。
 *
 * 缺文件不抛：跳过并记进 `missing`（少一份档案也要能说话）。
 * @param {{peopleRel?: string, group?: boolean, unlocked?: boolean, first?: boolean,
 *          root?: string, maxChars?: number}} [opts]
 */
export function context({ peopleRel, group = false, unlocked = false, first = true,
                          root, maxChars } = {}) {
  const base = rootOf(root);
  const limit = Number(maxChars) > 0 ? Number(maxChars) : INLINE_MAX;
  const opts = { group, unlocked };
  const text = promptLine(peopleRel, { ...opts, inlined: first });
  if (!first) return { text, files: [], truncated: [], missing: [], chars: 0 };

  const files = [];
  const truncated = [];
  const missing = [];
  let used = 0;
  const parts = [];
  for (const rel of inlineList(peopleRel, opts)) {
    const body = readBrain(base, rel);
    if (!body) {
      missing.push(rel);
      continue;
    }
    if (used + body.length > limit) {
      truncated.push(rel);
      parts.push(`===== brain/${rel} =====\n（太长，这一轮没贴，需要时自己 read）`);
      continue;
    }
    used += body.length;
    files.push({ rel, chars: body.length });
    parts.push(`===== brain/${rel} =====\n${body}`);
  }
  return { text: [text, ...parts].join('\n\n'), files, truncated, missing, chars: used };
}

/** 给 /health 用：缺哪些必读文件。「缺」不算进程故障，但必须变成一条可查的事实。 */
export function missingOf(rels, { root } = {}) {
  const base = rootOf(root);
  return rels.filter((rel) => !existsSync(join(base, rel)));
}
