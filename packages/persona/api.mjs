// 人格与记忆包的模块入口（转发层）。
//
// 这个文件回答两件事：
//   1. **包里的这几个模块，现在能不能取到**（ledger / pack / aliases / rotate）；
//   2. 把 `src/context.js` 那张表与「塞什么」的规则转出去。
// 阶段 1（2026-11-10）之前 context() 住在 brain/persona-api.mjs，现在搬进来了——
// 那时在包里放一份 context() 会变成第二份清单，现在它就是唯一那份。
//
// 失败语义（跟线上 brain/persona-api.mjs 一致，调用方不用重复判断）：
//   - 取不到 → 返回 `undefined` 并打一行降级日志，**不抛**；
//   - **失败不写死缓存**：下次调用再试一次（`false` 恒久缓存导致的 503 已经发生过一次）。

import { dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// DSH_HOME 只在这里算一次：brain 侧也从这里取，两处各写一份路径就是漂移的开始。
export const DSH_HOME =
  process.env.DSH_HOME || `${process.env.HOME || '/home/brain'}/.dsh`;

// 「塞哪些文件、第一轮贴什么、超长怎么办」——阶段 1 搬进来的，只有 src/context.js 一处定义。
// 上限也一起从那边来，别在这里再写一个 24000（两个数就是两份真话）。
export {
  FILES,
  INLINE_MAX,
  context,
  expected,
  inlineList,
  missingOf,
  promptLine,
  required,
} from './src/context.js';

// 人格包体检（P7）：把「哪些键是你写的、哪些还是出厂值」摊开；换人格前先跑它。
export { doctor, doctorAt, flatKeys, renderDoctor } from './src/doctor.js';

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
