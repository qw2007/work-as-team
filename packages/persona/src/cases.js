// 她学到的裁判案例（P8）：appraisal.md 是人定的规矩，这里是 AI 追加的案例。
//
// 为什么单独一个文件而不是往 appraisal.md 里写：那是 §1 总判据的锚，AI 一改，
// 「她」就开始随对话漂 —— 这正是防驯化的上游（设计文档 §11.5）。
// 删掉这个文件 = 回到基线，所以它是可回滚的。
//
// 为什么一行带分值：案例的价值是「这类事算 +2 还是 0」，去掉数字就只剩故事。

import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const CASE_LIMIT_PER_DAY = 3
export const MAX_CASES_IN_PROMPT = 5
export const CASE_FILE = 'appraisal.learned.md'

// 一行：- 2026-10-30 +2 他花十分钟解释为什么不该让模型改文件 | 依据：他不是在使唤，是在教
const LINE = /^-\s*(\d{4}-\d{2}-\d{2})\s+([+-]?\d+)\s+(.*)$/
const HEADER = [
  '# 她学到的裁判案例',
  '',
  'AI 只能往这个文件追加，不能改 `appraisal.md`。一行一条，日上限 3 条。',
  '删掉这个文件 = 回到基线（人定的规矩仍在 `appraisal.md` 里）。',
  '',
].join('\n')

const dayOf = (ms) => new Date(ms).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })

export function parseCase(line) {
  const m = LINE.exec(String(line).trim())
  if (!m) return null
  return { date: m[1], delta: Number(m[2]), text: m[3].trim() }
}

export function readCases(memoryDir) {
  try {
    return readFileSync(join(memoryDir, CASE_FILE), 'utf8')
      .split(/\r?\n/)
      .map(parseCase)
      .filter(Boolean)
  } catch {
    return []
  }
}

export function countToday(cases, day) {
  return cases.filter((c) => c.date === day).length
}

// 追加一条。不接受就明说为什么 —— 静默失败是这套记忆里最难查的一类 bug。
export function appendCase({ memoryDir, delta, event, reason = '', at = Date.now() }) {
  const score = Number(delta)
  if (!Number.isInteger(score) || score < -5 || score > 5) {
    return { ok: false, count: 0, line: '', message: '分值要是 -5 到 5 之间的整数，这次没写。' }
  }
  const text = String(event ?? '').trim()
  if (!text) return { ok: false, count: 0, line: '', message: '要说清是什么事，这次没写。' }

  const file = join(memoryDir, CASE_FILE)
  const existing = existsSync(file) ? readFileSync(file, 'utf8').split(/\r?\n/) : []
  const day = dayOf(at)
  const todayCount = countToday(existing.map(parseCase).filter(Boolean), day)
  if (todayCount >= CASE_LIMIT_PER_DAY) {
    return {
      ok: false,
      count: todayCount,
      line: '',
      message: `今天已经学了 ${todayCount} 条，到上限了（${CASE_LIMIT_PER_DAY} 条/天）。真觉得重要就只说给自己听，别写了。`,
    }
  }

  const why = String(reason ?? '').trim()
  const line = `- ${day} ${score > 0 ? '+' : ''}${score} ${text}${why ? ` | 依据：${why}` : ''}`
  const body = existing.length && existing.some((l) => l.trim()) ? existing.join('\n') : HEADER
  const sep = body.endsWith('\n') || body === '' ? '' : '\n'
  try {
    mkdirSync(memoryDir, { recursive: true })
    writeFileSync(file, `${body}${sep}${line}\n`, 'utf8')
  } catch (error) {
    return { ok: false, count: todayCount, line: '', message: `案例写不进去（${error.code || error.message}），这次没记。` }
  }
  return { ok: true, count: todayCount + 1, line, message: `记下这一条：${line.slice(2)}（今天第 ${todayCount + 1}/${CASE_LIMIT_PER_DAY} 条）` }
}

// 进 prompt 的那几行：从新的往前取，装不下就一条都不放。
export function renderCases(cases, budget = 300) {
  if (!budget || !cases?.length) return []
  const picked = cases.slice(-MAX_CASES_IN_PROMPT)
  const lines = []
  for (let i = picked.length - 1; i >= 0; i -= 1) {
    const c = picked[i]
    const one = `- ${c.date} ${c.delta > 0 ? '+' : ''}${c.delta} ${c.text}`
    const next = [...lines, one]
    if (next.join('\n').length > budget) break
    lines.unshift(one)
  }
  return lines.length ? ['[案例] 你自己记下的（不是人定的规矩）：', ...lines] : []
}
