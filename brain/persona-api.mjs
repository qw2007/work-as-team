// 人格与记忆的唯一对外入口（契约见 docs/persona-boundary.md）。
//
// 阶段 1（2026-11-10）之后，这里**只剩转发**：
//   「塞哪些文件、按什么顺序、第一轮贴什么、超长怎么办」全部搬进了 packages/persona/src/context.js，
//   三个模块（账本 / 人格包 / 叫法 / 换窗）本来就住在那边的 src/ 里。
//   这个文件现在的职责是：算出 brain 的根目录、把 root 明确传下去，别的都不写。
//
// 为什么还要留着这一层（而不是让 server.mjs 直接 import 包）：
//   · 包不知道 brain 的目录在哪。`BRAIN_DIR` 是 brain 侧的事实，包不该自己猜；
//   · 包取不到时 brain 还要能说话（`context()` 返回空 + 缺文件清单，不抛），
//     这条降级语义写在调用方这一侧，比写在包里更难漂。
//
// 失败语义：取不到包 → 各项降级并打一行日志，**不抛**；失败不写死缓存（下次再试）。

import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const BRAIN_DIR = dirname(fileURLToPath(import.meta.url));
// 人格文件在这个目录下面。容器里是 /brain（挂载），检出里是 brain/。
const ROOT = process.env.BRAIN_DIR || BRAIN_DIR;

// DSH_HOME 只在这里算一次：server.mjs 也从这里取，两处各写一份路径就是漂移的开始。
export const DSH_HOME =
  process.env.DSH_HOME || join(process.env.HOME || '/home/brain', '.dsh');

// 包的实际位置：profiles 里那个软链指向 /packages/persona（阶段 2 起）。
export const PLUGIN_DIR = join(DSH_HOME, 'profiles', 'node_modules', 'dsh-memory-persona');

let pkg = null;
try {
  pkg = await import(pathToFileURL(join(PLUGIN_DIR, 'api.mjs')).href);
} catch (err) {
  console.error(`[persona] 人格包读不了，注入与结算这一整块降级：${err.message}`);
}

// 上限以包里的为准（那里是「一处定义」的地方）；包没取到就退回同值常量。
export const INLINE_MAX = pkg?.INLINE_MAX || 24000;

const degrade = (tag) => (err) => {
  console.error(`[persona] ${tag} 读不了，这一项降级：${err?.message || err}`);
  return undefined;
};

// 结算（`[[aff ±N 理由]]`）：衰减、阻尼、日累计顶都在包里。
export async function ledger() {
  if (!pkg?.ledger) return undefined;
  try {
    return await pkg.ledger();
  } catch (err) {
    return degrade('感觉账本')(err);
  }
}

// 人格包的生效数值（pack.json）。
export async function pack() {
  if (!pkg?.pack) return undefined;
  try {
    return await pkg.pack();
  } catch (err) {
    return degrade('人格包')(err);
  }
}

// 叫法映射与匹配：Markdown 解析与正则只在包里定义一次。
export async function aliases() {
  if (!pkg?.aliases) return undefined;
  try {
    return await pkg.aliases();
  } catch (err) {
    return degrade('叫法模块')(err);
  }
}

// 换窗标记：格式只在包里定义，server 的写回前消费走它。
export async function rotate() {
  if (!pkg?.rotate) return undefined;
  try {
    return await pkg.rotate();
  } catch (err) {
    return degrade('换窗模块')(err);
  }
}

export function pluginState() {
  const state = pkg?.pluginState?.() || { dir: PLUGIN_DIR, modules: {} };
  return { ...state, api: Boolean(pkg) };
}

// 下面这些是「一张表」派生的东西，值全部来自包；这一层只把 root 传下去。

export const required = () => pkg?.required?.() || [];
export const expected = () => pkg?.expected?.() || [];
export const inlineList = (peopleRel, opts = {}) => pkg?.inlineList?.(peopleRel, opts) || [];
export const promptLine = (peopleRel, opts = {}) => pkg?.promptLine?.(peopleRel, opts) || '';

// 这一轮往上下文里塞什么。包没取到 → 空内容 + 缺文件清单（她还能说话，只是没有人格）。
export function context({ peopleRel, group = false, unlocked = false, first = true } = {}) {
  if (!pkg?.context) {
    return { text: '', files: [], truncated: [], missing: required(), chars: 0 };
  }
  return pkg.context({ peopleRel, group, unlocked, first, root: ROOT });
}

// 给 /health 用：缺哪些文件。root 由这边给，包不猜 brain 的目录。
export function missingOf(rels) {
  if (!pkg?.missingOf) return [];
  return pkg.missingOf(rels, { root: ROOT });
}
