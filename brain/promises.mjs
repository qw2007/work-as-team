// 承诺账本：一行一条 JSONL。字段与规矩见 docs/bot-backlog.md 第 14 条。
//
// 为什么账本在 brain、而不是在 app：这是「她欠了谁一句话」，属于她的运行时记忆
// （`memory/` 与 `persona/appraisal.md` 同级：不入库、但在记忆快照里、可 --restore 救回来）。
// 为什么兑现不在这里：插件只在一次 `/ask` 里活着，没有时钟；到点开口是 app 的 `proactive.tick()`。
//
// 这个文件只做纯读写，不判断「用户这句算不算回答」——那是语义判断，必错。
// 只认三件事：`done` 标记、`ttl_h` 超时、`asked` 次数。

import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import path from 'node:path';

export const LEDGER = path.join('memory', 'promises.jsonl');
export const KINDS = new Set(['promise', 'followup']);
export const DAILY_CAP = 3;
// 追问按「一种 intent 一个上限」卡，不是跟承诺抢同一个 3 条：追问问的是「他有没有回我」，
// 跟「我欠他一句结果」是两回事，混在一个额度里会让「今天问了三次」把承诺挤掉。
export const FOLLOWUP_CAP = 5;
export const MAX_MATTER = 200;
const DEFAULT_TTL_H = 24;
const DEFAULT_DUE_H = { promise: 2, followup: 3 };
const HOUR = 3600 * 1000;
const DAY = 24 * HOUR;
const CST = 8 * HOUR;

export const fileOf = (root) => path.join(root, LEDGER);

const ms = (iso) => {
  const t = Date.parse(iso);
  return Number.isFinite(t) ? t : NaN;
};

// 北京时间当天 0 点（「一天最多记 3 条」按人的一天算，不按 UTC）
const cstDayStart = (now) => Math.floor((now + CST) / DAY) * DAY - CST;

export function parse(text) {
  const rows = [];
  let bad = 0;
  for (const line of String(text || '').split('\n')) {
    const t = line.trim();
    if (!t) continue;
    try {
      const row = JSON.parse(t);
      if (row && typeof row === 'object' && row.id) rows.push(row);
      else bad += 1;
    } catch {
      bad += 1; // 坏行不炸整个账本：她自己也可能写坏一行
    }
  }
  return { rows, bad };
}

export function load(root) {
  const file = fileOf(root);
  if (!existsSync(file)) return { rows: [], bad: 0, file };
  return { ...parse(readFileSync(file, 'utf8')), file };
}

function rewrite(file, rows) {
  mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  writeFileSync(tmp, rows.map((r) => JSON.stringify(r)).join('\n') + '\n', 'utf8');
  renameSync(tmp, file); // 原子替换：写一半断掉也不会留下半个账本
}

const expired = (row, now) => {
  const born = ms(row.created_at);
  const ttl = Number(row.ttl_h) || DEFAULT_TTL_H;
  return Number.isFinite(born) && born + ttl * HOUR < now;
};

export const pending = (rows, now = Date.now()) => rows.filter((r) => !r.done && !expired(r, now));

export const due = (rows, now = Date.now()) =>
  pending(rows, now).filter((r) => !(ms(r.due_at) > now));

// 「同一件事只记一条」不能靠字符串相等：她换个说法就是另一条，然后同一件事问两遍
// （2026-11-07 真机：19:38 和 19:39 连着发了两句几乎一样的追问，因为原话被改写了两次）。
// 归一到「去掉标点与空白」再比 bigram 重合率；短句（<6 字）不做模糊匹配，免得「谢谢」吞掉「谢了」。
const norm = (s) => String(s || '').replace(/[\s\p{P}\p{S}]/gu, '');
const grams = (s) => {
  const out = new Set();
  for (let i = 0; i < s.length - 1; i += 1) out.add(s.slice(i, i + 2));
  return out;
};
const similar = (a, b) => {
  const x = norm(a);
  const y = norm(b);
  if (!x || !y) return false;
  if (x === y) return true;
  if (Math.min(x.length, y.length) < 6) return false;
  const A = grams(x);
  const B = grams(y);
  if (!A.size || !B.size) return false;
  let hit = 0;
  for (const g of A) if (B.has(g)) hit += 1;
  return hit / Math.max(A.size, B.size) >= 0.6;
};

export function add(root, { chat, kind = 'promise', matter, dueAt = '', ttlH, now = Date.now() } = {}) {
  const text = String(matter || '').trim().replace(/\s+/g, ' ');
  if (!text) throw new Error('matter 不能为空');
  if (text.length > MAX_MATTER) throw new Error(`matter 超过 ${MAX_MATTER} 字`);
  if (!KINDS.has(kind)) throw new Error(`kind 只能是 ${[...KINDS].join('/')}`);
  const who = String(chat || '').trim();
  if (!who) throw new Error('chat 不能为空');
  const dueMs = dueAt ? ms(dueAt) : now + DEFAULT_DUE_H[kind] * HOUR;
  if (!Number.isFinite(dueMs)) throw new Error(`due_at 解析不了：${dueAt}`);

  const { rows, file } = load(root);
  const dup = pending(rows, now).find((r) => r.chat === who && similar(r.matter, text));
  if (dup) return { row: dup, dup: true, file }; // 同一件事只记一条
  const todayRows = rows.filter((r) => r.chat === who && (ms(r.created_at) || 0) >= cstDayStart(now));
  const cap = kind === 'followup' ? FOLLOWUP_CAP : DAILY_CAP;
  const used = todayRows.filter((r) => (r.kind || 'promise') === kind).length;
  if (used >= cap) {
    throw new Error(`今天已经记了 ${used} 条${kind === 'followup' ? '追问' : '承诺'}，上限 ${cap}`);
  }

  const row = {
    id: randomUUID().slice(0, 8),
    chat: who,
    kind,
    matter: text,
    due_at: new Date(dueMs).toISOString(),
    ttl_h: Number(ttlH) || DEFAULT_TTL_H,
    created_at: new Date(now).toISOString(),
    asked: 0,
    done: false,
  };
  rewrite(file, [...rows, row]);
  return { row, dup: false, file };
}

export function markDone(root, id, now = Date.now()) {
  const { rows, file } = load(root);
  const row = rows.find((r) => r.id === String(id || ''));
  if (!row) return { ok: false, file };
  if (!row.done) {
    row.done = true;
    row.done_at = new Date(now).toISOString();
    // 追问只许一次：问过就算 done。`asked` 只是观察窗的读数，不参与任何判定。
    if (row.kind === 'followup') row.asked = (Number(row.asked) || 0) + 1;
    rewrite(file, rows);
  }
  return { ok: true, row, file };
}

// 唯一的一处自检：`node brain/promises.mjs`。非平凡逻辑（解析、去重、上限、超时）不能只靠读代码。
const isMain = process.argv[1] && process.argv[1].endsWith('promises.mjs');
if (isMain) {
  const { mkdtempSync } = await import('node:fs');
  const os = await import('node:os');
  const assert = (await import('node:assert/strict')).default;
  const root = mkdtempSync(path.join(os.tmpdir(), 'promises-'));
  const now = Date.now();

  assert.deepEqual(parse('{"id":"a"}\n坏行\n\n{"no":"id"}\n'), {
    rows: [{ id: 'a' }],
    bad: 2,
  });
  const { row } = add(root, { chat: 'u1', matter: '那个报错最后修好了吗', now });
  assert.equal(row.kind, 'promise');
  assert.equal(due(load(root).rows, now).length, 0, '两小时后才到期');
  assert.equal(due(load(root).rows, now + 3 * HOUR).length, 1);
  assert.equal(add(root, { chat: 'u1', matter: '那个报错最后修好了吗', now }).dup, true, '同一件事只记一条');
  // 换个说法也是同一件事：真机那次两句追问就是这么连发两遍的。
  assert.equal(
    add(root, { chat: 'u1', matter: '那个报错最后修好了没有？', now }).dup,
    true,
    '改了标点与措辞仍算同一件事',
  );
  assert.equal(add(root, { chat: 'u1', matter: '另一件事', now }).dup, false);
  add(root, { chat: 'u1', matter: '第三件事', now });
  assert.throws(() => add(root, { chat: 'u1', matter: '第四件事', now }), /上限 3/, '一天最多 3 条');
  assert.throws(() => add(root, { chat: 'u1', kind: 'nonsense', matter: 'x' }), /kind/);
  assert.equal(markDone(root, row.id).ok, true);
  assert.equal(pending(load(root).rows, now).length, 2, 'done 的不再算待办');
  assert.equal(
    add(root, { chat: 'u2', matter: '周末去不去仙林湖，回来问他感觉怎么样', now }).dup,
    false,
    '不同的人不互相吞',
  );
  const ask = add(root, { chat: 'u3', kind: 'followup', matter: '问一下他那个方案定没定', now });
  assert.equal(ask.row.kind, 'followup');
  markDone(root, ask.row.id);
  const asked = load(root).rows.find((r) => r.id === ask.row.id);
  assert.equal(asked.asked, 1, '追问只许一次：问过 asked=1 且 done');
  // 追问走自己的额度（5 条），不跟承诺抢那 3 条。
  for (let i = 1; i <= FOLLOWUP_CAP; i += 1) {
    assert.equal(add(root, { chat: 'u5', kind: 'followup', matter: `追问 ${i}`, now }).row.kind, 'followup');
  }
  assert.throws(() => add(root, { chat: 'u5', kind: 'followup', matter: '第六条', now }), /上限 5/,
    '追问一天最多 5 条');
  assert.equal(add(root, { chat: 'u5', matter: '同一个人也能记承诺', now }).dup, false,
    '追问额度用光不影响承诺额度');
  const old = add(root, { chat: 'u2', matter: '过期的', ttlH: 1, now: now - 5 * HOUR });
  assert.equal(pending(load(root).rows, now).some((r) => r.id === old.row.id), false, 'ttl 过了自动作废');
  console.log('promises.mjs 自检通过');
}
