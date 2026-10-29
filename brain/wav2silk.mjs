// wav(16-bit PCM) → silk。TTS 出来的 wav 常是 32kHz，silk 只认 8/12/16/24k，所以这里顺手线性重采样到 24k。
import fs from "node:fs";
import { encode } from "silk-wasm";

const [inPath, outPath] = process.argv.slice(2);
if (!inPath || !outPath) {
  console.error("用法: node wav2silk.mjs <in.wav> <out.silk>");
  process.exit(2);
}

const buf = fs.readFileSync(inPath);
if (buf.toString("ascii", 0, 4) !== "RIFF" || buf.toString("ascii", 8, 12) !== "WAVE") {
  console.error("不是 wav");
  process.exit(2);
}

let offset = 12;
let channels = 1;
let sampleRate = 24000;
let bits = 16;
let data = null;
while (offset + 8 <= buf.length) {
  const id = buf.toString("ascii", offset, offset + 4);
  const size = buf.readUInt32LE(offset + 4);
  const body = offset + 8;
  if (id === "fmt ") {
    channels = buf.readUInt16LE(body + 2);
    sampleRate = buf.readUInt32LE(body + 4);
    bits = buf.readUInt16LE(body + 14);
  } else if (id === "data") {
    data = buf.subarray(body, body + size);
  }
  offset = body + size + (size % 2);
}
if (!data) {
  console.error("没有 data 块");
  process.exit(2);
}
if (bits !== 16) {
  console.error(`只支持 16-bit，实际 ${bits}`);
  process.exit(2);
}

// 交错 16-bit → 单声道 Float32（多声道取平均）
const frames = data.length / 2 / channels;
const mono = new Float32Array(frames);
for (let i = 0; i < frames; i += 1) {
  let sum = 0;
  for (let c = 0; c < channels; c += 1) sum += data.readInt16LE((i * channels + c) * 2);
  mono[i] = sum / channels / 32768;
}

const TARGET = 24000;
let out = mono;
if (sampleRate !== TARGET) {
  const ratio = TARGET / sampleRate;
  const n = Math.floor(frames * ratio);
  const res = new Float32Array(n);
  for (let i = 0; i < n; i += 1) {
    const x = i / ratio;
    const i0 = Math.floor(x);
    const i1 = Math.min(i0 + 1, frames - 1);
    const t = x - i0;
    res[i] = mono[i0] * (1 - t) + mono[i1] * t;
  }
  out = res;
}

const pcm = new Int16Array(out.length);
for (let i = 0; i < out.length; i += 1) {
  const v = Math.max(-1, Math.min(1, out[i]));
  pcm[i] = v < 0 ? v * 32768 : v * 32767;
}

const { data: silk } = await encode(pcm, TARGET);
fs.writeFileSync(outPath, Buffer.from(silk));
console.log(JSON.stringify({ ok: true, sec: +(pcm.length / TARGET).toFixed(2), bytes: silk.length }));
