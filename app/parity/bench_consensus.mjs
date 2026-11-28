// Phase 10 A2/B (POST HOC) speed: stage 2 with one decoder call (final-v1) vs tap consensus (5 calls), and the
// colour-cast check, in onnxruntime-web (WebAssembly) in Node. Timing only, no metrics.
// Usage: node app/parity/bench_consensus.mjs <threads> [n_photos] [dir]
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { analysePhoto, finishAnalysis, castFeatures, castProbability } from "../web/js/pipeline.js";
import { createRuntime } from "../web/js/models.js";

const require = createRequire(import.meta.url);
const ort = require("onnxruntime-web");
ort.env.wasm.numThreads = Number(process.argv[2] || 1);
const n = Number(process.argv[3] || 5);
const dir = process.argv[4] || "data/mobile_parity";
const web = path.join(path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1")), "..", "web");
const policy = JSON.parse(fs.readFileSync(path.join(web, "policy.json"), "utf8"));
const runtime = await createRuntime(ort, policy, async (key) => new Uint8Array(fs.readFileSync(path.join(web, policy.models[key].file))));
const rows = fs.readFileSync(path.join(dir, "inputs", "index.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l)).slice(0, n);
const res = { single: [], consensus: [], cast: [], stage1: [] };
for (const r of rows) {
  const photo = { width: r.w, height: r.h, data: new Uint8Array(fs.readFileSync(path.join(dir, "inputs", `${r.i}.rgb`))) };
  const st = await analysePhoto(photo, runtime, policy, { finalV1: true });
  res.stage1.push(st.t.encoder - st.t.start);
  let t = performance.now();
  castProbability(castFeatures(st.img, policy), policy.colour_cast);
  res.cast.push(performance.now() - t);
  for (const [k, opts] of [["single", { finalV1: true }], ["consensus", {}]]) {
    t = performance.now();
    await finishAnalysis(st, r.disease, r.click, runtime, policy, opts);
    res[k].push(performance.now() - t);
  }
}
const med = (v) => [...v].sort((a, b) => a - b)[Math.floor(v.length / 2)];
console.log(JSON.stringify({ threads: ort.env.wasm.numThreads, n: rows.length,
  median_ms: Object.fromEntries(Object.entries(res).map(([k, v]) => [k, Math.round(med(v))])) }));
runtime.release();
