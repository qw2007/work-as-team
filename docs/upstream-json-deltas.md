# 上游提案：`--json` 里给一个可选的增量文本事件（`text_delta`）

**对象**：`@deepseek-ai/dsh-headless@0.2.0-rc.2`（`lib/json-stream-*.js` 的 `projectJsonRun`）。
**起因**：我们拿 `dsh --profile headless --json -` 当聊天机器人的推理后端，一次回答要 3–9 秒，
用户在这段时间里看到的是一个空。我们想「第一个完整句子就发出去」，现在做不到。

## 现状（实测）

```
$ echo "用中文从一数到十，每个数字之间加个逗号" | dsh --profile headless --json -
{"type":"session",...}
{"type":"status","phase":"turn_start",...}
{"type":"status","phase":"step_start",...}
{"type":"text","text":"一，二，三，四，五，六，七，八，九，十"}   ← 全程只有这一个 text
{"type":"status","phase":"step_end","usage":{...}}
{"type":"final","text":"一，二，三，四，五，六，七，八，九，十"}
```

这不是漏做，是刻意的：`json-stream.js` 的模块注释写着

> text and reasoning come from committed `assistant/message` content, never from a live attempt that may
> still be retried or discarded, so the stream never carries content the durable log does not contain.

而增量片段其实**已经在手里**：同一个 `switch` 里的 `case "assistant/attempt"` 拿到 `event.data.stream`，
当前只用它算 usage（`streamUsage(event.data.stream)`），provider 的 `text_delta` chunk 就躺在那条流里。

## 提议

在**不破坏现有契约**的前提下，加一个 opting-in 的开关（名字随便，下称 `--json-deltas`）：

1. 只有显式传了开关才投影增量；不传的行为与今天逐字节相同（既有调用方零影响）。
2. 传了之后，在 `case "assistant/attempt"` 里把 provider chunk 投影成：

```json
{"type":"text_delta","delta":"一，二，","step":2}
```

3. `text`（提交点）与 `final`（无损）**照旧保留**——增量只是提前量，不是新的事实来源。
4. 文档里明写这个开关的取舍：**增量可能属于一次最终被重试或丢弃的尝试**，因此客户端必须按
   「以 `text`/`final` 为准、增量可重复可回滚」来用它。这正是现在不做它的理由，也是最该由调用方
   自己决定要不要承担的东西。

改动量估计：`projectJsonRun` 里一个分支 + 一个 option 透传 + 一段文档，十几行。

## 我们这边会怎么用（承诺）

- 只把增量用于**首块**：凑够一个完整句子（或 40 字）就先发一条，随后 `final` 的正文替换/补齐；
- 增量若出现重复或回滚，我们以 `final` 为准，不向用户展示拼接产物；
- 不传开关时，代码路径与今天完全一致（我们用 `scripts/check-json-deltas.sh` 检测支持与否）。

## 我们评估过的替代方案（为什么不选）

| 方案 | 为什么不选 |
|---|---|
| 同一轮两次模型调用（先短答再长答） | 多一轮钱与 1.5–2 秒，两段话还容易互相矛盾 |
| 先发一句占位（「我想一下」）再发正文 | 用户看到的是假速度；延迟判据（P50/P95）也会被这种假动作污染 |
| brain 改用 `dsh web`/ACP 的流式会话 | brain 现在是「一条消息一个进程、用完即死」，改常驻连接是形态级重写 |
