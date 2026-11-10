// 人格与记忆的唯一对外入口（契约见 docs/persona-boundary.md）。
//
// 这个文件的职责只有一件事：把「她是谁、她记得什么」从 brain 的传输逻辑里切出来。
// brain 只该问三句话：
//   context({ peopleRel, group, unlocked, first })  —— 这一轮往模型上下文里塞什么
//   rotate()                                        —— 这一轮要不要换窗
//   ledger() / pack() / aliases()                   —— 结算、生效数值、叫法
// 至于「塞哪些文件、按什么顺序、超长怎么办」，都在这里，不许在调用处再写一份。
//
// 现在模块还是从 $DSH_HOME/profiles/node_modules/dsh-memory-persona 里取的（插件线的仓库），
// 阶段 2 会随包搬进 packages/persona/，届时只需要改 PLUGIN_DIR 的解析与文件位置，
// brain/server.mjs 一行不用动——这就是这一步存在的理由。
//
// 失败语义（写死在这里，调用方不用重复判断）：
//   - 读不到插件 → 对应能力降级（结算/换窗不做，/persona、/aliases 报 503），**不抛**；
//   - 缺文件 → 跳过并在 files 里标 missing，**不抛**（少一份档案也要能说话）；
//   - 缓存里失败过可以重试：装/换插件之后不重启也能恢复（`false` 恒久缓存是已发生过的故障）。

import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { inlineList, promptLine } from './persona-wiring.mjs';

const BRAIN_DIR = dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.BRAIN_DIR || BRAIN_DIR;
// DSH_HOME 只在这里算一次：server.mjs 也从这里取，两处各写一份路径就是漂移的开始。
export const DSH_HOME =
  process.env.DSH_HOME || join(process.env.HOME || '/home/brain', '.dsh');

export const PLUGIN_DIR = join(DSH_HOME, 'profiles', 'node_modules', 'dsh-memory-persona');

// 首轮注入的上限：AGENTS.md 约 10 KB，加 voice/state/人物档案通常 20 KB 上下。
// 超了就只留标题 + 一句「需要时自己 read」，绝不截半句（截半句比不贴更糟）。
export const INLINE_MAX = 24000;

// 一次加载、失败可重试。键是插件里的相对路径，值是「模块 | false（试过失败）| null（没试过）」。
const loaded = new Map();

async function pluginModule(rel, tag) {
  if (loaded.has(rel)) {
    const cached = loaded.get(rel);
    if (cached) return cached;
    // 上次失败过：再试一次。换插件/装插件之后不必重启（曾经把 false 恒久缓存住，
    // 表现是 /alias-match 永远 503，而日志里只有一行很旧的话）。
  }
  try {
    const mod = await import(pathToFileURL(join(PLUGIN_DIR, 'src', rel)).href);
    loaded.set(rel, mod);
    return mod;
  } catch (err) {
    loaded.set(rel, false);
    console.error(`[persona] ${tag} 读不了，这一项降级：${err.message}`);
    return undefined;
  }
}

// 结算（`[[aff ±N 理由]]`）。衰减、阻尼、日累计顶都在插件里，我们不复制一份。
export async function ledger() {
  return pluginModule('ledger.js', '感觉账本');
}

// 人格包的生效数值（pack.json）：主动开口的频率与作息写在人格里，执行留在 app。
export async function pack() {
  return pluginModule('pack.js', '人格包');
}

// 叫法映射与匹配：Markdown 的解析与正则只在插件里定义，这边不自己拆一份。
export async function aliases() {
  return pluginModule('aliases.js', '叫法模块');
}

// 换窗标记：`bot-sessions.json` 只有 server.mjs 一个读写方，插件自己删 key 会被同一轮写回覆盖，
// 所以标记必须由这里消费；标记格式也只在插件里定义。
export async function rotate() {
  return pluginModule('rotate.js', '换窗模块');
}

export function pluginState() {
  const rows = {};
  for (const [rel, mod] of loaded) rows[rel] = Boolean(mod);
  return { dir: PLUGIN_DIR, modules: rows };
}

function readBrain(rel) {
  try {
    const body = readFileSync(join(ROOT, rel), 'utf8').trim();
    return body || null;
  } catch {
    return null;
  }
}

// 这一轮往上下文里塞什么。
// first=true（会话第一轮）才贴正文；后续轮只给一句「已经在你上文里，别为了确认再去读」——
// 内容贴了还叫她先读一遍等于白贴，而每轮重复灌 20 KB 是拿延迟换更差的输入。
export function context({ peopleRel, group = false, unlocked = false, first = true } = {}) {
  const opts = { group, unlocked };
  const text = promptLine(peopleRel, { ...opts, inlined: first });
  if (!first) return { text, files: [], truncated: [], missing: [] };

  const files = [];
  const truncated = [];
  const missing = [];
  let used = 0;
  const parts = [];
  for (const rel of inlineList(peopleRel, opts)) {
    const body = readBrain(rel);
    if (!body) {
      missing.push(rel);
      continue;
    }
    if (used + body.length > INLINE_MAX) {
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

// 给 /health 用：缺哪些必读文件、这次注入被砍了几份。
// 「缺」不算进程故障，但必须变成一条可查的事实——静默比崩溃难发现。
export function missingOf(rels) {
  return rels.filter((rel) => !existsSync(join(ROOT, rel)));
}
