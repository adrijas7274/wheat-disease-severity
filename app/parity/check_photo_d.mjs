// Phase 10 A2-v2 porting check: the app's automatic click and photo-level disagreement (stage 1) on the parity
// photos, for comparison with the Python tap records (src.mobile.tap_jitter). Nothing is fitted on the output.
// Usage: node app/parity/check_photo_d.mjs data/mobile_parity <n> > out.jsonl
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { analysePhoto } from "../web/js/pipeline.js";
import { createRuntime } from "../web/js/models.js";

const require = createRequire(import.meta.url);
const ort = require("onnxruntime-web");
ort.env.wasm.numThreads = 1;
const dir = process.argv[2] || "data/mobile_parity", n = Number(process.argv[3] || 20);
const web = path.join(path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1")), "..", "web");
const policy = JSON.parse(fs.readFileSync(path.join(web, "policy.json"), "utf8"));
const runtime = await createRuntime(ort, policy, async (key) => new Uint8Array(fs.readFileSync(path.join(web, policy.models[key].file))));
const rows = fs.readFileSync(path.join(dir, "inputs", "index.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l)).slice(0, n);
for (const r of rows) {
  const photo = { width: r.w, height: r.h, data: new Uint8Array(fs.readFileSync(path.join(dir, "inputs", `${r.i}.rgb`))) };
  const st = await analysePhoto(photo, runtime, policy, {});
  const t = st.t;
  console.log(JSON.stringify({ name: r.name, autoTap: st.autoTap, D: st.photoDisagreement, failed: st.failed,
                               ms_photo_check: t.photo_check ? t.photo_check - t.encoder : null }));
}
runtime.release();
