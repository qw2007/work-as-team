// server.mjs 只认这一个文件：它不该知道 people 文件的格式，也不该复制衰减/阻尼的算式。
// 导入失败就什么都不做 —— 账本坏了不许影响聊天。

import { existsSync } from 'node:fs'
import { join } from 'node:path'

import { isGroupChat, speakerOf } from './chat.js'
import { resolvePack } from './pack.js'
import { applyNote, readPersona, touch, viewOf } from './state.js'

// 群聊里 `chat` 是 `group:<群号>`：末段是**群号**，所以档案要按发言人取。
// 发言人取不到（`BOT_FROM` 空/不合法）就退回群号 —— 那多半没有档案，
// `existing()` 会把这次结算挡掉，账本结构上不会脏（§11.18）。
export function fileFor(chat, root = process.env.BRAIN_DIR || '/brain') {
  const person = speakerOf(chat)
  if (!person) return null
  return join(root, 'memory', 'people', `${person}.md`)
}

// 群里一句话的信息量远小于私聊，同一个 +3 在群里等于三倍权重（人多、话多），
// 所以群聊的单次增量单独封顶（`pack.json` 的 `group.maxDelta`，出厂 2）。
// 读不到包就退回 2：宁可少记，不要把一个人的好感押在群里一句热闹话上。
function groupMaxDelta(root) {
  try {
    const { numbers } = resolvePack({ root: join(root, 'memory'), config: {} })
    return numbers.group?.maxDelta ?? 2
  } catch {
    return 2
  }
}

// 档案还不存在就什么都不做：探针号、陌生 chat key 不许在 people/ 下造空文件。
// （remember 工具在同一个 turn 里先建了档，所以真聊起来的人不会被漏掉。）
function existing(file) {
  return file && existsSync(file) ? file : null
}

// 模型在正文末尾留的 `[[aff +2 理由]]`，由 server.mjs 剥出来交到这里。
// 返回真正落地的增量（可能被阻尼、日累计顶、群聊单次顶压小），拿不到文件就返回 null。
export function noteAffinity({ chat, delta, reason = '', at = Date.now(), root }) {
  const file = existing(fileFor(chat, root))
  if (!file) return null
  const n = Number(delta)
  if (!Number.isFinite(n) || n === 0) return null
  const group = isGroupChat(chat)
  const maxDelta = group ? groupMaxDelta(root ?? (process.env.BRAIN_DIR || '/brain')) : null
  const result = applyNote({ file, delta: n, reason, at, maxDelta })
  console.error(
    `[feel] ${chat}${group ? '(group)' : ''} delta=${n} applied=${result.applied} affinity=${result.fields.affinity} reason=${reason || '-'}`,
  )
  return result
}

export function touchPerson({ chat, at = Date.now(), root }) {
  const file = existing(fileFor(chat, root))
  if (!file) return null
  return touch(file, at)
}

export function viewOfChat({ chat, at = Date.now(), root }) {
  const file = existing(fileFor(chat, root))
  if (!file) return null
  return viewOf(readPersona(file, at).fields, at)
}

export { readPersona, viewOf }
