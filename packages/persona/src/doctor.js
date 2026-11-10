// 人格包体检（P7）。换一套人格时最容易犯的错不是写错值，而是**漏写一个键**：
// `pack.json` 缺哪个键就用出厂值，静默生效——于是新人格带着旧数值说话，谁也看不出为什么。
// 这个模块只做一件事：把「哪些键是你写的、哪些键还是出厂值」逐条摊开，顺带查必填文件与名单。
//
// 只读，不改任何文件；不通过也不抛（体检报告本身要能打印出来）。

import { existsSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

import { DEFAULT_PACK } from './affinity.js';
import { readPack } from './pack.js';
import { SEED_FILE, readSeed } from './seed.js';
import { CASE_FILE, readCases } from './cases.js';
import { FILES } from './context.js';
import { readPersona, viewOf } from './state.js';

// 每个人当前的「好感 / 熟悉度 / 档位」——只读展示，**这里不是修改入口**。
// 修改分两种：人定的（名单 rank/note、规矩 appraisal.md）走 `scripts/persona-pack.sh` 与文件；
// 时间定的（好感分数）只能由对话里的 `[[aff ±N 理由]]` 结算，手改会把「她的感觉」变成人设参数。
const peopleView = (peopleDir, favorites) => {
  let names = [];
  try {
    names = readdirSync(peopleDir).filter((f) => f.endsWith('.md')).sort();
  } catch {
    return [];
  }
  const now = Date.now();
  return names.map((f) => {
    const qq = f.replace(/\.md$/, '');
    const { fields } = readPersona(join(peopleDir, f), now);
    const rank = (favorites ?? []).find((x) => x.qq === qq)?.rank ?? null;
    const v = viewOf(fields, now, rank);
    return {
      qq,
      affinity: v.affinity,
      familiarity: v.familiarity,
      level: v.level,
      effortLevel: v.effortLevel,
      favoriteRank: v.favoriteRank,
      turns: v.turns,
      lastSeen: v.lastSeen,
    };
  });
};

// 把嵌套对象摊成 `a.b.c` → 值。数组当叶子（thresholds / complexity / levels 要看整体）。
export const flatKeys = (obj, prefix = '') =>
  Object.entries(obj).flatMap(([k, v]) =>
    v && typeof v === 'object' && !Array.isArray(v) ? flatKeys(v, `${prefix}${k}.`) : [[`${prefix}${k}`, v]],
  );

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

/**
 * @param {{brainRoot?: string, personaDir?: string, memoryDir?: string}} opts
 *   `brainRoot` 是 brain 根（线上 `/brain`）：`FILES` 里的 rel 都相对它。
 *   默认 `persona = brainRoot/persona`、`memory = brainRoot/memory`。
 * @returns {{packFile: string, present: boolean, error: string,
 *   keys: Array<{key: string, value: any, factory: any, source: 'file'|'factory'}>,
 *   missingInFile: string[], requiredMissing: string[], expectedMissing: string[],
 *   seed: {file: string, present: boolean, error: string, allowed: number, favorites: number},
 *   learned: {file: string, count: number}, warnings: string[]}}
 */
export function doctor({ brainRoot = 'brain', personaDir, memoryDir } = {}) {
  // 三处路径各自给默认值：`FILES` 的 rel 相对 **brain 根**（含 `memory/...`），
  // 而「人格目录是记忆目录的兄弟」是另一条约定——两者混用会把好文件报成缺失。
  const brain = brainRoot;
  const dir = personaDir || join(brain, 'persona');
  const mem = memoryDir || join(brain, 'memory');
  const warnings = [];

  let error = '';
  let pack = null;
  let packFile = join(dir, 'pack.json');
  try {
    const read = readPack(dir);
    pack = read.pack;
    packFile = read.file;
  } catch (e) {
    // 坏的 pack 只报告，不抛：报告里必须留得下原因。
    error = e.message;
  }

  const factory = flatKeys(DEFAULT_PACK);
  const own = new Map(flatKeys(pack ?? {}));
  const keys = factory.map(([key, value]) => ({
    key,
    value: own.has(key) ? own.get(key) : value,
    factory: value,
    source: own.has(key) ? 'file' : 'factory',
  }));
  const known = new Set(factory.map(([k]) => k));
  for (const [key, value] of own) {
    if (!known.has(key)) keys.push({ key, value, factory: undefined, source: 'file' });
  }
  const missingInFile = keys.filter((k) => k.source === 'factory').map((k) => k.key);

  if (!pack) {
    warnings.push(`没有 ${packFile}——整套数值都是出厂值，换人格前至少把 identity 与 traits 写上`);
  } else if (missingInFile.includes('identity.name')) {
    // 身份缺了就自称出厂名，这是换人时最刺眼的一种漏。
    warnings.push(`pack.json 没写 identity.name，她仍会自称「${DEFAULT_PACK.identity.name}」`);
  }
  if (error) warnings.push(`pack.json 读不了：${error}（现在是整套出厂值）`);

  const requiredMissing = [];
  const expectedMissing = [];
  for (const f of FILES) {
    if (existsSync(join(brain, f.rel))) continue;
    if (f.level === 'required') requiredMissing.push(f.rel);
    else expectedMissing.push(f.rel);
  }
  if (requiredMissing.length) warnings.push(`必填文件缺失：${requiredMissing.join('、')}`);

  const seedRead = readSeed(dir);
  if (seedRead.error) warnings.push(seedRead.error);
  if (!seedRead.present) warnings.push(`没有 ${SEED_FILE}——名单为空，谁都不是「最要紧的那个」`);

  const cases = readCases(mem);
  return {
    packFile,
    present: Boolean(pack),
    error,
    keys,
    missingInFile,
    requiredMissing,
    expectedMissing,
    seed: {
      file: seedRead.file,
      present: seedRead.present,
      error: seedRead.error,
      allowed: seedRead.seed.allowed.length,
      favorites: seedRead.seed.favorites.length,
    },
    learned: { file: join(mem, CASE_FILE), count: cases.length },
    people: peopleView(join(mem, 'people'), seedRead.seed.favorites),
    warnings,
  };
}

const show = (v) => (Array.isArray(v) ? `[${v.join(', ')}]` : typeof v === 'string' ? v : JSON.stringify(v));

/** 把报告排成人能读的几段（CLI 直接用）。 */
export function renderDoctor(report) {
  const out = [];
  out.push(`人格包：${report.packFile}（${report.present ? '有' : '没有'}）`);
  const own = report.keys.filter((k) => k.source === 'file');
  out.push(`数值：文件里写了 ${own.length} / ${report.keys.length} 个键，其余用出厂值`);
  out.push('');
  out.push('键                                值                     来源');
  for (const k of report.keys) {
    const flag = k.source === 'file' ? '文件' : k.factory === undefined ? '文件(未知键)' : '出厂';
    const changed = k.source === 'file' && !same(k.value, k.factory) ? ' *' : '';
    out.push(`  ${k.key.padEnd(32)}${show(k.value).slice(0, 20).padEnd(22)}${flag}${changed}`);
  }
  out.push('');
  out.push(`名单：${report.seed.file}（${report.seed.present ? '有' : '没有'}）允许 ${report.seed.allowed} 人、最喜欢 ${report.seed.favorites} 人`);
  out.push(`她学到的案例：${report.learned.count} 条（${report.learned.file}）`);
  if (report.people?.length) {
    // 只读：分数是对话结算出来的，不是人设参数（要改也只能改规矩与名单）。
    out.push('');
    out.push('她记得的人（好感 / 熟悉度 / 档位，只读）：');
    for (const p of report.people) {
      const rank = p.favoriteRank ? `#${p.favoriteRank}` : '—';
      out.push(
        `  ${p.qq.padEnd(12)}好感 ${String(p.affinity).padStart(6)}  熟悉 ${String(p.familiarity).padStart(4)}  ` +
          `${p.level}/${p.effortLevel}  名单 ${rank}  聊过 ${p.turns} 次`,
      );
    }
  }
  if (report.expectedMissing.length) out.push(`期望但缺（只降级）：${report.expectedMissing.join('、')}`);
  if (report.warnings.length) {
    out.push('');
    out.push('要注意：');
    for (const w of report.warnings) out.push(`  - ${w}`);
  } else {
    out.push('');
    out.push('没有要注意的。`*` = 与出厂值不同。');
  }
  return out.join('\n');
}

// 读一个包目录做体检（导入前验证用）：`dir` 是 persona 目录，兄弟目录是记忆目录。
export function doctorAt(dir) {
  return doctor({ brainRoot: join(dir, '..'), personaDir: dir, memoryDir: join(dir, '..', 'memory') });
}
