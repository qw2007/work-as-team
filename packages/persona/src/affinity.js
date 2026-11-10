// 好感 / 熟悉度 / 情绪滞后态 —— 纯函数，零依赖，不碰文件、网络与模型。
// 规格：docs/bot-persona-memory-design.md §6。
// 全部入参出参都是普通对象/数字，所以这一层可以脱模型单测（本项目的 P2 验收）。
//
// P7（2026-10-30）：所有数值都从 DEFAULT_PACK 出发，可以被 persona/pack.json 覆盖。
// 覆盖走 configure()，函数体只读当前生效的那份 —— 这样「换一个人格」不用改代码，
// 而算式只有一份（§11 的核心判断：数值归包，算式归代码）。

export const DAY = 86400 * 1000;

// 出厂数值。测试拿它当基准；pack.json 缺哪个键就用这里的哪个键。
export const DEFAULT_PACK = {
  affinity: {
    likeHalfLifeDays: 30,     // 喜欢：30 天衰减一半
    dislikeHalfLifeDays: 60,  // 讨厌：60 天衰减一半（负面更持久，刻意不对称）
    zeroBelow: 1,             // |affinity| < 1 视为 0（指数永远不真到 0）
    min: -100,
    max: 100,
  },
  mood: { tauDays: 3, k: 0.6 },
  caps: {
    posMax: 3,  // 正向单次最多 +3
    negMax: 5,  // 负向单次最多 −5（Gottman 5:1：负的幅度必须大于正的）
    daily: 15,  // 日累计 ±15（防驯化）
  },
  familiarity: { k: 10, thresholds: [10, 30, 60, 100] },
  levels: ['stranger', 'known', 'familiar', 'close', 'old'],
  complexity: [0.05, 0.2, 0.4, 0.65, 0.85],
  budgets: { inject: 1500, person: 520, facts: 500, stale: 240, appraisal: 400, learned: 300 },
  // 主动开口：一天最多主动说几句、哪几个小时不说（北京时间，跨零点的写法 22→8）。
  // 数值住在这里，执行留在 app 侧 —— 它才看得见闸门与去重；这个包只把生效值吐出去。
  proactive: { perDay: 10, quietStart: 22, quietEnd: 8 },
  // 群聊：醒来后多久算活跃、群里一天主动说几句、单次好感增减的上限。
  // `groupPerDay` 与私聊的 `perDay` 是两个池子（2026-10-31 定）：群是公共场合，说多了招人烦；
  // 更不能把她「答应你的事」的额度花在群里。
  // `maxDelta`（D 批）：群里一句话的信息量远小于私聊，同一个 +3 在群里等于三倍权重。
  // 这三个键必须先在出厂值里存在，否则宿主往 pack.json 里写 group 段时会被当成未知键 ——
  // 那时候 `resolvePack` 会**静默退回全套出厂数值**（不只是丢掉 group），那才是最贵的失败。
  group: { awakeSeconds: 600, groupPerDay: 3, maxDelta: 2 },
  // 四个倾向：0 = 一端，1 = 另一端，0.5 = 出厂。只影响措辞与概率，不影响事实与裁判。
  // 名字与称呼（P11）。之前散在三处：AGENTS.md 的标题、facts.md 第一条、
  // 工具说明里的示例人名 —— 换人时会漏改一处，于是新人格带着旧名字说话。
  // alias 是「以前叫什么」：缺失 = 没有旧名。**不能继承**出厂那句，否则换人后新角色会自称 omo。
  identity: { name: '妲霏雨', alias: '', address: '你' },
  // 人格轴（P7 四个 → P11 八个）。**这里存的是倾向，不是形容词**：
  // 每一轴在 renderTraits 里映射成一句可执行的行为指令，0.35–0.65 是死区（不输出）。
  // 为什么不直接用大五：把「外向性 0.3」写进 prompt 不保证说出来像（Nagao et al. 2026,
  // arXiv:2605.28037 的核心结论）—— 表达出来的人格还受角色与表达风格影响，
  // 且是逐轴不同的。所以轴保持行为措辞，另外用 §11 的对照表指回大五。
  traits: {
    verbosity: 0.5, // 话量（≈外向性）       0 一个字 / 1 多说半句
    warmth: 0.5, // 关心（≈宜人性）        0 问什么答什么 / 1 主动反问一句
    pride: 0.5, // 自持（≈低宜人性+支配） 0 被夸就认 / 1 有点拽
    jealousy: 0.5, // 占有（关系轴）        0 无反应 / 1 会不高兴但不贬低别人
    humor: 0.5, // 玩心                0 正经说 / 1 可以贫一句
    volatility: 0.5, // 情绪强度（≈神经质）    0 淡 / 1 高兴就露出来、不高兴也不憋着
    formality: 0.5, // 讲究程度            0 玩梗、口语 / 1 用词讲究
    curiosity: 0.5, // 追问（≈开放性）      0 答完就停 / 1 顺着他多问一句
  },
};

// 旧名字继续可用（测试与文档都在用）。它们是 DEFAULT_PACK 的别名，不是第二份数值。
export const AFFINITY = DEFAULT_PACK.affinity;
export const MOOD = DEFAULT_PACK.mood;
export const CAPS = DEFAULT_PACK.caps;
export const FAMILIARITY_K = DEFAULT_PACK.familiarity.k;
export const FAMILIARITY_THRESHOLDS = DEFAULT_PACK.familiarity.thresholds;
export const LEVELS = DEFAULT_PACK.levels;
export const COMPLEXITY_BY_LEVEL = DEFAULT_PACK.complexity;

let NUM = clone(DEFAULT_PACK);

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

// 换一套数值。传 null / 不传 = 回到出厂值（测试收尾与回滚都用这条）。
export function configure(pack) {
  NUM = pack ? clone(pack) : clone(DEFAULT_PACK);
  return NUM;
}

// 当前生效的数值（只读用途：注入预算、traits 渲染）。
export function numbers() {
  return NUM;
}

const round2 = (x) => Math.round(x * 100) / 100;
const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));

// 半衰期衰减：dt 天后剩 2^(-dt/halfLife)。
export function decayFactor(dtDays, halfLifeDays) {
  if (!(dtDays > 0) || !(halfLifeDays > 0)) return 1;
  return Math.pow(2, -dtDays / halfLifeDays);
}

// 好感随时间趋向 0；按符号选半衰期。
export function decayAffinity(affinity, lastTs, now) {
  const next = affinity * decayFactor((now - lastTs) / DAY,
    affinity >= 0 ? NUM.affinity.likeHalfLifeDays : NUM.affinity.dislikeHalfLifeDays);
  return Math.abs(next) < NUM.affinity.zeroBelow ? 0 : round2(next);
}

// 情绪滞后态：mood_t = affinity + (mood_prev − affinity) * exp(−Δt/τ)。
// 它是「上一段时间的印象」，不随 affinity 刷新立刻跳变 —— 这就是用户要的缓冲。
export function moodAt(moodPrev, affinity, moodTs, now) {
  const dtDays = (now - moodTs) / DAY;
  if (!(dtDays > 0)) return moodPrev;
  return round2(affinity + (moodPrev - affinity) * Math.exp(-dtDays / NUM.mood.tauDays));
}

// 缓冲：|mood| 越大，同一件事推得越少。
export function dampen(base, mood) {
  return round2(base * (1 - (Math.abs(mood) / 100) * NUM.mood.k));
}

// 单次硬顶：正负不对称。
export function capSingle(delta) {
  return delta >= 0 ? Math.min(delta, NUM.caps.posMax) : Math.max(delta, -NUM.caps.negMax);
}

// 日累计硬顶：返回这一次事件实际允许的增量。
export function capDaily(delta, todaySum = 0) {
  return round2(clamp(todaySum + delta, -NUM.caps.daily, NUM.caps.daily) - todaySum);
}

// 熟悉度：累计正事件权重 + k*ln(1+认识天数)。只升不降。
export function familiarityOf(positiveWeightSum, firstMetTs, now) {
  return round2(positiveWeightSum +
    NUM.familiarity.k * Math.log(1 + Math.max(0, (now - firstMetTs) / DAY)));
}

// 升阶：分数够之外，还要「近 7 天 ≥2 次实质互动」，否则压一级。
export function levelOf(familiarity, recentSubstantive = 2) {
  let level = NUM.familiarity.thresholds.filter((t) => familiarity >= t).length;
  if (level > 0 && recentSubstantive < 2) level -= 1;
  return level;
}

// 喜恶对「用不用心」的修正档位。±2 档，不是 ±1：熟悉度算的是投入（沉没成本），
// 好感算的是意愿，两件事该各占一份，否则会出现「认识三年但很烦他 → 照样 85% 用心」。
// 只做档位修正、不碰骰子：这样「刷到 100 分就天天用心」依然做不到（§6.6 防驯化）。
export function affinityShift(affinity = 0) {
  if (affinity <= -60) return -2;
  if (affinity <= -30) return -1;
  if (affinity >= 70) return 2;
  if (affinity >= 30) return 1;
  return 0;
}

// 决定这轮掷骰的档位 = 熟悉度档 + 好感修正，且 pinned（唯一最喜欢的人）永远顶格。
export function effortLevelOf({ level = 0, affinity = 0, pinned = false } = {}) {
  const max = NUM.levels.length - 1;
  if (pinned) return max;
  return clamp(level + affinityShift(affinity), 0, max);
}

// 复杂度 = 概率提升，不是回复变长（§6.7 的硬约束）。
export function complexityProbability(level) {
  return NUM.complexity[clamp(level, 0, NUM.complexity.length - 1)];
}

// 把一次事件落到一个人身上。纯函数：不改入参，返回新的账本状态。
// person: { affinity, mood, moodTs, lastSeen, ...其它字段原样带回 }
// event:  { at, base, todaySum }  base 是未被阻尼的原始分（−5..+5）
export function applyEvent(person, { at, base, todaySum = 0 }) {
  const affinity = person.affinity ?? 0;
  const aff = person.lastSeen == null ? affinity : decayAffinity(affinity, person.lastSeen, at);
  const mood = person.moodTs == null ? aff : moodAt(person.mood ?? aff, aff, person.moodTs, at);
  const delta = capDaily(capSingle(dampen(base, mood)), todaySum);
  return {
    ...person,
    affinity: round2(clamp(aff + delta, NUM.affinity.min, NUM.affinity.max)),
    mood,
    moodTs: at,
    lastSeen: at,
    delta,
  };
}
