# Decisions confirmed on the test set: registered in advance

Each registration is written before the test set is opened for it. Once written it is not changed; when a change is unavoidable, a dated note is appended after it.

## 1. Does the estimating rule in production hold the floor on lettings it has never seen? (registered 2026-11-19 21:25)

**Decision to confirm**: the estimator now in production. It is alignment + forward-in-time calibration + the guard (targeting 16%, capped at the ordinary P80) + the narrow year carry (`reports/forward_floor_integration.md`), retrained on the public data with the test set removed.

**When to run**: once the second round of parser fixes is done, the full rebuild is complete (with the test-set files tagged `public_test`) and both guards pass: the first run of `src/holdout_eval.py --confirm`.

**What to look at**: the scorable municipal lettings in the test set (about 60 expected):
- Main metric: the share of lettings with P80 below the low bid (point estimate).
- Also reported: the share within 1.00–1.13x, the median overshoot when over, the P50 median ratio and median error, each with a 90% interval; by year, and erosion/drainage vs other.

**How to judge**:
- Under-share at most 20%: confirmed, reported as it is.
- Above 20%: reported to the user as it is. The rule is **not** changed because of this one result: the test set is not used to tune parameters. Any new change must be registered separately and judged on new lettings after 2026-11-19.

**Note**: the second round of parser fixes drew on the misread files listed by the independent check. That is a data-quality matter unrelated to estimate error; if some of those files are in the test set, it only affects "whether they are read correctly" and involves no look at their estimate results.

### Addendum (2026-11-19 21:55, before any opening)
- **The test set is replaced by version 2** (md5 `9adc9f26a541de73a7b527c9e7951a42`). Version 1 was retired without ever being scored: it locked away 30 of the 43 erosion/drainage letting groups of 2022–26, leaving only 13 in training and none at all for 2023 and 2026, which would have weakened the estimator on the most important work type. Version 2 draws 22% of every "year × work type" cell: 59 groups, 9 of them erosion/drainage, with 34 kept in training. The version 1 list is kept as `public_holdout_v1_unused.csv`.
- **This confirmation is only half clean**: constants such as the guard's 16% target were set on 2024–26 data that still contained these lettings, and their overall results took part in that choice. So the result of registration 1 mainly shows "whether the floor holds on these lettings after retraining without them"; it is not a clean confirmation of the 16%. Only decisions registered after the lock are judged fully cleanly by the test set.
- **Small sample**: with about 59 lettings, the 90% interval of the under-share is about ±8 points. A point estimate above 20% is still reported as "not held", together with the interval, to show how likely it is to be just sampling noise. Erosion/drainage has only 9 lettings: described only, no separate conclusion.

### Result of registration 1 (2026-11-19 22:47, first opening of the test set)
- Run: `src/holdout_eval.py --confirm ...`, on the 22:44 rebuild (parser .22, OCR round 2, test set tagged `public_test`, both guards passed). The access log has the two rows, "start" and "done". Output: `reports/measurements/holdout_confirm_1_20261119.txt`, summary `handoff/scratchpad/holdout_eval/confirm_20261119_224736.json`.
- 58 lettings scored: 58 of the 59 registered letting keys were scored. Not scored: 3 with no usable price rows in the panel, 1 with under 90% of its items priceable (the script's own words; nothing was printed letting by letting, so as not to look at the test set more than needed). Training: 269 municipal lettings scored forward in time.
- **Main metric: P80 below the low bid 8/58 = 13.8% (90% interval 6.9–20.8%). Not above 20%, so per the registration: confirmed.**
- Also reported: within 1.00–1.13x 13.8% (6.9–20.7%); over by more than 13% 72.4%; median overshoot when over 38.2%; P50 median ratio 0.891 (0.828–0.956), P50 median error 22.4%.
- Under-share by year: 2022 18.2% (11 lettings), 2023 10.0% (10), 2024 0% (13), 2025 21.4% (14), 2026 20.0% (10). Each year has only 10–14 lettings, so the intervals are wide.
- Erosion/drainage, 9 lettings: 0 under, 2 in the band, P50 median ratio 1.20, median overshoot when over 90% (described only, no conclusion).
- Per the 21:55 addendum, this is a half-clean confirmation: constants such as the 16% were set on data that still contained these lettings.
- Per the registration, no rule is changed because of this result.

## 2. Pick a P50 option by the goal as the user clarified it, and confirm it on the locked test set (registered 2026-11-20 02:1x, before the re-test results on the new data came out)

**Why register now.** At 02:0x the user restated the goal, in their words: "I'd like your estimates to come out above the low bid almost every time ... in fact you can't do it almost every time ... once it is over ... I'd like it over by as little as possible. That amounts to being as accurate as possible. As for thirteen percent, that is my hope, but it is not a hard requirement."
- So from now on: the floor stays (P80 not below the low bid on at least 80%); **within the floor, the score is how far over it goes when over, the less the better**; the 1.00–1.13 share is only reported, no longer a hard gate.
- The development rules of rounds 1–4 made "in-band share not more than 1 point below the current rule" a hard gate; that was written under the old understanding, and the verdicts of those rounds stand.

**Candidates** (code already frozen: exactly the ones scored in rounds 3 and 4, no new ones added):
- W36
- C4+D1
- V2
- V2+D1
- V2+D1+W36
- V2+C4+D1
- V2+C4+D1+W36

**Data for the pick.** The data after the 02:01 rebuild (parser .23, 31 new DFW bid tabs, TxDOT refreshed). The experiment sub-task's re-test of rounds 3 and 4 on this data (Part 2); its results were not out yet at registration.
- Municipal 2024–26
- TxDOT 2023–26
- Both forward in time

**How the development stage picks.** An option qualifies only if it meets all three:
- **(a) Floor**: municipal P80 under-share ≤ 20% overall, and each year ≤ max(20%, the current rule's value that year + 3 points); the same for TxDOT.
- **(b) Size of the overshoot**:
  - the municipal median overshoot when over (the median of P80/low bid − 1 over the lettings with P80 ≥ the low bid) is below the current rule's;
  - TxDOT's is not above the current rule's.
- **(c) Accuracy not worse**: the 90% interval of the paired difference in municipal mean |ln(P50/low bid)| against the current rule must not lie entirely above 0.

Among the qualifying options, pick the one with the smallest municipal median overshoot. Less than 2 points apart counts as a tie, and a tie goes to the simpler one: W36 < C4+D1 < V2 < V2+D1 < V2+D1+W36 < V2+C4+D1 < V2+C4+D1+W36.

If none qualifies, the locked test set is not opened.

**How to confirm on the locked test set (opened once, recorded in the access log).**
- **Script**: the confirmation script in `handoff/scratchpad/p50fix/confirm/` scores the current rule and the chosen option on the same held-out lettings (paired).
  - The script now supports V2+D1+W36.
  - If another option is chosen, the script is first extended to it and verified on the decoy only (baseline identical to holdout_eval letting by letting, all leak checks passed), and only then is the set opened.
- **Confirmation conditions**, both must hold:
  1. The chosen option's P80 below the low bid ≤ 20%.
  2. The chosen option's median overshoot when over is below the current rule's value on the same lettings.
- **Reported only, not conditions**:
  - mean |ln|, P50 median error, the 1.00–1.13 share, each with a 90% interval;
  - erosion/drainage and other separately.
- **If confirmed**: merge into src, full rebuild, both guards, re-test by year, then go live.
- **If not confirmed**: not adopted, reported as it is, and the option is not tuned because of this result.

**Risks and limits stated in advance.**
- These candidates were designed after looking at the 2024–26 lettings again and again, so the development results are optimistic. The locked test set took no part in these experiments; its result is the one that counts.
- On 3 decoy seeds (59 training lettings held out each), the experiment sub-task found V2+D1+W36's P80 under-share 1.7–5.1 points above the current rule every time, once reaching 23.7%. So it may fail condition 1 on the locked test set.
- The locked test set has about 58 lettings; the 90% interval of the under-share is about ±8 points.

### Addendum to registration 2 (2026-11-20 02:2x, before the re-test results on the new data came out)
The user added at 02:2x: 80% is not a hard gate either; the higher the not-under share the better (going from 70% to 75% also counts as progress); a median overshoot within 13% is ideal, and 15% or 18% is progress as long as it beats what came before. Both goals are "the better, the better", and they trade off: raising P80 in the same model gives fewer unders and more overshoot.

**Neither the pick rule nor the confirmation conditions change**: they already say "the floor does not get worse and the overshoot gets smaller", which is what the user means.

**Only one report item is added**, to compare fairly how accurately each option estimates; it does not enter the verdict: "the overshoot at the same not-under share".
- **Method**: for the current rule and each candidate, on the lettings each has scored, set the P80 multiplier directly so that exactly 75% / 80% / 85% of the lettings are not under, and report the median overshoot when over at that point. Municipal and TxDOT separately.
- **Basis**: this is set directly on the scored lettings, not forward in time; it only serves to compare the spread of the options.

### Development-stage pick for registration 2 (2026-11-20 02:3x, computed mechanically by the rule above, locked test set not touched)
Data: the snapshot after the 02:01 rebuild (experiment sub-task `handoff/scratchpad/p50fix/round3/out_snap2/`, `round4/out_snap2/`).

- **Current rule**: municipal under 15.5%, median overshoot when over 69.0%; TxDOT under 16.3%, median overshoot when over 51.3%.
- **Qualifying**: W36, V2, V2+D1, V2+D1+W36, V2+C4+D1, V2+C4+D1+W36.
  - C4+D1 does not qualify: municipal 2026 under 26.7%, above its cap of 25.2%.
- **Municipal median overshoot when over**:
  - V2+C4+D1: 55.1% (lowest)
  - V2: 56.9%
  - V2+C4+D1+W36: 57.0%
  - V2+D1+W36: 58.7%
  - V2+D1: 59.3%
  - W36: 63.4%
- **Tie**: V2, V2+C4+D1 and V2+C4+D1+W36 are within 2 points of the lowest; by the tie rule the simplest is chosen.
- **Chosen: V2 (the comparables blend).**
  - Municipal: under 16.1% (within the cap every year), median overshoot when over 56.9% (current 69.0%), mean |ln| −0.035 (90% interval −0.054 ~ −0.016).
  - TxDOT: under 16.4%, median overshoot when over 36.3% (current 51.3%).
- **Next step**: per the registration, first extend the confirmation script to V2 (verified on the decoy only), then open the locked test set once.

### Result of registration 2 (2026-11-20 02:38, second opening of the locked test set)
- **How it was run**: `handoff/scratchpad/p50fix/confirm/v2d1w36_eval.py --variant V2 --confirm ...`
  - The data is that of the 02:01 rebuild, file for file identical to snapshot 2 used for the pick.
  - The code md5s all match those of the decoy verification.
  - The access log recorded the "start" and "done" rows automatically.
  - Output: `reports/measurements/holdout_confirm_2_V2_20261120.txt`, `handoff/scratchpad/p50fix/confirm/out/confirm_V2_20261120_023858.json`.
- **Scored**: 57 lettings (of the 59 registered keys, 4 had no usable price rows in the panel and 1 had under 90% of its items priceable).

| | Current rule | V2 | Difference (90% interval) |
|---|---|---|---|
| P80 below the low bid | 14.0% (8 lettings) | 17.5% (10 lettings) | +3.5 points (+0.0 ~ +8.8) |
| Median overshoot when over | 46.3% | 47.4% | +1.2 points (−7.8 ~ +7.7) |
| Mean \|ln\| | 0.309 | 0.280 | −0.029 (−0.069 ~ +0.015) |
| P50 median error | 21.2% | 15.6% | −5.6 points (−10.0 ~ +0.9) |
| Within 1.00–1.13 | 8.8% | 7.0% | −1.8 points |
| Median P80 multiplier | 1.550 | 1.495 | −0.055 |

- **Verdict: condition 1 passes** (17.5% ≤ 20%), **condition 2 fails** (median overshoot when over 47.4%, not below the current rule's 46.3%). **V2 is not confirmed and not adopted.**
- **Facts recorded as they are (described only; the option is not tuned on them)**:
  - V2's P50 is more accurate on unseen lettings: median error 21.2% → 15.6%, close to the engineers' 15%.
  - But the P80 multiplier got smaller, 2 more lettings came in under, and the overshoot did not shrink. This agrees with the development finding that "at the same not-under share, V2's municipal spread is about the same as the current rule's".
  - Erosion/drainage, 9 lettings: neither came in under; V2's median overshoot when over 41.2%, the current rule's 94.5%. Too small a sample; described only.
- This is the second opening of the locked test set. Later decisions need their own registration; since the locked test set has now been opened twice, the next confirmation should preferably also use new lettings after 2026-11-20.

## 3. Confirm the pricing fix chosen in round 5 on the locked test set (registered 2026-11-20 03:1x, before the parser 3b rebuild)
**Background**: round 5 (`handoff/scratchpad/p50fix/PREREGISTRATION_ROUND5.md`) chose F2 on snapshot 2: pure-removal items match only pure-removal history, all other items only non-removal history.
- Municipal: median overshoot when over 69.0% → 60.4%, under 15.5% → 16.1%, mean |ln| −0.015 (interval −0.028 ~ −0.003).
- TxDOT: 48.8% vs 51.3%.
- Report: `reports/p50_fix_round5.md`.

**Which data decides.** The item-classification fix (parser 3b) is in progress; a full rebuild follows and the data will change. Per the round 5 registration, the decision goes by the latest data:
- After the rebuild, round 5 is re-run unchanged on the new snapshot (the same 4 candidates, the same rule).
- What goes to confirmation is the option the round 5 rule chooses on the new data (possibly still F2, possibly another).
- If none qualifies on the new data, the locked test set is not opened.

**Confirmation method (opened once, recorded in the access log).**
- **Script**: the confirmation script in `handoff/scratchpad/p50fix/confirm/` scores the current rule and the chosen option on the same held-out lettings (paired). The script first gets a path for this option (a patched copy of src) and is verified on the decoy only: the current rule identical to holdout_eval letting by letting, all leak checks passed, the confirmation flow run end to end. Only after that verification is the set opened.
- **Confirmation conditions** (as in registration 2), both must hold:
  1. The chosen option's P80 below the low bid ≤ 20%.
  2. The chosen option's median overshoot when over is below the current rule's value on the same lettings.
- **Reported only**: mean |ln|, P50 median error, the 1.00–1.13 share, the comparison with the engineers (overshoot at the same not-under share), each with a 90% interval; erosion/drainage and other separately.
- **If confirmed**: apply the patch (e.g. F2's `round5/patch_F2.diff`), full rebuild, both guards, re-test by year, then go live.
- **If not confirmed**: not adopted, reported as it is.

**Notes.**
- The locked test set has been opened twice (registrations 1 and 2); this will be the third time.
- The current rule's results on these lettings have been seen twice (registration 1: 13.8% under; registration 2: 14.0% under, 46.3% overshoot), but the chosen option has never been computed on the locked test set.
- About 57 lettings, wide intervals: about ±8 points on the overshoot difference, about ±5 points on the under difference.

### Addendum to registration 3 (2026-11-20 04:0x, before the round 5 re-run on snapshot 3 started)
- **The rebuild used parser .24c, not just 3b**:
  - .24 (3b): items classified by their head noun; "remove and rebuild" filed by what gets built; new families for box culverts and complete street lights.
  - .24b: material supply (delivered to a yard or on site, picked up at the plant, material only) goes to other, so supply contracts stay out of the construction pool.
  - .24c: milling and thin treatments (tack/prime coat, seal coat, microsurfacing, crack sealing) split out of the asphalt pavement family.
- **All three change only the item classification**; the estimator code is unchanged (`src/estimate_low_bid.py` md5 `aeb59952…`). This entry was written before the re-run on snapshot 3 started, before any candidate's result on the new data was seen.
- **Already seen**: the current rule scored forward by year on the new data (locked test set not touched). Municipal 2024–26: median overshoot when over 56.5%, under 16.5%.
- **Snapshot 3**: `handoff/scratchpad/p50fix/clean_snapshot_3/`, master_panel `ebedee86…`, file list in `handoff/scratchpad/p50fix/SNAPSHOT_3.txt`.
- Everything else as in the original registration 3.

### Result of registration 3 (2026-11-20 04:22, third opening of the locked test set)
- **Lettings**: 56 scored by both sides. B scored 57, the variant 56; the 1 scored by B only: F1 does not price a line without a sized cell, so this letting fell below 90% priced.
- **B (current)**:
  - P80 below the low bid 9/56 = 16.1%;
  - median overshoot when over 35.9%;
  - mean |ln| 0.290, P50 median error 18.4%;
  - within 1.00–1.13 16.1%, P80 multiplier 1.396.
- **V2+F1+F2**:
  - P80 below the low bid 11/56 = 19.6%;
  - median overshoot when over 31.0%;
  - mean |ln| 0.262; P50 median error 13.6%, 4.8 points below B (90% interval −9.7 ~ −0.1);
  - in the band 12.5%, P80 multiplier 1.311.
- **Verdict**:
  - Condition 1, P80 under-share ≤ 20%: 19.6%, met, just inside the line (11 lettings; 20% of 56 lettings is 11.2).
  - Condition 2, median overshoot when over below B: 31.0% < 35.9%, met.
  - **Both met: confirmed.**
- **The intervals are all wide**:
  - overshoot difference −4.9 points (−14.0 ~ +7.9);
  - under difference +3.6 points (−3.6 ~ +10.7);
  - mean |ln| difference −0.028 (−0.069 ~ +0.017).
- **By group (reported only)**:
  - On the 9 erosion/drainage lettings the variant is worse: under 0% → 11.1%, overshoot 59.3% → 67.2%, in the band 22.2% → 0%.
  - Other 47 lettings: under 19.1% → 21.3%, overshoot 34.7% → 30.3%.
  - The year-by-year table is in the log.
- **Next step (per registration 3)**: merge into src, full rebuild, run both guards, re-test by year, then go live.
  - V2+F1+F2 has no ready-made patch; the comparables method (V2), F1 and F2 must first be brought into src.
  - Once merged, check letting by letting that it matches the implementation used for the confirmation: both the forward scores and the decoy must agree.
- **Records**:
  - Log: `reports/measurements/holdout_confirm_3_V2F1F2_20261120.txt`.
  - Two access-log rows: start 04:21:37, done 04:22:51.

## 4. T1 (TxDOT only) goes live on forward evidence; prospective check on new TxDOT lettings after 2026-11-20 (registered 2026-11-20 05:4x, before it was applied)
**Background.** Round 6 chose T1 on snapshot 4, against the current production V2+F1+F2 as baseline (registration `handoff/scratchpad/p50fix/PREREGISTRATION_ROUND6.md`, md5 `ddc945cb…`; report `reports/p50_fix_round6.md`).
- **What T1 is**: on TxDOT only, it adds C4 (mobilization priced as a share of the schedule, exact matches first) and D1 (a competition discount that varies with job size). Municipal is unchanged letting by letting.
- **TxDOT 2023–26, 796 lettings**:
  - median overshoot when over 37.2% → 31.3% (−5.9 points, 90% interval −8.0 ~ −3.0);
  - mean |ln| −0.027 (−0.034 ~ −0.020), P50 median error 20.2% → 16.6%;
  - P80 under-share 16.7% → 16.0%. 2026 is 22.5%, against a per-year cap of 23.6%.

**Why it is not confirmed on the locked test set.**
- The locked set holds municipal lettings only, and T1 leaves municipal unchanged letting by letting, so a confirmation could show nothing.
- TxDOT has no locked set.
- T1's fitted quantities come from TxDOT rows only. Checked at 05:40: neither TxDOT source (txdot, txdot_archive) has a single internal or public_test row.

**Decision.**
- T1 goes live under the rule registered for round 6.
- The switch `estimate_low_bid.pricing_rule(txdot_c4d1=False)` can turn it off at any time.

**Prospective check (to be run later; written before any new letting appeared).**
- **When**: once 100 lettings bid after 2026-11-20 have appeared in the DFW TxDOT data, or on 2027-03-31, whichever comes first.
- **How**: with the production of that time, on the same new lettings, score forward in time with T1 on and with T1 off.
- **Two conditions**:
  1. T1 on: P80 below the low bid ≤ 20%;
  2. T1 on: median overshoot when over below T1 off.
- **If not met**: if either condition fails, T1 is switched off and the result is reported as it is.

**Known risks (written down, to be looked at then).**
- TxDOT 2026 P80 under-share 22.5%.
- Bridge maintenance, 72 lettings: under-share up from 20.8% to 26.4%.

## 5. Confirm MC from round 10 (municipal lines priced from municipal price cells) on the locked test set, after a re-run under the "not covered" scope on the .26 data (registered 2026-11-20 10:3x, before the re-run and the tooling started)
**Background.** Round 10 chose MC on snapshot 5. Registration `handoff/scratchpad/p50fix/PREREGISTRATION_ROUND10.md`, md5 `0eccbdc5…`; report `reports/p50_fix_round10.md`.
- **What MC is**: when a municipal line is priced, the same key first uses a cell holding municipal lettings only (at least 3 municipal lettings before the pricing date), and the mixed cell only when that is not enough.
- **Result on the 145 municipal lettings of snapshot 5**:
  - median overshoot when over 51.3% → 45.0% (−6.3 points, 90% interval −8.5 ~ −0.2);
  - P50 median error 26.0% → 20.6%;
  - under-share unchanged at 18.6%, 26.8% in 2026.
- **TxDOT**: unchanged letting by letting.

**Two things that change before this confirmation (both unrelated to MC itself).**
1. **Parser .26 is live.** The rebuild finished at 10:31, the guards passed, master_panel `ed742d89…`. The current rule on the new data: municipal 144 lettings, overshoot 48.6%, under 18.1%, error 24.5%.
2. **The "not covered" scope (the user's decision at 10:00).**
   - The rule is in `src/coverage.py`, md5 `5d14769b…`, fixed before any scoring under the new scope.
   - Uncovered lines are not priced.
   - When judging accuracy: our covered estimate against the low bid minus the low bidder's own amounts on those lines.
   - A sensitivity version is computed as well: deducting each line's median bidder amount instead.
   - It starts only once the patch is installed.

**What decides.**
- After the scope patch is installed and the estimator rebuilt, snapshot 6 is made.
- On snapshot 6, round 10 is re-run exactly as registered: B and the three candidates MC, CORE and CORE+LS, the same rules (a)(b)(c) and the same tie rule, B and the candidates all under the new scope.
- What goes to confirmation is the option the re-run chooses (possibly still MC, possibly another, or none at all).
- If none qualifies, the locked test set is not opened.

**Confirmation method (opened once, recorded in the access log).**
- **Tool**: the new paired mode of src/holdout_eval.py (a switch comparison: B = switch off, variant = switch on), scoring both sides on the same held-out lettings.
- **Verify first**: on the decoy only. It must:
  - with the switch off, match holdout_eval's earlier scoring letting by letting;
  - pass every leak check;
  - run the flow end to end.
  Only after that verification is the set opened.
- **Confirmation conditions** (as in registrations 2 and 3), both must hold:
  1. The chosen option's P80 below the low bid ≤ 20%;
  2. The chosen option's median overshoot when over is below the current rule's value on the same lettings.
- **Reported only**:
  - mean |ln|, P50 median error, the 1.00–1.13 share, each with a 90% interval;
  - erosion/drainage and other separately;
  - the result when the uncovered lines are deducted at each line's median bidder amount;
  - the result under the full-price scope (uncovered lines not taken out).
- **If confirmed**: apply the patch, full rebuild, run both guards, re-test by year, then go live.
- **If not confirmed**: not adopted, reported as it is.

**Notes.**
- The locked test set has been opened 3 times; this will be the 4th. MC has never been computed on the locked test set.
- About 56 lettings, wide intervals.
- The locked set holds municipal lettings only, which fits MC changing municipal only.

### Addendum to registration 5 (2026-11-20 10:40, after the scope patch went into src, before snapshot 6 and the re-run)
**Two changes.** Both were decided after seeing the forward scores the sub-task computed on snapshot 5 under the v1 scope. Recorded here as it is: those scores included the current rule's and MC's.

1. **The uncovered rule becomes v2: `src/coverage.py`, md5 `1d3f16a9…`** (v1 was `5d14769b…`; the original is kept at `handoff/scratchpad/coverage_scope/coverage_v1_5d14769b.py`).
   - Only five "wrong meaning" cases were changed, all pointed out by the integration sub-task while reading schedules line by line:
     - cleaning and painting a bridge's railing was classed as a prefab bridge;
     - a temporary (rented) generator was classed as equipment;
     - relocating or resetting existing equipment was classed as the equipment itself;
     - allowance wording such as contingency and unforeseen was classed as equipment;
     - HVAC inside a building was classed as the whole building.
   - In addition, the trailing form of "bridge" must now be directly adjacent.
   - The seven classes and every other rule are unchanged; the self-test grew from 29 to 36 cases, all passing.
2. **Rule (b) for "not covered as a whole" is switched off.** It used to say "if one LS line describes the whole facility, the whole letting gets no estimate".
   - Because of a single line, "lift station complete in place", in Mesquite 25-8014, it judged that whole 248-line, $34 million schedule unfit for an estimate.
   - The user's principle is "price what can be priced, list what is not covered, judge accuracy on the covered part only". That holds for facility-centred projects too.
   - Rule (a) stays: when uncovered lines are more than half of the schedule, the whole letting gets no estimate.
   - In `src/estimate_low_bid.py` this is implemented as `WHOLE_FACILITY_RULE = False`. Each uncovered line is still flagged `whole_facility`.

Everything else as in the original registration 5: snapshot 6 is made after the estimator is rebuilt under the new scope; round 10 is re-run unchanged; the confirmation uses the paired mode; the same two confirmation conditions.
- **Time correction (added 10:5x)**: the comments in `src/coverage.py` v2 and in `src/estimate_low_bid.py` say "~11:00"; the actual change was at about 10:38 (the two files' modification times are 10:39:24 and 10:39:53). The comments were left as they are so as not to change the registered md5s.

### Registration 5: re-run result and the option sent to confirmation (2026-11-20 11:2x, before the locked set was opened)
- **Re-run set-up**: snapshot 6, the "not covered" scope, re-run exactly by the rule registered for round 10 (report `handoff/scratchpad/p50fix/round10b/`).
- **Result**: all three candidates qualify. By the registered tie rule, **CORE** (MC + E + F1P + T2 + D) is chosen, not MC.
  - Why: CORE has the lowest municipal median overshoot (42.0%), CORE+LS (43.3%) is within 2 points, and the simpler of the two is taken.
  - MC is 44.4%, 2.3 points above CORE, which is not a tie.
- **CORE vs B (the same 142 municipal lettings)**:
  - median overshoot when over 49.0% → 42.0% (−7.0 points, 90% interval −12.0 ~ −3.0);
  - P50 median error 24.1% → 19.8%;
  - under-share unchanged at 18.3%, 25.0% in 2026 against a cap of 25.5%: one letting short of breaking it.
- **Patch**: `handoff/scratchpad/p50fix/round10b/patch_CORE.diff`, md5 `1c5d3f99…`.
  - Applied to src with all five switches off by default; production unchanged.
  - The preset `round10_core` turns the five switches on at once.
- **Checks before confirmation (11:1x–11:2x)**:
  - self-tests all pass; the holdout self-test all passes;
  - the full guard PASSED, 8 of the 9 quantities in section 1e GATE HELD;
  - the paired rehearsal on decoy 7 normal;
  - the access log untouched.
- **How it is confirmed**: `--compare-switch round10_core --confirm`. B has all five switches off, the variant all on.
- **Confirmation conditions unchanged**:
  1. The variant's P80 below the low bid ≤ 20%;
  2. The variant's median overshoot when over is below B's value on the same lettings.
- **Known risks** (written down before opening):
  - under the full-price scope CORE fails the 2026 floor;
  - 1 more letting under in the erosion/drainage group;
  - T2 turns a few lines back into unpriced;
  - on the decoys CORE's under-share goes up to 19.0%, so condition 1 may be tight.

### Result of registration 5 (2026-11-20 11:23, fourth opening of the locked test set)
- **Lettings**: 48 scored by both sides. B and the variant each scored 49, each with 1 letting scored by one side only.
  - Of the 59 keys registered at the draw, 46 were scored this time; another 3 scored keys are not in the registry because parser .25 renamed the keys; the files did not change.
- **B** (round10_core off, i.e. current production):
  - P80 below the low bid 9/48 = 18.8%;
  - median overshoot when over 30.4%;
  - mean |ln| 0.231, P50 median error 15.2%;
  - in the band 14.6%, P80 multiplier 1.391.
- **CORE** (round10_core on):
  - P80 below the low bid 14/48 = 29.2%;
  - median overshoot when over 33.4%;
  - mean |ln| 0.216, P50 median error 15.8%;
  - in the band 10.4%, P80 multiplier 1.310.
- **Verdict**:
  - Condition 1, under-share ≤ 20%: 29.2%, **not met**. The difference is +10.4 points, 90% interval +4.2 ~ +18.8, the whole interval above 0.
  - Condition 2, overshoot below B: 33.4% > 30.4%, **not met**.
  - **Neither condition is met: not confirmed, not adopted.** The five switches stay off by default; production unchanged.
- **Reported only**:
  - Slightly better accuracy: mean |ln| −0.016 (−0.031 ~ −0.001).
  - But the P80 multiplier fell by 0.08, and on the locked set 5 more lettings came in under.
  - Erosion/drainage, 6 lettings: under-share 0 on both sides, overshoot 60.3% → 50.8%.
  - Other, 42 lettings: under 21.4% → 33.3%.
  - Sensitivity with the uncovered lines deducted at each line's median bidder amount: B 18.4% / 30.5%, CORE 28.6% / 30.9%; the same conclusion.
- **Records**:
  - Log `reports/measurements/holdout_confirm_4_round10_core_20261120.txt`;
  - Two access-log rows: start 11:22:53, done 11:23:42.
- **Note**: the locked test set has now been opened 4 times. Future confirmations use new lettings after 2026-11-20, as a prospective check.

## 6. Municipal changes waiting for a prospective check (recorded 2026-11-20 19:0x)

The locked test set has been opened four times. Municipal changes chosen in later development rounds are therefore confirmed on new DFW municipal lettings dated after 2026-11-20. Until a change passes its check, it stays in the code with its switch off.

| Round | Change | Preset | Registration | Development result (municipal, forward) |
|---|---|---|---|---|
| 11 | Municipal price cells + E + F1P + D (CORE without T2) | `round11_core_not2` | handoff/scratchpad/p50fix/PREREGISTRATION_ROUND11.md, md5 2ffee091… | snapshot 7 (parser .27), 2024–26: median overshoot 51.4% → 38.2%, P80 under 16.6% |
| 13 | L: municipal price level for band / family-tier cells dominated by TxDOT lettings | `round13_l` | handoff/scratchpad/p50fix/PREREGISTRATION_ROUND13.md, md5 1710c5e7… | snapshot 9 (parser .29), 2024–26: overshoot 43.1% → 38.0% (−5.2, 90% interval −7.2 to −1.1), P80 under 16.1% → 14.5%, P50 error 19.1% → 19.4% |

**Rule, for each change separately:**
- **When:** once at least 40 DFW municipal lettings dated after 2026-11-20 are in the data and scorable.
- **How:** score production and the change forward on them, paired, with the code and data of that time.
- **Pass:** the change's P80 is under the low bid on at most 20% of them, AND its median overshoot is strictly below production's on the same lettings.
- **Outcome:** a change that passes is switched on; a change that fails stays off and is reported as is.

**Notes on round 13:**
- **Where the gain comes from:** mostly from a tighter forward P80 margin (multiplier 1.309 → 1.288). With production's margin it is −3.1 points, and that interval crosses 0. This is why it waits for the check.
- **Report jobs of $2M and more separately.** On those its under-rate went from 25.9% to 27.6% in development.
- **Round 13's other arms:** shrinking prices backed by a single earlier letting (T), and T+L, did not pass or tied and lost on simplicity.
- **Round 12** (lump sums as a share of the job, size-classed centring) did not pass and is not pending.
- **Records:** reports/p50_fix_round13.md; patch applied 2026-11-20 19:0x with the switch off. Production is unchanged.

### Round 18: switched on, with a prospective switch-off check (2026-11-21 15:20)

Rounds 16 + 17 (X1/B80): bidder counts above the discount table's top bin priced off the top bin, the abandonment identity (AB), and the P80 divisor and guard level from production B (B80). Registered in handoff/scratchpad/p50fix/PREREGISTRATION_ROUND18.md (md5 2c1e265f5ae9333bb275111cdd00bc1b) and judged by ADOPTION_RULE_2026-11-21.md. It passed track T and track U on the common lettings: municipal overshoot 45.78% -> 45.54% (90% interval -1.05 to -0.05), P50 error 20.20% -> 19.88%, P80 under 14.29% in every year, TxDOT unchanged. Unlike rounds 11 and 13 it is on in production (src md5: estimate_low_bid bd51fdad..., item_tokens 79738052...), because both markets passed on forward evidence and the floor did not move.

**Switch-off rule:** once at least 40 DFW municipal lettings dated after 2026-11-20 are scorable, score production and production B (round 18's switches off) forward on them, paired. Switch round 18 off in both markets (discount() and tokens() are shared) if its P80 is under the low bid on more than 20% of them, or its median overshoot is more than 1.0 point above B's on the same lettings. Lettings only round 18 prices (above the top bin) are reported apart. Records: reports/p50_fix_round18.md; handoff/scratchpad/p50fix/round18/INSTALL.txt.

### Round 20 arm G: switched on, with a prospective switch-off check (2026-11-21 18:12)

Parser .34b = .33 plus three family rules: flashing beacons, flashers, crosswalk lights, signal poles and mast arms to traffic signals; markings named by their line (stop bars, solid / broken / double yellow, raised markers, marked crosswalks) to pavement marking; signs named by an MUTCD code or a panel size to signing. The estimator is unchanged. The round's registered arms (F, F+C) failed; G was registered afterwards, in handoff/scratchpad/p50fix/PREREGISTRATION_ROUND20_ADDENDUM1.md, on the same data, so it is post hoc. It passed track U of ADOPTION_RULE_2026-11-21.md on the common 234 municipal lettings: P80 under 32 lettings, unchanged in each year; median overshoot 45.25% -> 44.56%; P50 error 19.67% -> 19.43%; line sum |ours - median bid| -0.25% (90% interval -1.80 to -0.19 $M). TxDOT was not worse. Because it is post hoc, it carries the same check as round 18.

Installed 18:12-18:52 by a full rebuild (every guard passed). The five external-only reference and calibration files match the round's own run byte for byte (price_reference e035c3f3, band fa3e6779, tokens b383dcc3, calibration 1c0b73f0, TxDOT T1 10acbe45). Production forward, full windows: municipal 2024-26, 235 lettings, P80 under 13.62%, median overshoot 44.80%, P50 error 19.52%; TxDOT 2023-26, 807 lettings, 15.49% / 31.46% / 16.10%, as INSTALL.txt expected. Algorithm work stopped after this round (user, 2026-11-21 18:23).

**Switch-off rule:** once at least 40 DFW municipal lettings dated after 2026-11-20 are scorable, score production and production with the .33 parser (a full rebuild each) forward on them, paired. Revert the parser file and rebuild if the P80 under rate is above 20%, or the median overshoot is more than 1.0 point above the .33 run's on the same lettings. Records: reports/p50_fix_round20.md; handoff/scratchpad/p50fix/round20/install/G/INSTALL.txt.

## Source fingerprints after the handoff refactor (2026-11-21 23:33)

Not a registration: a record, so that the md5 values quoted above can be matched to the files in the repository.

To publish the whole pipeline, content that named private test files left the code: a private local configuration (`src/local_config.py`) now supplies it on the owner's machine, comments were reworded, and report text written by four modules was translated to English. No logic changed.

- **Verification:** a full rebuild with an empty parse cache (1,686 files parsed again). 80 of the 81 CSV tables in `data/clean` are byte-identical to the tables of the round 20 arm G install; the 81st (`award_reconciliation.csv`) differs in one translated label that nothing reads back. Both guards passed. The app prices 400 public lettings identically before and after.
- **md5 now:** `src/estimate_low_bid.py` c1edaaf5f380148dffc468746a6ead80 (a comment only; the token stream is identical); `src/parse_bidtabs.py` 543bec67c54da119c0d243ff9bd537f1 (parser version unchanged, `.34b`); `src/build_master.py` 6174374a525d151a1127577928d5219c; `src/train_test_guard.py` 3225a66222e3f64d07ac0c242bc5e9d9.
- **Unchanged:** `src/holdout_eval.py` cb152bd0…, `src/item_tokens.py` 79738052…, `src/coverage.py` a2e99bb7….

Older md5 values in this file refer to the same logic.

## Round 23 prospective municipal confirmation (2026-11-22 23:05 UTC)

The frozen Round 23 candidate passed development track U. Its development
registration has SHA-256
`ddaca2bda918b53d9c4935a5855f2bc04800d506300e615b7ffef6ff49e812ff`.
The owner's amendment to exclude lump-sum units from all item metrics has
SHA-256 `8e517e31de5896f34e26b1cbc3292daa43b28321d829b8b1ff8f30013293637b`.

Compare this single rule with the original estimate on the first 40 independently
verified, scorable DFW municipal lettings opening after 2026-11-20. Log each
source and any exclusion at intake. Seal both predictions before scoring each
letting, use only evidence available before its opening, and evaluate the
decision once the cohort is complete. Keep complete schedules, including LS,
for the project metrics. For unit-price metrics require the same known
physical unit and item, a positive quantity, and at least three distinct
actual bidder unit prices. Exclude LS and its source spellings from both arms
before all item statistics. Report how many pairs and projects the rule
actually changed. Report a printed engineer estimate separately when present.

Apply track U on this cohort. P80 must meet or exceed the low bid on at least
80% of projects, with no increase in its under rate overall or in any
represented opening year. For the sum of absolute unit-price errors times
quantity, the upper end of the paired 90% interval must be below zero and the
median absolute log unit-price error must not increase. Use 2,000 project-level
resamples, seed 20261119. For median absolute P50 error and median conditional P80
overshoot, the lower ends of the paired intervals must be at most zero, and
the point increases at most 0.5 and 1.0 percentage points respectively.
Require identical TxDOT predictions and matching project scope and price
availability. Keep the incumbent if confirmation fails or the data cannot
establish improvement. Report older or non-DFW independent replays separately.
The four-opening locked set stays sealed.


## Project accuracy on covered, non-lump-sum work (2026-11-22 Central)

Registered before rescoring the public line receipts. This owner-directed change
supersedes the project-score scope of earlier registrations for future comparisons.
Keep their original receipts. Issue the forecast on the complete bid schedule.
For P50, P70 and P80 include only covered, non-LS lines on both sides. Keep the
original base low bidder throughout. Use its extended amounts on the retained
lines. Score any printed engineer benchmark on those identical lines. Require
the same eligible positions across both arms for an adoption comparison.

Keep specified fixed amounts at face value. At each forecast percentile allocate
the balance of the issued estimate in proportion to covered variable market
amounts, then sum the retained lines. A job with no eligible lines, no positive
actual subtotal, unresolved eligible prices, or missing winning extensions has
no score. Count every disposition. Do not change model fitting, forecasts, or
the worksheet to implement a metric. Report signed and absolute percentage error
and the share at or above the actual, one vote per scored letting. Apply the
existing P80 floor of 80% on this scope. Historical whole-bid coverage does
not establish that floor here. First replay the five already-reviewed historical
city/county schedules with date-specific quantity and calibration forecasts.
This descriptive replay cannot confirm an adoption decision.

## Recurring reserved municipal full-project check requested by the owner

Registered on 2026-11-28 Central time, before opening version 2 for this check. Starting with the recent exact-item candidate f9cad8395bc55ead9116ad8a246693bb0ed5faeb against the retained strict-first unit control b1378263d2ab3fe597b8331602f6f1fb95b9b0ef, run every finished and frozen algorithm on the same original reserved 59 municipal lettings (71 source files in the version 2 registry). Record both frozen revisions and the training-data digest before each subsequent comparison. The current training quote digest is b43558ce42b4725a0b70f5e6efcfc4e1f4340c3ebfc29141a04bdedd5b643320. Keep the test originals out of donors, index construction, parameter and percentile fitting. The owner now explicitly wants repeated testing of each finished version on this set. This supersedes the previous four-opening limit for this specific recurring benchmark. Repeated use makes this an ongoing test benchmark. Reserve genuinely new, prospectively sealed lettings as a separate independent check.

The owner's accuracy measure is the whole comparable project amount after removing every lump-sum and not-covered line. Use the original unique full-base low contractor before exclusions. Freeze the applicable base scope and price-free input rows; keep the same eligible row identities, printed quantities, payment units and exclusions in both models and the actual bid. Exclude separately priced alternates, owner allowances and manual or worksheet inputs from the modeled physical scope. No lump-sum or not-covered quote may affect any parameter. Do not add contingency or worksheet rounding to either side. For each percentile sum every eligible quantity times its as-issued model price, and compare with the original low contractor's extensions on exactly those rows. Withhold a complete score if any eligible positive-quantity price or original extension is missing, the original basis is ambiguous, or the subtotal cannot be reconciled. Do not reclassify a model miss as not covered, pick the contractor that is cheapest on the reduced basket, or use the partial covered value as the whole project.

Count every enrolled letting in the denominator. Report the complete matched count for P50, P70 and P80; median absolute percentage project error per arm; the signed error and not-under count; and paired counts improved, worse or tied. Report incomplete projects and scope/evidence holds explicitly. No unit benchmark, partial subtotal, software test or development replay substitutes for this result. If neither model has a jointly scorable letting, report the accuracy as unavailable. Record the opening before reading the cohort; preserve the source, scope, model and forecast fingerprints and log the result or interruption. Reuse the independently vetted test materials in subsequent frozen evaluations. Keep project-specific test outcomes away from parameter design.

## Bottom-up unit prices with a separate project risk allowance

Registered on 2026-11-28 Central time (2026-11-29T04:07Z) before implementation or scoring. The owner requires the most accurate practical individual unit rates, and project recommendations that meet the low bid on the intended share of complete projects while staying as close as practical on those projects. Preserve the retained strict-first municipal median unit policy at b1378263d2ab3fe597b8331602f6f1fb95b9b0ef. Sum its eligible P50 extensions for the base subtotal. Hold any subtotal with a missing eligible unit price or uncertain original scope. Never apply a project factor to a unit rate.

Use only earlier, development-set public lettings with an independently verified complete comparable base scope and sealed forward P50 unit estimates. For one vote per independent letting, compute original low-contractor covered non-LS subtotal divided by the model's same-scope unadjusted P50 subtotal. Exclude LS, owner amounts, Not Covered, alternates, engineer prices and contingency from both amounts. Use at least ten independent, strictly earlier complete municipal votes. Sort these ratios and use the smallest empirical multiplier that reaches the nominal P70 or P80 share, using the one-based rank ceil(p times n) and a minimum multiplier of 1.0. If the evidence is insufficient, mark the project recommendation unavailable. Report the risk amount as a separate difference between the risk-adjusted and the base subtotal.

Check exact unit-rate and base-subtotal invariance before evaluation. On complete same-scope cases, report the number and share at or above actual for P70/P80, median overshoot conditional on meeting actual, and the number and median magnitude of shortfalls. Compare with the retained control's summed unit-percentile estimates on common complete cases and disclose any lost project coverage. Report paired unit error independently against the original base low contractor on matching verified positive rates, taking the median within each project and then across projects. Confirm coverage of at least 70% at project P70 and 80% at project P80 and require a reduction in typical overshoot at equal or better coverage to adopt the corresponding recommendation. Freeze and record model and data revisions before recurring testing on the 59-project roster. No result from that roster may enter fitting or selection. Keep deployment subject to separate prospective validation and the published release gate.

## Complete municipal unit coverage from verified earlier bid originals

Registered on November 28, 2026 Central time (November 29 at approximately 04:23 UTC), before extracting or scoring any added rates for this round. Test whether additional original public quote positions can fill missing estimates on the existing frozen municipal development rosters. Select records on price-blind gaps and public source identity. First audit Coppell 2020-5466, Watauga Meadowlark, and Saginaw Old Decatur and WJ Boaz. Require the exact opening, a dated public record of the full detailed quote grid, and unambiguous original unit, quantity, specification and base position identity. A pay position must be independently matched to all contractor columns used for its median. Reject ambiguous alternatives, raw unit conversions without original evidence, engineer estimates, lump sums and Not Covered. Keep the external benchmark and all 59 reserved contracts out of the reference additions, including source aliases.

Compare one frozen augmented dataset with the strict-first median control, leaving unit matching, the two-year window, inflation and aggregation rules unchanged. Use the earlier of issued forecast and opening as the availability cutoff. Report each independently verified project's issued and held positions, absolute unit-price error on identical eligible original low-contractor positions, newly supported scope and the number of complete same-scope project subtotals. Evaluate total not-under share and typical overshoot only on jointly complete projects. Freeze the exact admitted donor identities and the data digest before running the development comparison and before reopening the registered 59. Require a gain in complete municipal project coverage with no deterioration in matched unit accuracy or complete project not-under performance before considering adoption. Preserve the P80 coverage floor and separate prospective validation.

The source intake was frozen before any new forecast or outcome comparison. Candidate code is 1ccbedd18581b56dcbb63b258866a937effdd03b. It retains the previous verified-availability calculation and binds the three-source trial to its own verified ledger. The 265 original pay positions are Coppell 2020-5466 (113; opened 2020-11-19; full grid public by 2021-01-08), Watauga Meadowlark (64; opened 2020-02-14; full grid public by 2020-03-09), and Saginaw Old Decatur and WJ Boaz (88; opened 2021-02-24; full grid public by 2021-03-02). The original observation digest is b43558ce42b4725a0b70f5e6efcfc4e1f4340c3ebfc29141a04bdedd5b643320. The augmented observation digest is 37858a3cc04c550c8f8b72aa77d00acb6bc0771242600c3decc511da85aff669. The verified source ledger digest is db611bfbbcf9f8b93905037b6e9029cb40aa3a489fba40c27712d5f25f3b375f. The source and table seal digest is b95a28cb2355adc04d1e99d422497a773ae96cb3e4637df94898df5c28c83c74.

Final pre-forecast source review superseded the preliminary intake above. Apply the existing exclusion of unclassified payment positions. The qualified roster is Coppell 104, Saginaw 86, and Watauga 64, for 254 total original positions. The 11 removed positions were the nine unclassified Coppell positions and two unclassified Saginaw positions. Preserve the separately held, unverified red-cell correction and all original scope refusals. No forecasts were issued from the preliminary intake. The final frozen quote table SHA-256 is cbb3b75efa043330b93aa388bbb7d15531b7f86f030763d3c0e1343d4e785cd4. The final ledger SHA-256 is 5a0beea9edb180dff816935a7457a73f759b5efe233ab4ff99d86450162d8f20. The final intake seal SHA-256 is 46cfe13f4fb1682ccdce1b8586df3c72c5157c40714667f617f5fe7729d20012.

## Prospective municipal control forecasts issued before the December 2026 and January 2027 openings

Registered November 29, 2026 Central time, before issuing these forecasts. Reserve all four contracts and their aliases from reference prices, inflation, parameter fitting and candidate selection. This cohort is separate from the existing 59-project recurring benchmark and earlier production-model receipts for some of these contracts. Enroll the published base forms without screening for the number of prices the control can produce. Dates and times below are Central.

- Rockwall County Cedar Creek Dam No. 9, RFP 013-10-26. Submission and opening December 14, 2026 at 10:00 a.m. Twenty-two base positions, including eleven lump sums. Source: county [bid package](https://rockwallcountytexas.com/DocumentCenter/View/14962/RFP-013-10-26-Cedar-Creek-9--Bid-Package---Parts-I-II-III), pages 5 and 35. Original form SHA-256 `2decf2dfb1fc9985bb511085c8c9590fa27b9d9ae2f8cb2a7baf1a9a273000fd`. Price-free takeoff SHA-256 `8afe55162403244b57ec06939ba809b91b923b60389372ef89ab0c458c515974`.
- City of Austin West 17th Street Water and Wastewater Pipeline Renewal, CLMC1159. Submission December 17, 2026 before 2:00 p.m. and opening at 3:00 p.m. Eighty-four base positions on pages 57 through 61, including two lump sums. The two owner allowances on page 62 are outside the price-free takeoff. Use the printed page and row to distinguish repeated item codes. Source: city [solicitation](https://financeonline.austintexas.gov/afo/account_services/solicitation/solicitation_details.cfm?sid=143541). Original form SHA-256 `c5dbb8ad0eef900172b108f7c0140d8071f7c38afae1a46ba857442f5c717a50`. Price-free takeoff SHA-256 `c174cfe01bc6853168ed4af8081493ca4694e33eccdefea41bb944341b2e06a3`.
- City of Waco Texas Central Parkway Concrete Intersections, RFB 2026-072. Submission December 22, 2026 at 2:00 p.m. and opening at 2:01 p.m., as confirmed by Addendum 1. Thirty-nine base positions on pages 15 and 16, including seven lump sums. Source: [state solicitation notice](https://www.txsmartbuy.gov/esbd/RFB2026-072) with the city-issued form and addendum. Original form SHA-256 `a48ec5d169c27d54d10f64cab765b37e43da354868b23207fea9b24979c7ff68`. Price-free takeoff SHA-256 `b9c7e0ae026c60a307e0a87bd085846be2d38795e88a70391178c95a0dd06e64`.
- Van Zandt County Cedar Creek Dam No. 103, RFB 27-01. Submission and opening January 12, 2027 at 10:00 a.m. Twenty-five base positions, including eleven lump sums. Source: county [bid package](https://www.vanzandtcounty.org/upload/page/2695/2027%20DOCS/Cedar%20Creek%20103%20Repair%20-%20Bid%20Package%20-%20Parts%20I-%20II-%20III.pdf), pages 5 and 35. Original form SHA-256 `e6949dc12c29e385c8ddce97da220338f53c928b22dc5f90b320fa5118c2cbaf`. Price-free takeoff SHA-256 `c79c4be18f608345167bdce209a1f713331f98ce2b0f254851b1b1c6eebf5a44`.

Use the retained strict-first unit control `b1378263d2ab3fe597b8331602f6f1fb95b9b0ef` and the original quote table SHA-256 `b43558ce42b4725a0b70f5e6efcfc4e1f4340c3ebfc29141a04bdedd5b643320`. Verify that all admitted municipal observations and direct references precede the actual forecast issuance date. Preserve printed payment scales and quantities and hold unrecognized payment units. The public form recheck receipt SHA-256 is `6ded02cb0328492dd7b7129499231019c1d99c34df8a40bbde546d885abdad0d`. Save the prediction and its seal before the earliest verified submission deadline. Record any new addendum by form version. If issued quantities, scope or basis differ from the final original, keep the original prediction and hold its project comparison. A replacement prediction must itself be issued before submission.

After opening, require the original complete returned base grid or a complete equivalent official grid, a unique original full-base low contractor, and an eligible subtotal on identical positions for the forecast and that contractor, with no lump sums, owner allowances, Not Covered positions, alternates, contingency or worksheet rounding. Quantities, printed payment units and extensions must reconcile. Carry missing eligible prices and unresolved original scope as explicit holds. Report coverage, signed and absolute error, and P70 and P80 not-under counts before judging overshoot. Four enrolled projects alone do not establish the release gate. Where a candidate has a matched pre-opening receipt, apply the existing matched-scope accuracy, not-under and overshoot requirements.

The four-control forecast seal was completed at `2026-11-29T06:14:17.331065Z`, before the earliest verified deadline. Registration commit `6ac4aa53aeebd35b7f4a04780039e2457679b441`; enrollment SHA-256 `a70a2a279aa8450b68b66fad66e3d1b64f6281a5f97b5b2f93c782ae3a0689ec`; normalized requests SHA-256 `cb8a1c75d1324726a3e84741941c39ed0cc2d1ac231bed8ee88b343a77ef303a`; forecasts SHA-256 `4e13f556cae246b5d1c8e87beb9f313ce2fc91c0a04a48d68ab89ba3e675d832`; seal SHA-256 `325063150f565bdcff6addf1511abc434f51caaa5b8e969be6a32efc4911f918`. The last precise municipal opening in the frozen quote table was November 6, 2026. No opening outcomes were requested or observed.

Of 170 original positions, 31 lump sums were excluded. The control priced 30 of the other 139 at all three levels. Published position counts with rates were 2 of 11 for Rockwall County, 14 of 82 for Austin, 14 of 32 for Waco, and 0 of 14 for Van Zandt County. Two Austin payment units are held, and 107 other positions lack a comparable rate. Keep all four predictions and their holds in the cohort. No complete project forecast was issued at any percentile. These counts measure pre-opening price availability and do not establish project accuracy. Raw blank takes, rate receipts and verification evidence are retained locally.

## Restore recent original municipal pay positions with documented public availability

Registered on November 29, 2026 Central time, before rebuilding any unit statistics or generating forecasts for this comparison. The control is strict-first median `b1378263d2ab3fe597b8331602f6f1fb95b9b0ef` with the frozen quote table SHA-256 `b43558ce42b4725a0b70f5e6efcfc4e1f4340c3ebfc29141a04bdedd5b643320`. Test whether omissions in this table leave otherwise comparable municipal work unpriced. Use only the following planned admissions. Hold a position when the required evidence is incomplete. Do not add another source after looking at these results.

- Three independently verified, previously absent Watauga original quote grids. Water and Wastewater CIP Group 2, 25-002, opened May 21, 2025 and the detailed grid was public by June 6, 2025. Park Vista Park, PR-ParkVista-2026, opened May 13, 2026 and was public by June 2, 2026. Public Works Parking Lot Paving and Drainage, 26-003, opened October 14, 2026 and was public by November 2, 2026. The official packet page and publication identity receipt is `be56672eae03012e94631ee1342bfe02bb08903c9165800c973f0f5a89ebddc6`. Admit only independently verified physical base positions. A separate allowance, lump sum, Not Covered item, unverified payment scope or bidder cell, or engineer estimate supplies no parameter or price.
- The printed EA temporary mailbox positions omitted from the existing Frisco Lakehill 2401-049 and Overhill 2401-050 quote histories. Confirm the original bidder grids were publicly available before the Port Edwards 2405-092 opening, with independent source evidence. Before allowing a scope match to Port Edwards position 11, require official issued text to establish that all three pay items cover both supply and installation, with materially compatible paid scope. A conflicting or unresolved condition about moves, maintenance, removal or temporary versus permanent work holds the match. Record and hash the original printed text and any distinct issued technical clause used to confirm the description. Apply a verified description only to its exact original source and position. Do not infer the work required on other mailbox positions or use a target project's returned quote as an input.

For every admitted original position, check exact row identity, original quantity and payment unit, issuer publication date and each included original contractor rate against its own printed extension. Use one distinct contractor vote per original position, with the existing median policy. No estimated or worksheet rate enters the table. Verify that each addition is absent from the frozen control at its true original project and position. Do not replace, duplicate or backdate a control observation. Additions become visible strictly after the independently witnessed public date and must still fall within the two-year window by opening. Freeze code, admitted positions, exact input and ledger digests, and the price-free description witnesses before any forecasts. Exclude the 59 recurring test contracts, the separate statewide external benchmark and the four newly sealed prospective contracts, including aliases, from donor intake and parameter fitting.

Replay the earlier and later frozen development archives and the 28 original municipal development forms with both arms. Use original, equal-scope covered non-LS low-contractor totals. Report common eligible unit error, newly supported positions, fully scored original project counts and complete matched P50, P70 and P80 error. Record stand-alone accuracy for newly complete projects separately. Confirm the frozen comparison on the same 59 recurring projects without selecting from those results. Require more complete project coverage, no deterioration in common unit-rate error, and adequate evidence of at least 70% P70 and 80% P80 not-under with no worse matched total error or conditional overshoot for adoption. The prospective release gate still applies.

Final intake was sealed before issuing either replay. Candidate code `cdc09ad`; 79 positions were admitted: 54 from Watauga 25-002, seven from Park Vista Park and 18 from Watauga 26-003. The three original bid grids supplied 111 positions. Sixteen printed lump sums, 12 positions with an unconfirmed original contractor rate or extension and four positions without an adequately classified construction scope stayed out. The Frisco comparison was withheld: the original Port Edwards contract calls for staged mailbox service, and the two earlier scopes could not establish equivalent service per pay unit. The Frisco scope hold SHA-256 is `aaf238d7a22ba75a14eef8ae109107b0a56dcf16bb67ab027aa77db9919f916b`.

The frozen augmented quote table SHA-256 is `3f54db26497365a1d062308f7ecd643b1fcd28d3230f48296b28688562e06cfc`. The source ledger SHA-256 is `c5a3f62d4c856ebd7d0e48194d3954c18a43679db1152c5caef321dea43e7012`. The intake seal SHA-256 is `2c91fe1b352c9ab90144c0b771880d5deed79726de37991c027cb4f94463d39a`. The original geometry and outcome rosters remain unchanged. The comparison driver SHA-256 is `048cae4e1ec62c4664accf636d3cf8313bb01da3e3914f0f88bf891196466ec1`.

## Prospective Waco New Road Bridge Rehabilitation control

Registered November 29, 2026 Central time before forecasting this separately issued City of Waco contract, RFB 2026-060. The [state solicitation notice](https://www.txsmartbuy.gov/esbd/RFB2026-060) publishes the city bid package and Addendum 1. Both covers show submission December 17, 2026 at 2:00 p.m. Central and public opening at 2:01 p.m. Addendum 1 changes evaluation, award and contract provisions. The designated city portal does not currently permit anonymous access, so identify this edition by the published package and addendum hashes. Published blank bid package SHA-256 `dcbf1e482122d7712037c8e3f398004b68b21079480dce18b449a53748ed2791`; Addendum 1 SHA-256 `d727306f08793ee4fa625a867bd05462995aa1301a93bdf3dbf45db091bb9531`; source inventory SHA-256 `9759beb46d9bff124ad6a36c7d4a29ca2e8b731c3513817d4aaf7758773084fe`.

Preserve the 109 printed bid positions on pages 15 through 19, including five lump sums. The form has separate quantities and blank price cells for 25 and 25*, and one total. Keep the two original positions distinct and verify both against the eventual returned grid before scoring. The price-free takeoff SHA-256 is `942ba96414d24a5e830ae063d6cb7278056046c68f77f9f8bd396562f6e865ac`. Issue the same strict-first control with the same frozen quote table and apply the same exclusion, cutoff, original-scope, and adoption rules as the preceding prospective municipal registration. Keep this contract out of donor admission and parameter fitting. Preserve this edition independently of RFB 2026-072, which is a separate Waco solicitation.

The control forecast was sealed at `2026-11-29T06:31:09.256228Z`, before the published submission deadline. Registration commit `0fd4a9c96c68a7fd35bf47a465aeab247c519ff1`; enrollment SHA-256 `bd43b74443604aac8f98237e4ed94550619be8c7cca5c4fe40cfc97b8eaa9a4c`; normalized requests SHA-256 `38338cacdd9f879264dec10c299c9d59708c0637f9e1b2daa33b08fa20b7813d`; forecasts SHA-256 `ffcb69d11c6cccebb4d9b3b1f9234db6428ce597a33977decc57ed3841d38657`; seal SHA-256 `eb8dd9ce481951a4b02144d9da67c48ac1d83379d536e360f6bbaefc7176d4f7`. Five lump sums were excluded. Of the other 104 positions, 38 had a P50 rate and 37 had P70 and P80 rates. Sixty-six lacked a comparable rate and one other lacked upper-percentile evidence. No complete subtotal was issued and no original returned quotes were observed.
