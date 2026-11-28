"""Phase 8 app: strings file, review sheet, policy file and the JavaScript pipeline (small, fast checks)."""
from __future__ import annotations

import csv
import json

import numpy as np
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src.mobile import review_sheet

ROOT = Path(__file__).resolve().parents[1]
STRINGS = ROOT / "app/web/strings.json"
SCHEDULED = {"as", "bn", "brx", "doi", "gu", "hi", "kn", "ks", "kok", "mai", "ml", "mni", "mr", "ne", "or", "pa",
             "sa", "sat", "sd", "ta", "te", "ur"}


@pytest.fixture(scope="module")
def strings() -> dict:
    return json.loads(STRINGS.read_text(encoding="utf-8"))


def test_all_22_scheduled_languages_plus_english(strings):
    assert set(strings["languages"]) == SCHEDULED | {"en"}
    assert sorted(strings["order"]) == sorted(strings["languages"])
    assert strings["order"][0] == "en"


def test_every_language_has_every_phrase(strings):
    keys = set(strings["languages"]["en"]["strings"])
    assert 30 <= len(keys) <= 130
    for code, lang in strings["languages"].items():
        assert set(lang["strings"]) == keys, code
        assert all(v.strip() for v in lang["strings"].values()), code
        assert "{pct}" in lang["strings"]["severity"], code


def test_status_and_metadata(strings):
    for code, lang in strings["languages"].items():
        assert lang["status"] in {"machine_draft", "verified"}
        assert lang["dir"] in {"ltr", "rtl"}
        assert lang["font"] is None or lang["font"] in strings["fonts"]
        assert lang["tts"]
    assert strings["languages"]["en"]["status"] == "verified"
    # nothing is verified until a native speaker checks it
    assert all(l["status"] == "machine_draft" for c, l in strings["languages"].items() if c != "en")
    assert {c for c, l in strings["languages"].items() if l["dir"] == "rtl"} == {"ur", "ks", "sd"}


def test_review_sheet(tmp_path, strings):
    out = tmp_path / "review.csv"
    review_sheet.write(strings, out)
    with out.open(encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    assert len(rows) == 1 + len(strings["languages"]["en"]["strings"])
    assert len(rows[0]) == 3 + 22
    assert all("machine_draft" in h for h in rows[0][3:])
    assert (tmp_path / "translation_review_howto.md").exists()


def test_policy_matches_frozen_rules():
    policy = json.loads((ROOT / "app/web/policy.json").read_text(encoding="utf-8"))
    assert policy["tag"] == "final-v1-mobile"
    assert policy["leaf_min_area_share"] == 0.02
    assert policy["decision_mapping"] == {"none": "no_action", "low": "monitor", "medium": "treat", "high": "treat_urgently"}
    for m in policy["models"].values():
        assert len(m["sha256"]) == 64


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_js_pipeline_units():
    script = """
    import * as p from './app/web/js/pipeline.js';
    const out = {
      round: [p.pyRound(0.5), p.pyRound(1.5), p.pyRound(2.5), p.pyRound(-0.5)],
      levels: [p.severityLevel(0, {low_max:0.05, medium_max:0.2}), p.severityLevel(3, {low_max:0.05, medium_max:0.2}),
               p.severityLevel(12, {low_max:0.05, medium_max:0.2}), p.severityLevel(40, {low_max:0.05, medium_max:0.2})],
      actions: [p.decideAction(['noise'], 0, 3, 5), p.decideAction([], 0, 3, null), p.decideAction([], 4, 3, 5),
                p.decideAction([], 1, 3, 5)],
      compute: [p.computeMs({start: 0, encoder: 4000, end: 4000}),
                p.computeMs({start: 0, encoder: 4000, tap: 9000, end: 9500})],
    };
    console.log(JSON.stringify(out));
    """
    res = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True,
                         timeout=60)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["round"] == [0, 2, 2, 0]
    assert out["actions"] == ["retake", "retake_no_leaf", "consult", "answer"]
    assert out["compute"] == [4000, 4500]
    assert out["levels"] == ["none", "low", "medium", "high"]


ADVICE = ROOT / "app/web/advice.json"


@pytest.fixture(scope="module")
def advice() -> dict:
    return json.loads(ADVICE.read_text(encoding="utf-8"))


def test_advice_table_is_unverified_and_sourced(advice):
    assert advice["status"] == "unverified" and advice["verified_by"] is None
    assert advice["kisan_call_centre"] == "1800-180-1551"
    names = {"wheat stripe rust", "wheat leaf rust", "wheat powdery mildew", "wheat septoria blotch",
             "wheat bacterial leaf streak (black chaff)"}
    assert set(advice["diseases"]) == names
    for d in advice["diseases"].values():
        for p in d["products"]:
            assert p["source"] in advice["sources"] and p["page"]
            assert advice["sources"][p["source"]]["url"].startswith("https://ppqs.gov.in/")
            # values not in the source stay empty: no per-acre conversion, no invented timing
            assert p["dose_per_acre"] is None and p["water_per_acre"] is None
            assert p["timing"] is None and p["repeat_interval"] is None
            assert "mancozeb" not in p["product"].lower()  # restricted in use: excluded
    for name in ("wheat septoria blotch", "wheat bacterial leaf streak (black chaff)"):
        assert advice["diseases"][name]["products"] == [] and advice["diseases"][name]["options"] == []
        assert "spray_recommended" not in advice["diseases"][name]["levels"].values()


def _adv(results, advice):
    script = """
    import fs from 'node:fs';
    import { adviceFor, outcomeFor } from './app/web/js/advice.js';
    const advice = JSON.parse(fs.readFileSync('app/web/advice.json', 'utf8'));
    const cases = JSON.parse(process.argv[1]);
    console.log(JSON.stringify(cases.map(([r, d]) => { const a = adviceFor(r, d, advice); return [a, outcomeFor(r, a)]; })));
    """
    res = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(results)], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_dose_only_for_answered_spray_results(advice):
    rust = "wheat stripe rust"
    cases = [
        [{"action": "retake", "failed": ["sharpness"]}, rust],
        [{"action": "retake_no_leaf", "failed": []}, rust],
        [{"action": "consult", "severity": 40.0, "level": "high", "decision": "treat_urgently"}, rust],
        [{"action": "answer", "severity": 0.0, "level": "none", "decision": "no_action"}, rust],
        [{"action": "answer", "severity": 3.0, "level": "low", "decision": "monitor"}, rust],
        [{"action": "answer", "severity": 8.0, "level": "medium", "decision": "treat"}, rust],
        [{"action": "answer", "severity": 60.0, "level": "high", "decision": "treat_urgently"}, rust],
        [{"action": "answer", "severity": 30.0, "level": "high", "decision": "treat_urgently"}, "wheat septoria blotch"],
        [{"action": "answer", "severity": 30.0, "level": "high", "decision": "treat_urgently"},
         "wheat bacterial leaf streak (black chaff)"],
    ]
    out = _adv(cases, advice)
    for (a, o), (r, _) in zip(out, cases):
        assert a["kcc"] == "1800-180-1551"  # every result shows the Kisan Call Centre number
        if a["product"] is not None:
            assert r["action"] == "answer" and a["action"] == "spray_recommended"
            assert a["warning"] is True  # unverified table: a dose always comes with the warning
    assert [o for _, o in out] == ["retake", "retake", "consult", "no_action", "monitor", "treat", "treat_urgently",
                                   "consult", "consult"]
    assert all(a["product"] is None for a, _ in out[:5])  # retake, consult, none, low: no dose
    assert out[5][0]["product"] is not None and out[6][0]["product"] is not None
    assert out[7][0]["product"] is None and out[8][0]["product"] is None  # nothing registered
    # never scaled by severity: medium (8%) and high (60%) give the identical dose
    assert out[5][0]["products"] == out[6][0]["products"] and 1 <= len(out[6][0]["products"]) <= 3
    assert all(len(a.get("products", [])) == 0 for a, _ in out[:5] + out[7:])


def test_conversions_are_exact():
    from src.mobile import build_advice as b
    assert b.HA_PER_ACRE == 0.40468564224
    for d in b.build()["diseases"].values():
        assert len(d["options"]) <= 3 and d["options"] == sorted(d["options"], key=lambda i: d["products"][i]["page"])
        for p in d["products"]:
            c = p["converted"]
            dose = b.parse_amount(p["formulation_per_ha"])
            per_l = b.parse_amount(p["dose_per_litre"])
            water = b.parse_water(p["water_l_per_ha"])
            if dose:
                assert c["per_acre"]["lo"] == dose[0] * b.HA_PER_ACRE and c["per_acre"]["hi"] == dose[1] * b.HA_PER_ACRE
            if per_l:
                assert c["per_tank"]["lo"] == per_l[0] * 15 and c["per_tank"]["unit"] == per_l[2]
            if water:
                assert c["water_per_acre"]["lo"] == water[0] * b.HA_PER_ACRE
            if not dose and not per_l:
                assert c["per_acre"] is None and c["per_tank"] is None  # no unit printed: never converted
    az = b.conversions(b.AZ_DIF)
    assert az["per_tank"]["text"] == "15 ml" and az["per_acre"]["lo"] == 500 * 0.40468564224


def _node(script: str) -> object:
    res = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True,
                         timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_camera_hints():
    out = _node("""
    import { frameStats, hintFor } from './app/web/js/camera.js';
    const w = 40, h = 30, n = w * h;
    const flat = (v) => new Uint8Array(n).fill(v);
    const stripes = (a, b) => Uint8Array.from({ length: n }, (_, i) => ((i % w) % 2 ? a : b));
    console.log(JSON.stringify({
      dark: hintFor(frameStats(stripes(10, 60), w, h)),
      bright: hintFor(frameStats(flat(255), w, h)),
      flat: hintFor(frameStats(flat(120), w, h)),
      sharp: hintFor(frameStats(stripes(60, 180), w, h, stripes(60, 180))),
      moving: hintFor(frameStats(stripes(60, 180), w, h, stripes(180, 60))),
      stats: frameStats(flat(120), w, h),
    }));
    """)
    assert out["dark"] == "cam_dark" and out["bright"] == "cam_bright"
    assert out["flat"] == "cam_blur"  # no detail at all: blurry
    assert out["sharp"] == "cam_ok" and out["moving"] == "cam_steady"
    assert out["stats"]["mean"] == 120 and out["stats"]["sharp"] == 0 and out["stats"]["motion"] is None


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_history_list():
    out = _node("""
    import { withEntry, trend, MAX } from './app/web/js/history.js';
    let l = [];
    for (let i = 0; i < MAX + 5; i++) l = withEntry(l, { t: i, disease: i % 2 ? 'a' : 'b', severity: i % 3 ? i : null });
    console.log(JSON.stringify({ n: l.length, max: MAX, first: l[0].t, trend: trend(l, 'a', 4).map((e) => e.t) }));
    """)
    assert out["n"] == out["max"] and out["first"] == out["max"] + 4  # newest first, capped
    assert out["trend"] == sorted(out["trend"]) and len(out["trend"]) == 4  # oldest first, answered only


UNIT = re.compile(r"\d\s*(g|gm|kg|ml|l|lit|lt|ltr)(?![a-z])", re.I)


def test_every_option_shown_has_an_explicit_dose_unit(advice):
    """Safety rule: the app shows only products whose official dose prints a clear unit."""
    from src.mobile import build_advice as b
    hidden = set()
    for name, d in advice["diseases"].items():
        for i in d["options"]:
            p = d["products"][i]
            dose = p["dose_per_litre"] or p["formulation_per_ha"]
            assert dose and UNIT.search(dose), (name, p["product"], dose)
            assert "to be confirmed" not in (p["note"] or "")
        hidden |= {p["product"] for i, p in enumerate(d["products"]) if i not in d["options"]}
        # no complete option -> no spray level; medium and high say "ask an expert"
        if not d["options"]:
            assert set(d["levels"].values()) <= {"no_spray", "watch", "ask_expert"}
            assert d["levels"]["medium"] == d["levels"]["high"] == "ask_expert"
    for product in ("Kresoxim-methyl 44.3% SC", "Sulphur 80% WG", "Propiconazole 25% EC"):
        assert product in hidden  # kept for the expert sheet, never shown
    # a registered product with no unit alone gives no option, so the disease falls back to "ask an expert"
    unitless = {**b.SULPH}
    assert b.pick_options([unitless]) == []
    rows = b.review_rows(advice)
    assert any("Kresoxim-methyl" in r[3] for r in rows) and any("Sulphur" in r[3] for r in rows)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_registered_but_incomplete_disease_asks_an_expert(advice):
    """A disease whose registered products all lack a clear unit: no dose, 'ask an expert', not 'none registered'."""
    from src.mobile import build_advice as b
    fake = json.loads(json.dumps(advice))
    d = fake["diseases"]["wheat powdery mildew"]
    d["options"] = []
    d["levels"] = dict(b.LEVEL_ACTION_NO_PRODUCT)
    script = """
    import fs from 'node:fs';
    import { adviceFor, outcomeFor } from './app/web/js/advice.js';
    const advice = JSON.parse(fs.readFileSync(0, 'utf8'));
    const r = { action: 'answer', severity: 60, level: 'high', decision: 'treat_urgently' };
    const a = adviceFor(r, 'wheat powdery mildew', advice);
    console.log(JSON.stringify([a, outcomeFor(r, a)]));
    """
    res = subprocess.run(["node", "--input-type=module", "-e", script], input=json.dumps(fake), cwd=ROOT,
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    a, outcome = json.loads(res.stdout)
    assert a["action"] == "ask_expert" and a["products"] == [] and a["noRegistered"] is False
    assert outcome == "consult" and a["kcc"] == "1800-180-1551"


# ----------------------------------------------------------------------------- Phase 10 Part A (post hoc)

@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_three_level_matches_python_reference():
    """app threeLevel() == src.uncertainty.three_level.new_output on the same policy values."""
    from src.uncertainty import three_level as tl
    policy = json.loads((ROOT / "app/web/policy.json").read_text(encoding="utf-8"))
    t = policy["three_level"]
    fit = {"t1": t["t1"], "t2": t["t2"], "half_width": t["half_width"]}
    config = {"severity_thresholds": policy["severity_thresholds"], "decision_mapping": policy["decision_mapping"]}
    cases = [(s, sev) for s in (0.0, t["t1"], t["t1"] + 1e-6, t["t2"], t["t2"] + 1e-6, 9.0)
             for sev in (0.0, 1.0, 4.9, 5.0, 12.0, 19.9, 20.0, 98.0)]
    script = """
    import fs from 'node:fs';
    import { threeLevel, severityLevel } from './app/web/js/pipeline.js';
    const policy = JSON.parse(fs.readFileSync('app/web/policy.json', 'utf8'));
    const cases = JSON.parse(process.argv[1]);
    console.log(JSON.stringify(cases.map(([s, sev]) => threeLevel(
      { action: 'answer', uncertainty: s, severity: sev, level: severityLevel(sev, policy.severity_thresholds) }, policy))));
    """
    res = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(cases)], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    for (s, sev), js in zip(cases, json.loads(res.stdout)):
        py = tl.new_output(False, s, sev, fit, config)
        assert js["tier"] == py["tier"] and js["action"] == py["action"], (s, sev, js, py)
        assert (js["range"] is None) == (py["range"] is None)
        if py["range"] is not None:
            assert js["range"] == pytest.approx(list(py["range"]))
    assert t["tag"].startswith("phase10a (post hoc")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_card_never_says_spray_and_products_only_for_reliable(advice):
    script = """
    import fs from 'node:fs';
    import { adviceFor, cardFor } from './app/web/js/advice.js';
    import { threeLevel } from './app/web/js/pipeline.js';
    const advice = JSON.parse(fs.readFileSync('app/web/advice.json', 'utf8'));
    const policy = JSON.parse(fs.readFileSync('app/web/policy.json', 'utf8'));
    const t = policy.three_level;
    const base = { action: 'answer', severity: 40, level: 'high', decision: 'treat_urgently' };
    const rows = [
      { action: 'retake', failed: ['sharpness'] },
      { action: 'retake_no_leaf', failed: [] },
      { ...base, uncertainty: 0 },                    // reliable, high
      { ...base, uncertainty: (t.t1 + t.t2) / 2 },    // provisional (old final-v1: answered or consult)
      { ...base, action: 'consult', uncertainty: t.t2 + 1 },
      { action: 'answer', severity: 2, level: 'low', decision: 'monitor', uncertainty: 0 },
      { action: 'answer', severity: 0, level: 'none', decision: 'no_action', uncertainty: 0 },
    ];
    console.log(JSON.stringify(rows.map((r) => {
      const tl = threeLevel(r, policy);
      const a = adviceFor({ ...r, tier: tl.tier }, 'wheat stripe rust', advice);
      return [tl.tier, cardFor(tl, tl.tier === 'reliable' ? r.level : null), (a.products || []).length];
    })));
    """
    out = _node(script)
    assert [o[0] for o in out] == ["retake", "retake", "reliable", "provisional", "unreliable", "reliable", "reliable"]
    assert [o[1]["msg"] for o in out] == ["act_retake_light", "tap_leaf", "act_contact", "act_scan_more",
                                          "act_contact", "act_monitor", "act_monitor"]
    assert all(o[1]["action"] in {"retake_natural_light", "tap_middle", "contact_kvk", "scan_more_leaves", "monitor"} for o in out)
    assert [o[2] > 0 for o in out] == [False, False, True, False, False, False, False]  # products: reliable + spray level only


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_retake_wording_per_failed_check():
    out = _node("""
    import { retakeAction, cardFor } from './app/web/js/advice.js';
    import { failedSides } from './app/web/js/pipeline.js';
    const ranges = { luma: [0.25, 0.64] };
    console.log(JSON.stringify({
      single: ['sharpness', 'luma_low', 'luma_high', 'clip_high', 'clip_low', 'noise', 'cast', 'min_side', 'blockiness']
        .map((k) => retakeAction([k])),
      order: retakeAction(['noise', 'sharpness', 'min_side']),
      none: retakeAction([]),
      sides: [failedSides(['luma'], { luma: 0.1 }, ranges), failedSides(['luma', 'noise'], { luma: 0.9 }, ranges)],
      tap: cardFor({ tier: 'retake', action: 'tap_middle' }, null, []).msg,
    }));
    """)
    assert out["single"] == ["act_hold_still", "act_brighter", "act_avoid_sun", "act_avoid_sun", "act_brighter",
                             "act_brighter", "act_retake_light", "act_closer", "act_in_app_camera"]
    assert out["order"] == "act_closer" and out["none"] == "act_retake_light"
    assert out["sides"] == [["luma_low"], ["luma_high", "noise"]]
    assert out["tap"] == "tap_leaf"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_cast_check_matches_python(tmp_path):
    """JS castFeatures + castProbability against src.uncertainty.colour_cast on synthetic photos with casts."""
    from src.uncertainty import colour_cast as cc

    policy = json.loads((ROOT / "app/web/policy.json").read_text(encoding="utf-8"))
    rng = np.random.default_rng(3)
    base = np.clip(rng.normal([90, 140, 60], 30, (300, 420, 3)), 0, 255).astype(np.uint8)
    imgs = [base, np.clip(base * np.array([1.25, 1.0, 0.8]), 0, 255).astype(np.uint8),
            np.clip(base * np.array([0.8, 1.0, 1.3]), 0, 255).astype(np.uint8)]
    for k, im in enumerate(imgs):
        (tmp_path / f"{k}.bin").write_bytes(im.tobytes())
    out = _node(f"""
    import {{ readFileSync }} from 'node:fs';
    import {{ castFeatures, castProbability }} from './app/web/js/pipeline.js';
    const policy = JSON.parse(readFileSync('app/web/policy.json', 'utf8'));
    const res = [];
    for (let k = 0; k < 3; k++) {{
      const data = new Uint8Array(readFileSync({json.dumps(str(tmp_path))} + '/' + k + '.bin'));
      const f = castFeatures({{ width: 420, height: 300, data }}, policy);
      res.push({{ f, p: castProbability(f, policy.colour_cast) }});
    }}
    console.log(JSON.stringify(res));
    """)
    w = policy["colour_cast"]
    for im, o in zip(imgs, out):
        f = cc.features(im)
        for n in cc.NAMES:
            assert abs(f[n] - o["f"][n]) < 1e-3, n
        assert abs(cc.probability(f, w) - o["p"]) < 1e-3


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_tap_consensus_matches_python():
    from src.corruptions.benchmark import severity_level
    from src.mobile import tap_consensus_v2 as tc2
    from src.mobile import tap_jitter as tj

    policy = json.loads((ROOT / "app/web/policy.json").read_text(encoding="utf-8"))
    rng = np.random.default_rng(5)
    masks = [(rng.random((20, 30)) < p) for p in (0.3, 0.5, 0.5, 0.6, 0.9)]
    cases = [[30.0, 1.0, 0.0], [30.0, 1.0, 0.2], [30.0, 1.0, 0.5], [3.0, 1.0, 0.0], [3.0, 3.0, 0.0], [3.0, 6.0, 0.0]]
    out = _node(f"""
    import {{ readFileSync }} from 'node:fs';
    import {{ consensusPoints, majorityLeaf, threeLevel, severityLevel }} from './app/web/js/pipeline.js';
    const policy = JSON.parse(readFileSync('app/web/policy.json', 'utf8'));
    const masks = {json.dumps([m.astype(int).ravel().tolist() for m in masks])}.map((m) => Uint8Array.from(m));
    const mj = majorityLeaf(masks);
    const cards = {json.dumps(cases)}.map(([sev, u, D]) => threeLevel({{ action: 'answer', severity: sev, uncertainty: u,
      disagreement: 0.9, photoDisagreement: D, level: severityLevel(sev, policy.severity_thresholds) }}, policy).action);
    console.log(JSON.stringify({{ pts: [consensusPoints([5, 7], 640, 480, 0.02), consensusPoints([635, 2], 640, 480, 0.02)],
      vote: Array.from(mj.vote), D: mj.disagreement, cards }}));
    """)
    assert out["pts"] == [[list(p) for p in tj.consensus_points((5, 7), (480, 640))],
                          [list(p) for p in tj.consensus_points((635, 2), (480, 640))]]
    vote = tj.majority(masks)
    assert out["vote"] == vote.astype(int).ravel().tolist() and abs(out["D"] - tj.disagreement(masks, vote)) < 1e-12
    three, tap = policy["three_level"], policy["tap_consensus"]
    names = {"contact_kvk_unreliable": "contact_kvk"}
    # A2-v2: the per-tap disagreement (0.9 above) is ignored; only the photo-level D > photo_e matters
    expect = [names.get(c, c) for c in (tc2.card(s, u, D > tap["photo_e"], three, policy["severity_thresholds"]) for s, u, D in cases)]
    assert out["cards"] == expect


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_auto_click_matches_python(tmp_path):
    from src.severity.auto_click import click_from_region

    rng = np.random.default_rng(11)
    regions = [np.zeros((12, 17), bool)]
    for k in range(40):
        h, w = rng.integers(5, 40, 2)
        r = rng.random((h, w)) < rng.uniform(0.05, 0.7)
        if k % 3 == 0:
            r[:] = False; y0, x0 = rng.integers(0, h), rng.integers(0, w); r[y0:y0 + 6, x0:x0 + 9] = True
        regions.append(r)
    shapes = [(int(rng.integers(100, 900)), int(rng.integers(100, 900))) for _ in regions]
    data = tmp_path / "regions.json"
    data.write_text(json.dumps({"rs": [[r.shape[0], r.shape[1], r.astype(int).ravel().tolist()] for r in regions], "shapes": shapes}))
    out = _node(f"""
    import {{ readFileSync }} from 'node:fs';
    import {{ autoClick }} from './app/web/js/pipeline.js';
    const {{ rs, shapes }} = JSON.parse(readFileSync({json.dumps(str(data))}, 'utf8'));
    console.log(JSON.stringify(rs.map(([h, w, d], i) => autoClick(Uint8Array.from(d), w, h, shapes[i][1], shapes[i][0]))));
    """)
    assert out == [list(click_from_region(r, s)) for r, s in zip(regions, shapes)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_stage_a_matches_python(tmp_path):
    from src.mobile.field_records import stage_a_features
    from src.uncertainty import stage_a as sa

    policy = json.loads((ROOT / "app/web/policy.json").read_text(encoding="utf-8"))
    if "stage_a" not in policy:
        pytest.skip("no Stage A policy exported")
    rng = np.random.default_rng(7)
    h, w, sh, sw = 120, 160, 60, 80
    img = np.clip(rng.normal([90, 140, 60], 40, (h, w, 3)), 0, 255).astype(np.uint8)
    leaf = np.zeros((h, w), bool); leaf[20:100, 30:140] = True
    region = rng.random((h, w)) < 0.2
    prob = rng.random((sh, sw)).astype(np.float32)
    for k, a in {"img": img, "leaf": leaf.astype(np.uint8), "region": region.astype(np.uint8)}.items():
        (tmp_path / f"{k}.bin").write_bytes(a.tobytes())
    (tmp_path / "prob.bin").write_bytes(prob.tobytes())
    out = _node(f"""
    import {{ readFileSync }} from 'node:fs';
    import {{ stageAFeatures, stageAProbability }} from './app/web/js/pipeline.js';
    const policy = JSON.parse(readFileSync('app/web/policy.json', 'utf8'));
    const rd = (k) => new Uint8Array(readFileSync({json.dumps(str(tmp_path))} + '/' + k + '.bin'));
    const pb = readFileSync({json.dumps(str(tmp_path))} + '/prob.bin');
    const prob = new Float32Array(pb.buffer, pb.byteOffset, pb.length / 4);
    const f = stageAFeatures({{ width: {w}, height: {h}, data: rd('img') }}, rd('leaf'), rd('region'), prob, {sw}, {sh}, 7.5, 2.0, policy);
    console.log(JSON.stringify({{ f, p: stageAProbability(f, 'rust', policy.stage_a) }}));
    """)
    f = stage_a_features(img, leaf, region, prob, 7.5, 2.0, policy)
    for k in sa.FEATURES:
        assert abs(f[k] - out["f"][k]) < 1e-5, k
    assert abs(sa.probability(sa.vector(f, "rust"), policy["stage_a"]) - out["p"]) < 1e-6


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_field_scan_matches_python():
    """Phase 10 Part C (post-test fixed 5-leaf scan): app/web/js/field.js == src.mobile.field_scan app_*."""
    from src.mobile import field_scan as fs

    thr = {"low_max": 0.05, "medium_max": 0.20}
    rng = np.random.default_rng(3)
    sets = []
    for n in range(1, 11):
        for _ in range(4):
            sev = rng.choice([0.0, 0.0, 1.5, 4.0, 6.0, 12.0, 25.0], n) + rng.uniform(0, 1, n) * (rng.random(n) > 0.3)
            sets.append([{"severity": float(s), "lo": 0.0, "hi": 0.0} for s in sev])
    out = _node(f"""
    import {{ summary, nextStep, progression }} from './app/web/js/field.js';
    const sets = {json.dumps(sets)}, thr = {json.dumps(thr)};
    const sums = sets.map((l) => summary(l));
    console.log(JSON.stringify({{ sums, steps: sums.map((s) => nextStep(s, thr)),
      prog: [progression(sums[30], sums[38], 4.5), progression(sums[30], sums[38], 0.5), progression(sums[2], sums[38], 3)] }}));
    """)
    for leaves, js, step in zip(sets, out["sums"], out["steps"]):
        py = fs.app_summary(leaves)
        for k in ("n", "diseased", "median"):
            assert py[k] == pytest.approx(js[k]), k
        assert py["range"] == pytest.approx(js["range"])
        assert fs.app_action(py, thr, 5) == step
    assert {fs.app_action(fs.app_summary(x), thr, 5) for x in sets} >= {"scan_more", "monitor", "scan_again", "contact_kvk"}
    p = fs.app_progression(fs.app_summary(sets[30]), fs.app_summary(sets[38]), 4.5, 5)
    assert p["change"] == pytest.approx(out["prog"][0]["change"]) and out["prog"][1] is None and out["prog"][2] is None
