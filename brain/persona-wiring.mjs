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
    // 不是每轮都要读：不写记忆的那一轮，读它只是多一个工具轮（实测每轮 ≈ +1 秒）。
    when: '要记点什么、要整理记忆的时候',
    gloss: '记忆四文件各管什么、写记忆的规矩',
  },
  // 下面三份是运行时读的账本与状态。进开场指令（她得读），但不加说明：
  // 每轮把「这份是你自己的账本」讲一遍，只会让她把账本念出来，而不是用它。
  { rel: 'persona/appraisal.md', level: 'required', inPrompt: false, gloss: '' },
  // state.md 也是私事（项目做到哪、什么没做完）。2026-10-31 定了群里不注入它：
  // 群聊开场指令里那份「先读 …」不含 state.md，并且 factsNote 里明说不许读它、不许说进度。
  // required 保留——文件没了私聊也要报红。
  // 2026-11-03 起再加 `systemOnly`：这一份是**系统内容**（项目做到哪、什么没做完），
  // 只有本会话被口令解锁（活跃态，默认 10 分钟）时才进开场指令。没解锁连路径都看不到。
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
  // 所以系统行留在那里等于「藏不住」——只能把它们挪进这份插件不读的文件，
  // 再由我们按解锁状态决定要不要列路径。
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
  // 超预算的部分她本来也没看过，那是 recall 工具的活。required 保留：文件没了要报红。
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

/**
 * 第一轮要**直接贴进开场指令**的那几份（与 `promptLine` 同一张表，不另写一份清单）。
 *
 * 为什么改成贴而不是让她读（2026-11-10）：实测每轮固定 3–4 次工具往返（`read voice.md`、
 * `read people/<qq>.md`、`ls people/`、`grep 火锅`），每次 ≈ +1 秒；而前两份**每轮都一样**。
 * 这些内容由 brain 自己在起进程前读好、拼进任务里，模型就不用再花一轮去确认。
 * 会话续着的那几轮不重复贴（内容已经在上文里），只提一句「跟上一轮一样」。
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
 * 分两句（2026-11-02，B2）：**每轮都读的**只留 AGENTS.md 与她这个人的档案（外加 voice.md
 * 这种「不读就会说错话」的），其余标了 `when` 的挪到「要用的时候再读」。
 * 理由不是省字数，是省**轮次**：实测一轮开场会把 voice/state/facts/people 全读一遍，
 * 每多一个工具轮 ≈ +1 秒；而 state.md 在「今天她只是聊两句」的那些轮里根本没被用到。
 *
 * 第三句（2026-11-10，`inlined`）：内容既然已经贴进任务里，就不能再叫她「先读」——
 * 那等于同一份信息读两遍，还多花一轮。第一轮说「已经贴在上面」，后续轮说「跟上一轮一样」。
 * @param {string} peopleRel 这一轮的人物档案相对路径（memory/people/<qq>.md）
 * @param {{group?: boolean, unlocked?: boolean, inlined?: boolean}} [opts] 群聊跳过 `groupHidden`；
 *   未解锁（`unlocked` 不为真）跳过 `systemOnly`——这是「系统内容只在活跃态可谈」的落点。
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
