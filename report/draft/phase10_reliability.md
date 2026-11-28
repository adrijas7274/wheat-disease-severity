# Phase 10: reliability and field assessment (draft, POST HOC)

All of Phase 10 was decided after `final-v1` was frozen and evaluated. The final-v1 results stay as reported;
nothing here was fitted or evaluated on gold.

## Part A: three-level output

**Method.** final-v1 turns its uncertainty score (the spread of the severity over four photometric views of the
photo) into two outcomes: answer or "consult an expert". Part A keeps the pipeline, gate and score, and splits
the score into three tiers fitted on gate-passed corrupted validation photos:

- **reliable** (score <= t1 = 1.90): severity, a range, and one action. The action is "monitor" at none or low,
  and "contact your KVK or the Kisan Call Centre" at medium or high. t1 is the largest score at which at most
  20% of validation estimates are unreliable (shift > 3.64 points).
- **provisional** (t1 < score <= t2 = 4.90, final-v1's frozen 90% threshold): a range only, with "scan 2 or 3
  more leaves". No treatment decision.
- **unreliable** (score > t2): no number and no advice; contact KVK or the Kisan Call Centre.

The range is the estimate +/- the 80th percentile of the validation shift in the same tier (+/- 3.6 and
+/- 8.5 points). It describes sensitivity to photo quality, not error against expert ratings. The vision
result (severity, range, level) is shown separately from the action. Registered products are moved into a
collapsed panel labelled "not yet expert-verified".

**Results** (test, single run; `report/tables/three_level.md`):

| | final-v1 | three-level |
|---|---:|---:|
| referral, corrupted photos | 11% | 6% |
| referral, clean photos | 22% | 12% |
| provisional, corrupted / clean | – | 12% / 21% |
| number given, corrupted / clean | 45% / 70% | 38% / 60% |
| treatment-side flip among numbered | 0.11 | 0.10 |
| wrong-side advice per 100 corrupted photos | 5.1 | 4.0 |

The new policy halves referrals and slightly reduces wrong-side advice. It does so by moving uncertain cases
into "scan more leaves" rather than by making the numbers it gives more stable: the flip rate among numbered
answers is unchanged, as the validation check predicted.

**Limitations.**
- The range covered the clean-photo estimate 84% of the time for reliable cards and 74% for provisional
  ones, against an 80% target.
- Colour casts still pass as confident answers (Part B).
- The leaf finder is sensitive to the exact tap: 5 px moved one example from 7.6% to 1.1%.
- All levels and actions remain placeholders.

## Part A2: tap jitter and tap consensus

**Problem.** The leaf finder depends on exactly where the farmer taps. On test, 5 simulated taps within 3% of
the photo's short side changed the severity level for 12% of images, and the card action for 12%.

**First attempt (v1, tag `phase10a2-prereg`): failed.**
- **Method:** the leaf is the majority vote of the leaf finder at the tap and 4 nearby points. Their
  disagreement D is measured per tap. Above d1 the card is capped at provisional; above d2 the app asks to
  "tap the middle of the leaf". Both thresholds were fitted on val.
- **Result on test:** severity became steadier (SD across taps 0.91 → 0.66 points). But the card changed
  across taps more often: 12% → 30% of images.
- **Cause:** D is itself measured per tap, so neighbouring taps fall on either side of d1 and d2.
- v1 is reported as failed and not shipped.

**Second attempt (v2, tag `phase10a2v2-prereg`; second post-hoc attempt, test set reused).**
- **Method:** the same consensus leaf, but no per-tap rule. One whole-photo check instead: D measured at the
  automatic click, which depends only on the photo. Above e = 0.115 (fitted on val with v1's recipe) the card
  is capped at provisional.
- "Tap the middle" was dropped, because a photo-level signal does not change when the farmer taps again.
- **Ship rule, fixed before val:** fewer card changes than no consensus and no more wrong-side advice, on val.
  It was met (val 7.8% → 2.6% card changes; wrong-side 1.8 → 1.6 per 100 taps).

| test (112 gate-passed images, 5 taps each) | no consensus | v2 | 95% CI of difference |
|---|---:|---:|---|
| card changes across taps | 12% | 6% | −11 to −2 points |
| level changes across taps | 12% | 7% | −9 to −1 points |
| severity SD across taps, points | 0.91 | 0.66 | −0.46 to −0.09 |
| wrong-side advice per 100 taps | 0.0 | 0.0 | – |
| provisional share of taps | 25% | 44% | |

**Decision (Adrija, 2026-11-28).** v2 stays in the app as shipped. The trade-off is reported as is: the card
changes across taps half as often (12% → 6%), and the share of provisional cards rises from 25% to 44%.

**Limitations.**
- The v2 test numbers are not an independent check: the same test records judged v1, and v2 was designed
  after seeing v1 fail.
- The stability is bought with many more provisional cards. 24% of test images are flagged, against 17% on val.
- The taps are simulated, not real farmers' taps.
- The extra 5 leaf-decoder calls run before the tap. That took 0.9–3.3 s on a busy laptop with 1 thread;
  not measured on a phone.

## Part B: colour-cast check

**Method.**
- The Phase 6 gate's cast feature cannot see casts on leaf photos, because green leaves are channel-imbalanced
  by themselves.
- A small MLP (16 hidden units) on 12 colour statistics is trained on PlantSeg train: clean photos vs the
  Phase 4 colour casts.
- Threshold: the 98% quantile of clean train out-of-fold scores.
- A flagged photo is sent back ("retake in natural daylight"); colours are never corrected.

**Results (test, single run, `report/tables/colour_cast.md`).**
- Clean photos sent back: 3%.
- Catch by cast level 1–5: 3%, 16%, 31%, 49%, 60%.
- Retakes on other corruptions: +1 to +3 points.
- Wrong-side advice on colour-cast photos: 14.7 → 6.9 per 100. On all corrupted photos: 4.0 → 3.1 per 100.

**Limitations.**
- About 40% of the strongest casts still pass.
- Leaf rust photos are sent back most often (11% clean).
- The casts are synthetic white-balance gains, not real phone casts.

## Part B: Stage A "credible disease present?" check (negative result for its main aim)

**Problem.** Healthy leaves get false alarms (Phase 7). The app has no disease classifier, so every photo is
treated as diseased.

**Method (tag `phase10b-stagea-prereg`, fixed before test).**
- A small logistic regression on 10 leaf features the app already computes, plus the colour-rule group.
- Positives: PlantSeg train leaves. Negatives: Bangladesh healthy originals, train part of a 60/20/20 split by
  near-duplicate group.
- Threshold 0.215, set on val to keep at least 95% of PlantSeg val diseased leaves (it keeps 96%).
- A leaf below the threshold gets "No clear disease seen on this leaf", with no number and no products.

**Results (test, single run, `report/tables/stage_a.md`).**

| healthy set | photos | false spray-side advice per 100 leaves, before → after | any number above 0, before → after |
|---|---:|---|---|
| Bangladesh test (same source as the negatives) | 49 | 1.4 → 1.4 | 18% → 12% |
| Mendeley healthy (NOT independent) | 101 | 0.7 → 0.7 | 14% → 10% |
| JIC healthy (second use) | 122 | 1.9 → 1.9 | 24% → 20% |

- **False spray-side advice did not change on any set or colour rule.** The few healthy leaves that reach a
  reliable medium/high result look diseased to Stage A as well.
- Stage A only removes the number from some healthy leaves that would have shown a low value.
- **Cost in true detections:**
  - PlantSeg test lost 1 leaf (powdery mildew), and Mendeley lost none.
  - JIC lost 28 of 877 diseased photos: powdery mildew 60% → 52% (14 lost), septoria 52% → 48% (12 lost), and
    stripe rust 2.
- The test thus repeats what val suggested ("a weak filter"). Stage A does not solve the healthy-leaf false-alarm
  problem.

**App (Adrija, 2026-11-28).** Stage A was **removed from the app** after the test. The app is back to the tested
"before" behaviour: Parts A, A2-v2 and the colour-cast check, without Stage A. The result is kept here as a
negative result: no reduction in false spray-side advice, at a cost of 28 of 877 diseased JIC detections.

**Limitations.**
- The negatives come from one healthy-leaf source (Bangladesh).
- JIC is a second use, and Mendeley is not independent.
- The before/after spray-side counts are small: 1–3 leaves per set.

## Part C: field scan, adaptive sampling (negative result) and history

**Method.**
- The app now keeps fields (name, optional variety and sowing date) and runs a field scan over several leaves.
- Each leaf gets the normal card. Leaves sent back for a retake, or judged unreliable, are not counted; "no
  clear disease" counts as 0.
- The field summary gives:
  - incidence (share of leaves with disease)
  - the median leaf severity and its IQR
  - an 80% distribution-free interval for the median, built from the leaves' ranges
- The field result is "confident" when this interval lies on one side of the 5% spray boundary (a PLACEHOLDER).
- Adaptive sampling starts at 3 leaves and asks for 2 more while the result is not confident, up to 10.
- The per-field history shows the change since the last scan and a rate in points per day. Both scans must be
  confident and at least a day apart.
- All rules were fixed before any simulation was run.

**Evaluation (simulation, sampling error only).**
- Fields are simulated by mixing one disease's PlantSeg test photos with Bangladesh healthy test photos at
  incidence 25–100%.
- The truth is what scanning every leaf of the simulated field would give. This measures how much is lost by
  scanning a few leaves, not error against expert ratings.

| sampling (test, mean over 20 disease × incidence cells) | scans | wrong-side field decision | abs. error of median |
|---|---:|---:|---:|
| adaptive (3, +2 up to 10) | 11.4 | 11.7% | 3.07 |
| fixed 3 | 3.6 | 19.4% | 5.52 |
| fixed 5 | 6.0 | 15.7% | 3.97 |
| fixed 10 | 11.9 | 12.4% | 2.62 |

**Findings.**
- Scanning more leaves helps: wrong-side field decisions fall from 19% with 3 leaves to 12% with 10.
- Adaptive sampling did not achieve its purpose of saving leaves. It ended "still not sure after 10 leaves" in
  76% of test fields and used as many scans as fixed 10.
- Cause: the per-leaf ranges (±3.6 or ±8.5 points) are wide compared with a 5% boundary, so the field interval
  rarely clears it.
- Even confident results were on the wrong side 11% of the time, mostly in fields whose true median is near 5%.
- Adaptive sampling is therefore reported as a **negative result**. It will not save leaves until the per-leaf
  ranges are much narrower than the distance to the treatment boundary.

**What the app does now (POST-TEST CHANGE, 2026-11-28; no accuracy claim).**
- Adaptive sampling was removed from the app after the test simulation. The app now scans a fixed 5 counted leaves.
- The summary shows incidence first ("3 of 5 leaves show disease"), then the median severity and the leaves' range
  (lowest to highest).
- The actions are limited to three. They use the PLACEHOLDER 5% threshold, pending agronomist review:
  - median at or above 5% → contact KVK
  - median below 5% but at least one leaf at or above it → scan again in a few days
  - otherwise → monitor
- The history change line needs two complete scans at least a day apart.
- This display and action rule were chosen after the simulation and are **not evaluated**. The fixed-5 row above
  describes the sampling error of a 5-leaf median, not this rule's advice.

**Limitations.**
- Simulated fields drawn with replacement from 5–25 photos per disease. Real fields have leaf-to-leaf
  correlation and position effects, and farmers choose which leaves to scan.
- Thresholds and actions are placeholders.
- The progression rate is untested on real repeated scans.
- The app's fixed 5-leaf rule is a post-test design choice with no accuracy claim.

## Phase 10 summary

- **Three-level output (Part A):** halves referrals and slightly reduces wrong-side advice. It does this by
  moving cases into "provisional", not by making the numbers steadier.
- **Tap consensus v2 (Part A2):** kept in the app. Card changes across taps 12% → 6%, provisional cards 25% → 44%
  (test reused after the failed v1).
- **Colour-cast check (Part B):** catches 49–60% of strong casts at a 3% clean retake rate; the largest
  improvement in wrong-side advice in this phase.
- **Stage A (Part B):** no change in false spray-side advice on healthy leaves, and 28 of 877 JIC detections
  lost. A negative result; removed from the app.
- **Adaptive field sampling (Part C):** saves no scans. A negative result; the app uses a fixed 5-leaf scan,
  a post-test change with no accuracy claim.
- **Overall limitations:**
  - Everything here is post hoc, after final-v1.
  - Several test sets were reused across attempts, as labelled.
  - The taps and fields are simulated.
  - Levels and actions remain placeholders.
  - Nothing was measured on a phone or with farmers.
