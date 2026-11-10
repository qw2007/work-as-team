// persona/pack.json 的读取与校验 —— P7 数值外置（2026-10-30）。
//
// 三件事，只有这三件：
//   1. 读 `<persona>/pack.json`（不存在 = 全用出厂值，不是错误）；
//   2. 未知键**报错**，不静默忽略 —— 写错的键名比缺一个键更难发现；
//   3. 合并顺序：出厂值 ← pack.json ← 插件行 config（运维覆盖优先）。
//
// 为什么不让 pack.json 自己带一份完整默认值：那样代码改一次默认值、文件还留着旧数字，
// 谁在生效说不清。所以缺键即出厂值，出厂值是唯一真相（packs/default.json 只做模板，有测试盯着它与代码一致）。

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';

import { DEFAULT_PACK, configure } from './affinity.js';

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

function assertKeys(obj, allowed, where) {
  for (const key of Object.keys(obj)) {
    if (!allowed.includes(key)) {
      throw new Error(`pack.json 有未知键：${where}${key}（可用：${allowed.join(' / ')}）`);
    }
  }
}

function assertNumber(value, where, { min = -Infinity, max = Infinity, integer = false } = {}) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new Error(`pack.json 里 ${where} 必须是数字，收到 ${JSON.stringify(value)}`);
  }
  if (integer && !Number.isInteger(value)) throw new Error(`pack.json 里 ${where} 必须是整数`);
  if (value < min || value > max) {
    throw new Error(`pack.json 里 ${where} 超出范围 [${min}, ${max}]：${value}`);
  }
}

// 校验一份「用户写的」pack（允许只写一部分）。不合法就抛，带键路径。
export function validatePack(pack) {
  if (!isObject(pack)) throw new Error('pack.json 顶层必须是一个对象');
  assertKeys(pack, Object.keys(DEFAULT_PACK), '');

  const num = (group) => {
    if (!isObject(pack[group])) throw new Error(`pack.json 里 ${group} 必须是对象`);
    assertKeys(pack[group], Object.keys(DEFAULT_PACK[group]), `${group}.`);
    for (const [k, v] of Object.entries(pack[group])) {
      if (Array.isArray(v)) continue // 数组字段（familiarity.thresholds）下面单独校验
      assertNumber(v, `${group}.${k}`);
    }
  };

  if (pack.affinity) {
    num('affinity');
    const a = pack.affinity;
    if (a.min !== undefined && a.max !== undefined && a.min >= a.max) {
      throw new Error(`pack.json 里 affinity.min 必须小于 affinity.max`);
    }
    for (const k of ['likeHalfLifeDays', 'dislikeHalfLifeDays']) {
      if (a[k] !== undefined) assertNumber(a[k], `affinity.${k}`, { min: 1, max: 3650 });
    }
  }
  if (pack.mood) {
    num('mood');
    if (pack.mood.tauDays !== undefined) assertNumber(pack.mood.tauDays, 'mood.tauDays', { min: 0.1 });
    if (pack.mood.k !== undefined) assertNumber(pack.mood.k, 'mood.k', { min: 0, max: 1 });
  }
  if (pack.caps) {
    num('caps');
    for (const k of ['posMax', 'negMax', 'daily']) {
      if (pack.caps[k] !== undefined) assertNumber(pack.caps[k], `caps.${k}`, { min: 0 });
    }
  }
  if (pack.familiarity) {
    num('familiarity');
    if (pack.familiarity.k !== undefined) assertNumber(pack.familiarity.k, 'familiarity.k', { min: 0 });
    const th = pack.familiarity.thresholds;
    if (th !== undefined) {
      if (!Array.isArray(th) || th.length === 0) throw new Error('pack.json 里 familiarity.thresholds 必须是非空数组');
      th.forEach((v, i) => assertNumber(v, `familiarity.thresholds[${i}]`));
      for (let i = 1; i < th.length; i += 1) {
        if (!(th[i] > th[i - 1])) throw new Error('pack.json 里 familiarity.thresholds 必须严格递增');
      }
    }
  }
  if (pack.budgets) {
    assertKeys(pack.budgets, Object.keys(DEFAULT_PACK.budgets), 'budgets.');
    for (const [k, v] of Object.entries(pack.budgets)) {
      assertNumber(v, `budgets.${k}`, { min: 1, integer: true });
    }
  }
  if (pack.proactive) {
    assertKeys(pack.proactive, Object.keys(DEFAULT_PACK.proactive), 'proactive.');
    // 上限 18：原来是 10、可在 2–18 之间调（app/proactive.py 的注释）。超出范围就是写错了。
    if (pack.proactive.perDay !== undefined) {
      assertNumber(pack.proactive.perDay, 'proactive.perDay', { min: 0, max: 18, integer: true });
    }
    for (const k of ['quietStart', 'quietEnd']) {
      const v = pack.proactive[k];
      if (v === undefined) continue;
      assertNumber(v, `proactive.${k}`, { min: 0, max: 23, integer: true });
    }
    if (pack.proactive.quietStart !== undefined && pack.proactive.quietStart === pack.proactive.quietEnd) {
      // 相等等于「整天不说话」，那不该靠免打扰实现，该把 perDay 设 0。
      throw new Error('pack.json 里 proactive.quietStart 与 quietEnd 不能相同（整天不说话请把 perDay 设 0）');
    }
  }
  if (pack.group) {
    assertKeys(pack.group, Object.keys(DEFAULT_PACK.group), 'group.');
    // 醒着的窗口：60 秒太短（一句话还没说完就走），2 小时太长（等于一直听着）。
    if (pack.group.awakeSeconds !== undefined) {
      assertNumber(pack.group.awakeSeconds, 'group.awakeSeconds', { min: 60, max: 7200, integer: true });
    }
    // 群里主动说话的额度，与私聊 `perDay` 是两个池子（2026-10-31 定）。
    if (pack.group.groupPerDay !== undefined) {
      assertNumber(pack.group.groupPerDay, 'group.groupPerDay', { min: 0, max: 18, integer: true });
    }
    // 群聊单次好感增减的上限（D 批）：群里话多，同一个 +3 等于三倍权重。
    if (pack.group.maxDelta !== undefined) {
      assertNumber(pack.group.maxDelta, 'group.maxDelta', { min: 1, max: 5, integer: true });
    }
  }
  if (pack.identity) {
    assertKeys(pack.identity, Object.keys(DEFAULT_PACK.identity), 'identity.');
    const name = pack.identity.name;
    if (name !== undefined && (typeof name !== 'string' || !name.trim())) {
      throw new Error('pack.json 里 identity.name 必须是非空字符串');
    }
    for (const k of ['alias', 'address']) {
      const v = pack.identity[k];
      if (v !== undefined && typeof v !== 'string') throw new Error(`pack.json 里 identity.${k} 必须是字符串`);
    }
  }
  if (pack.traits) {
    assertKeys(pack.traits, Object.keys(DEFAULT_PACK.traits), 'traits.');
    for (const [k, v] of Object.entries(pack.traits)) {
      assertNumber(v, `traits.${k}`, { min: 0, max: 1 });
    }
  }
  if (pack.levels !== undefined) {
    if (!Array.isArray(pack.levels) || pack.levels.length < 2) throw new Error('pack.json 里 levels 至少两级');
    pack.levels.forEach((v, i) => {
      if (typeof v !== 'string' || !v.trim()) throw new Error(`pack.json 里 levels[${i}] 必须是非空字符串`);
    });
  }
  if (pack.complexity !== undefined) {
    if (!Array.isArray(pack.complexity)) throw new Error('pack.json 里 complexity 必须是数组');
    pack.complexity.forEach((v, i) => assertNumber(v, `complexity[${i}]`, { min: 0, max: 1 }));
  }
  // 跨字段：等级数决定阈值数（每级一个门槛）与概率表长度。
  const levels = pack.levels ?? DEFAULT_PACK.levels;
  const thresholds = pack.familiarity?.thresholds ?? DEFAULT_PACK.familiarity.thresholds;
  const complexity = pack.complexity ?? DEFAULT_PACK.complexity;
  if (thresholds.length !== levels.length - 1) {
    throw new Error(`pack.json 里 thresholds 应有 ${levels.length - 1} 个（等级数 ${levels.length}），实际 ${thresholds.length}`);
  }
  if (complexity.length !== levels.length) {
    throw new Error(`pack.json 里 complexity 应有 ${levels.length} 项（与 levels 对齐），实际 ${complexity.length}`);
  }
  return pack;
}

// 深合并：只覆盖写了的键。
export function mergePack(base, over) {
  const out = JSON.parse(JSON.stringify(base));
  for (const [key, value] of Object.entries(over ?? {})) {
    if (!isObject(value) || !isObject(out[key])) {
      out[key] = Array.isArray(value) ? value.slice() : value;
      continue;
    }
    for (const [k, v] of Object.entries(value)) {
      out[key][k] = Array.isArray(v) ? v.slice() : v;
    }
  }
  return out;
}

export function personaDirOf(root) {
  return join(dirname(root), 'persona');
}

// 读文件；不存在返回 null（= 全用出厂值），JSON 坏了抛（坏了必须看得见）。
export function readPack(personaDir) {
  const file = join(personaDir, 'pack.json');
  let raw;
  try {
    raw = readFileSync(file, 'utf8');
  } catch {
    return { file, pack: null };
  }
  try {
    return { file, pack: validatePack(JSON.parse(raw)) };
  } catch (error) {
    throw new Error(`${file} 读不了：${error.message}`);
  }
}

// 运维覆盖（插件行 config）映射到同一套键上：config 优先于 pack.json。
function overlayFromConfig(config) {
  const over = {};
  const map = {
    injectBudgetChars: ['budgets', 'inject'],
    personBudgetChars: ['budgets', 'person'],
    factsBudgetChars: ['budgets', 'facts'],
    staleBudgetChars: ['budgets', 'stale'],
    appraisalBudgetChars: ['budgets', 'appraisal'],
    halfLifeDays: ['affinity', 'likeHalfLifeDays'],
  };
  for (const [from, [group, key]] of Object.entries(map)) {
    if (config[from] === undefined) continue;
    over[group] = { ...(over[group] || {}), [key]: config[from] };
  }
  return over;
}

// 一次解析：读 → 合并 → 应用到 affinity 层 → 返回生效的数值与来源。
export function resolvePack({ root, config = {}, personaDir } = {}) {
  const dir = personaDir || config.personaDir || personaDirOf(root);
  let read = { file: join(dir, 'pack.json'), pack: null };
  let packError = '';
  try {
    read = readPack(dir);
  } catch (error) {
    // 坏的 pack 不许让聊天停下来：退回出厂值，但要把原因带出去（/memory 与日志都用得上）。
    packError = error.message;
  }
  const merged = mergePack(mergePack(DEFAULT_PACK, read.pack ?? {}), overlayFromConfig(config));
  configure(merged);
  return { numbers: merged, file: read.file, present: Boolean(read.pack), error: packError };
}
