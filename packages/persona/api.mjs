// 人格与记忆包的模块入口（转发层）。
//
// 这个文件只回答一件事：**包里的这几个模块，现在能不能取到**。
// 它不导出 `context()` —— 「往这一轮上下文里塞什么」还住在 brain/persona-api.mjs，
// 阶段 1 才搬进来。此刻就在包里放一份 context()，等于第二份清单，那是要消灭的病。
//
// 失败语义（跟线上 brain/persona-api.mjs 一致，调用方不用重复判断）：
//   - 取不到 → 返回 `undefined` 并打一行降级日志，**不抛**；
//   - **失败不写死缓存**：下次调用再试一次（`false` 恒久缓存导致的 503 已经发生过一次）。

import { dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// DSH_HOME 只在这里算一次：brain 侧也从这里取，两处各写一份路径就是漂移的开始。
export const DSH_HOME =
  process.env.DSH_HOME || `${process.env.HOME || '/home/brain'}/.dsh`;

// 首轮注入的上限（阶段 1 用得上，这里先导出不消费）。
// 超了只留标题 + 一句「需要时自己 read」，绝不截半句。
export const INLINE_MAX = 24000;

const DIR = dirname(fileURLToPath(import.meta.url));

// 键是模块文件名，值是「模块 | false（试过失败）| 没试过」。
const loaded = new Map();

async function pluginModule(rel, tag) {
  const cached = loaded.get(rel);
  if (cached) return cached;
  try {
    const mod = await import(pathToFileURL(`${DIR}/src/${rel}`).href);
    loaded.set(rel, mod);
    return mod;
  } catch (err) {
    loaded.set(rel, false);
    console.error(`[persona] ${tag} 读不了，这一项降级：${err.message}`);
    return undefined;
  }
}

// 结算（`[[aff ±N 理由]]`）：衰减、阻尼、日累计顶都在包里，调用处不复制一份。
export async function ledger() {
  return pluginModule('ledger.js', '感觉账本');
}

// 人格包的生效数值（pack.json）。
export async function pack() {
  return pluginModule('pack.js', '人格包');
}

// 叫法映射与匹配：Markdown 解析与正则只在包里定义一次。
export async function aliases() {
  return pluginModule('aliases.js', '叫法模块');
}

// 换窗标记的读取与清除：标记格式只在包里定义。
export async function rotate() {
  return pluginModule('rotate.js', '换窗模块');
}

// 只报「取过没有、成功没有」，不报路径以外的细节。
export function pluginState() {
  const modules = {};
  for (const [rel, mod] of loaded) modules[rel] = Boolean(mod);
  return { dir: DIR, modules };
}
