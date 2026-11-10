// P2 验收：账本是纯函数，所以这些断言全部脱模型、脱文件、脱网络。
// 跑法：npm test  （= node --test test/）
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  DAY, AFFINITY, CAPS, applyEvent, decayAffinity, moodAt, dampen,
  familiarityOf, levelOf, complexityProbability, capDaily, capSingle,
  affinityShift, effortLevelOf,
} from '../src/affinity.js';

const T0 = Date.UTC(2026, 0, 1);
const day = (n) => T0 + n * DAY;

test('20 条剧本化事件：分数始终在 ±100 内，日累计不超过 ±15', () => {
  const script = [
    [0, 3], [0, 2], [1, 1], [2, -5], [3, 2],
    [4, 1], [4, 3], [5, -2], [6, 2], [7, 1],
    [8, 3], [9, -5], [9, -4], [10, 2], [11, 1],
    [12, 3], [13, 2], [14, -3], [15, 1], [16, 2],
  ];
  let person = { affinity: 0 };
  let lastDay = -1;
  let todaySum = 0;

  for (const [d, base] of script) {
    if (d !== lastDay) { todaySum = 0; lastDay = d; }
    person = applyEvent(person, { at: day(d), base, todaySum });
    todaySum += person.delta;

    assert.ok(person.affinity >= AFFINITY.min && person.affinity <= AFFINITY.max,
      `第 ${d} 天之后好感越界：${person.affinity}`);
    assert.ok(Math.abs(person.delta) <= CAPS.negMax,
      `单次增量越界：${person.delta}`);
    assert.ok(Math.abs(todaySum) <= CAPS.daily,
      `第 ${d} 天日累计越界：${todaySum}`);
  }
});

test('缓冲：好感 90 的人挨同一下 −5，掉幅明显小于好感 30 的人', () => {
  const hot = { affinity: 90, mood: 90, moodTs: T0, lastSeen: T0 };
  const cold = { affinity: 30, mood: 30, moodTs: T0, lastSeen: T0 };

  const a = applyEvent(hot, { at: T0, base: -5 });
  const b = applyEvent(cold, { at: T0, base: -5 });

  assert.ok(a.delta < 0 && b.delta < 0, '这一下应该都是掉分');
  // k=0.6 时实测 = (1−0.18)/(1−0.54) ≈ 1.78 倍。
  // 注：设计文档 §9 P2 行原来写的「≥3 倍」与 §6.5 的 k=0.6 不自洽（3 倍要 k≈0.83，
  // 而 k 那么高会让 100 分的人几乎打不动，正是 §6.6 要防的驯化洞）。此处按 k=0.6 断言。
  const ratio = b.delta / a.delta;
  assert.ok(ratio >= 1.7, `掉幅比只有 ${ratio.toFixed(2)} 倍，缓冲没生效`);
});

test('单次硬顶：正 +3 / 负 −5，不对称是刻意的', () => {
  assert.equal(capSingle(10), CAPS.posMax);
  assert.equal(capSingle(-10), -CAPS.negMax);
  assert.equal(capSingle(2), 2);
});

test('日累计硬顶：到线之后只放剩余额度', () => {
  assert.equal(capDaily(3, 14), 1);
  assert.equal(capDaily(-5, -13), -2);
  assert.equal(capDaily(1, 0), 1);
});

test('遗忘曲线：喜欢 30 天减半，讨厌 60 天减半，衰减到 1 以下归零', () => {
  assert.equal(decayAffinity(40, T0, day(30)), 20);
  assert.equal(decayAffinity(-40, T0, day(60)), -20);
  assert.equal(decayAffinity(1, T0, day(365)), 0);
});

test('mood 是滞后态：affinity 跳到 90 时它还在慢慢追', () => {
  assert.equal(moodAt(60, 90, T0, T0), 60);
  const afterTau = moodAt(60, 90, T0, day(3));
  assert.ok(Math.abs(afterTau - 78.96) < 0.05, `过了 1τ 应该到 78.96，实际 ${afterTau}`);
});

test('阻尼公式：|mood|=90 时只剩 46%，=30 时剩 82%', () => {
  assert.equal(dampen(5, 90), 2.3);
  assert.equal(dampen(5, 30), 4.1);
});

test('熟悉度：累计正事件 + 10*ln(1+天数)，只升不降', () => {
  const early = familiarityOf(0, T0, day(1));
  const late = familiarityOf(0, T0, day(90));
  assert.ok(early > 0 && late > early, '认识越久越熟');

  const withEvents = familiarityOf(60, T0, T0);
  assert.equal(withEvents, 60, '当天认识 + 累计 60 分 = 60');
});

test('升阶：分数够但近 7 天互动不够，压一级', () => {
  assert.equal(levelOf(60, 2), 3);
  assert.equal(levelOf(60, 1), 2);
  assert.equal(levelOf(5, 2), 0);
  assert.equal(levelOf(9999, 2), 4);
});

test('复杂度是概率提升：陌生人 5%，老熟人 85%', () => {
  assert.equal(complexityProbability(0), 0.05);
  assert.equal(complexityProbability(4), 0.85);
  assert.equal(complexityProbability(99), 0.85, '越界不炸');
});

// 2026-10-30：好感从「不参与」改成 ±2 档的修正 —— 熟悉度算投入，好感算意愿。
test('好感修正档位：±30 / ±60 / ±70 分段，0 附近不生效', () => {
  assert.equal(affinityShift(0), 0);
  assert.equal(affinityShift(29), 0, '还没到「有点喜欢」就不改档');
  assert.equal(affinityShift(30), 1);
  assert.equal(affinityShift(69), 1);
  assert.equal(affinityShift(70), 2);
  assert.equal(affinityShift(-29), 0);
  assert.equal(affinityShift(-30), -1);
  assert.equal(affinityShift(-60), -2);
  assert.equal(affinityShift(-100), -2);
});

test('修正后仍夹在 0..4，且 pinned 永远顶格', () => {
  assert.equal(effortLevelOf({ level: 0, affinity: -80 }), 0, '压到底也不出 0');
  assert.equal(effortLevelOf({ level: 4, affinity: 100 }), 4, '提到底也不出 4');
  assert.equal(effortLevelOf({ level: 0, affinity: 80 }), 2, '刚认识但很喜欢 → 两档用心');
  assert.equal(effortLevelOf({ level: 4, affinity: -80 }), 2, '认识三年但现在很烦 → 掉两档');
  assert.equal(effortLevelOf({ level: 1, affinity: 0, pinned: true }), 4, '唯一那个永远顶格');
  assert.equal(effortLevelOf({ level: 4, affinity: -100, pinned: true }), 4, 'pinned 压不下来');
});

test('同一个熟悉度下，用心程度随好感拉开（0.05 – 0.40，陌生人不封顶）', () => {
  assert.equal(complexityProbability(effortLevelOf({ level: 0, affinity: -100 })), 0.05);
  assert.equal(complexityProbability(effortLevelOf({ level: 0, affinity: 0 })), 0.05);
  assert.equal(complexityProbability(effortLevelOf({ level: 0, affinity: 40 })), 0.2);
  assert.equal(complexityProbability(effortLevelOf({ level: 0, affinity: 90 })), 0.4);
  assert.ok(
    complexityProbability(effortLevelOf({ level: 3, affinity: 90 })) >
      complexityProbability(effortLevelOf({ level: 3, affinity: -90 })),
    '熟人也分亲疏',
  );
});
