# Maintainer guide

For whoever maintains this project. `AGENTS.md` holds the standing rules and the commands. This guide says what is and is not in this repository, how to check a setup, which checks wait for new lettings, what is known to be weak, how the product must behave, what to do after a data rebuild and how project accuracy is scored. `docs/METHOD.md` describes how a price is computed and how accuracy is measured; `docs/DATA.md` describes where the data comes from.

## 1. The product and the estimator

- **Product.** A web app that helps an estimator build an OPCC for Texas public works: it reads a takeoff, shows the earlier public bids behind every line, estimates P50 (the expected low bid), P70 (the recommended OPCC) and P80 (a not-under OPCC), and exports an OPCC as Excel and PDF. The estimator stays in charge: the model's number is one input among the references.
- **Public site.** https://129-146-109-44.sslip.io, in public mode (nothing stored, no AI reading).
- **Model work runs on the owner's request only** (`AGENTS.md`, rule 8). A pricing change is judged by the adoption rule (`docs/METHOD.md`, sections 2.14 and 4.8): P50, P70 and P80 on the total of the eligible lines first, unit prices too.
- **Production estimator.** `src/estimate_low_bid.py`, with the parser at version `.34b`:
  - line pricing from layered reference tables, with the same item first (`CLOSE_FIRST`), city history first on city lines (`MUNI_CELLS`), a closely similar item before the family cells (`FALLBACK_CLOSE`), a thin city price blended with the usual one (`BLEND_THIN`), size match on city lines (`SIZE_MATCH`), the semantic same-item tier (`SEMANTIC_SAME`), the size fallback (F1) and the removal identity (F2);
  - the comparables blend (V2), T1 on TxDOT (C4 + D1), the coverage scope (specialty items "not covered"), the bidder-count clamp and the abandonment identity;
  - every fitted coefficient read from the eligible lines (`ELIGIBLE_FITS`, `SCOPE_UNIT_LINES`), amounts the user enters added at face value (`FACE_VALUE_FIXED`), and tier factors on city schedules (`TIER_FACTORS`); `calibrate_forward(write=True)` writes `competition_discount_eligible.csv`, `index_eligible.csv` and `estimator_tier_factors.csv`;
  - no lump-sum line priced by the model (`LS_USER_PRICED`), and no typical-line amount for a line without a price of its own (`TYPICAL_LINE_FILL` off);
  - forward calibration with the adaptive guard (aim 0.16, cap 0.20) and narrow carry.

  The further pricing rules are listed in `README.md` ("Accuracy by market"); switches and presets: `docs/METHOD.md`, section 2.12.
- **P70** divides P50 by the 30th percentile of the market's centred forward estimate-to-actual ratios (for cities, from the last two years of lettings). It is not an interpolation between P50 and P80 (`docs/METHOD.md`, section 1.4).
- **Accuracy.** `README.md` holds the figures, by market and by item type. The page shows `MARKET_ACCURACY` and `UNDER_CURVE` from `ui/engine_production.py`.
- **The goal.** P80 below the actual low bid on at most 20% of lettings, and within that the smallest overshoot (13% is the aspiration; engineers reach about 25% at the same not-under rate; the estimator about 34% for cities, `README.md`). The city gap is almost all in estimating the bidders' typical price per job, not in the step from the median bid to the low bid.

## 2. The first hour

```bash
git clone https://github.com/grintCactus/texas-public-works-opcc-estimator.git
cd texas-public-works-opcc-estimator
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
sh deploy/tools/install_hooks.sh
.venv/bin/python deploy/tools/fetch_bundle.py
.venv/bin/python deploy/tools/fetch_model.py
.venv/bin/python ui/run.py --test
.venv/bin/python ui/run.py --no-browser      # then open http://127.0.0.1:8017/
```

### Known-answer check

The fixture `ui/fixtures/takeoff_public_creek_bank.csv` is one public letting as bid (a city creek-bank stabilization, 43 lines, bid 2025-03-10, 5 bidders). Its own bids are in the price history, so this checks the wiring, not the accuracy.

```bash
.venv/bin/python ui/integration_check.py ui/fixtures/takeoff_public_creek_bank.csv \
    --market municipal --bidders 5 --bid-date 2025-03-10
```

With the data bundle pinned in `deploy/bundle.lock.json`, the app and the estimator's own entry point both give (the bid date is in the past, so the fixture is priced as of that day, from earlier bids only):

| | Value |
|---|---|
| P50 (expected low bid) | $681,349.42 |
| P70 | $760,845.61 |
| P80 | $886,564.21 |

and the check ends with `IDENTICAL`. Different numbers mean a different bundle or changed pricing code: find out which before going on. `deploy/tools/live_check.py` checks the same three figures on the public site (`deploy/README.md`, "After a deploy").

## 3. What is in this repository, and what is not

**In the repository**

- All pipeline code that runs on public data: harvesting, auditing, OCR, the parser, the panel and reference tables, the index, the discount, the estimator, the evaluation harness and the leak guards (`src/`).
- The web app and its tests (`ui/`).
- The deploy package files, server setup and tools (`deploy/`). `deploy/calibration/` holds a three-row P70 calibration that `fetch_bundle.py` installs only on the base `estimator_calibration.csv` whose SHA-256 it is bound to (`deploy/tools/public_p70.py`).
- The file list of the locked public test set and the rules for using it (`data/test_holdout/`).
- These documents.

**Published elsewhere**

- **The public data bundle**: the built tables the app reads, public lettings only (414 MB unpacked, 71 MB to download). A release asset of this repository; `deploy/bundle.lock.json` pins it and `deploy/tools/fetch_bundle.py` gets it. It includes the semantic tier's description index (`semantic_desc_index.json` and `semantic_desc_vectors.npy`), which `build_bundle.py` writes from the bundle's own public descriptions.
- **The original public documents**: https://github.com/grintCactus/texas-public-works-bid-tabs (bid tabulations and award documents, with each file's source page).
- **The semantic tier's text model**: BAAI/bge-small-en-v1.5 (MIT licence) on the Hugging Face hub, at the revision pinned in `deploy/tools/fetch_model.py`, which fetches `model.onnx` and `tokenizer.json` into `models/bge-small-en-v1.5/` and checks their SHA-256. The server image installs `onnxruntime`. Without the model, the tier prices only descriptions already in the index.

**Only on the owner's machine** (never in a repository)

| What | Why it stays local |
|---|---|
| A private test set: bid files a company supplied, their rows in the full tables (`source_set == "internal"`), and the reports and scripts that score them | Confidential. They never train or fit anything; they exist to test the public model. |
| `data/local_config.json`, `.git/company_patterns.txt`, `.git/scan_private.json` | The private configuration and the patterns the guards scan for. |
| Four company-only scripts that `rebuild_all.sh` skips when absent: `company_twin_scan.py`, `qc_report.py`, `estimate_accuracy_benchmark.py`, `opcc_analysis.py`; and research scripts that some code comments name (`price_model_v2.py`, `provenance.py`, `parse_dol_wages.py`) | They read or name the private test set, or are superseded research. |
| The full built tables (`data/clean`, with test rows), the working corpus (`data/external`, `data/txdot`: about 2,170 public files in 83 owner folders, plus raw downloads) | Size, and the test rows. The public part is the bundle and the documents repository. |
| The locked public test set's rows (`source_set == "public_test"`) | They are public documents, but the bundle leaves them out so that nothing can be tuned on them. |
| Experiment reports, the registry of decisions written down before scoring, and the working files of each experiment (scripts, data snapshots, scoring scripts) | Not reviewed for publication. |
| The SSH key of the server and the cloud account | Credentials. |

**What this means in practice**

- Running the app, changing the page, the exports, the readers and the server, testing and redeploying: all possible from a fresh checkout.
- Rebuilding the tables from documents (`src/rebuild_all.sh`) needs a corpus under `data/external/` and `data/txdot/`. The documents repository holds 2,150 files; about 65 public tabs of the working corpus are only on the owner's machine. A rebuild from the mirror alone therefore gives slightly different tables from production. The bundle is the production data.
- The private configuration also carries extra labels that mark an engineer's-estimate column in a few public tabs. A rebuild without it reads that column as a bidder in three public lettings. Ask the owner before relying on a rebuild made without it.
- Confirmations on the private test set can only be run on the owner's machine.

## 4. Open checks on new lettings

Each check waits for new lettings, bid after the change it tests was registered. They are harvested, parsed and scored forward, paired, with the code and data of that time. The exact triggers are in the registry, which is kept outside the public repository.

| What | Trigger | Rule |
|---|---|---|
| T1 on TxDOT (on) | 100 new DFW TxDOT lettings, or a fixed cut-off date, whichever comes first | Score T1 on and off, forward, on the same new lettings. Keep T1 only if its P80 under rate is at most 20% and its median overshoot is below T1-off. Switch: `pricing_rule(txdot_c4d1=False)`. |
| Municipal price cells plus three line fixes (`round11_core_not2`, off) | 40 new scorable DFW municipal lettings | Switch on only if P80 under rate at most 20% and median overshoot strictly below production's on the same lettings. |
| Municipal lines at the municipal price level (`round13_l`, off) | the same 40 lettings | Same rule. Report jobs of $2M and more separately. |
| The bidder-count clamp and the abandonment identity (on) | the same 40 lettings | Switch off if its P80 under rate is above 20%, or its median overshoot is more than 1.0 point above production with those switches off. |
| Parser `.34b` (on) | the same 40 lettings | Revert to parser `.33` and rebuild if the P80 under rate is above 20%, or the median overshoot is more than 1.0 point above the `.33` run's. |
| The same-item rules (`CLOSE_FIRST`, `FALLBACK_CLOSE`, `MUNI_CELLS`, `BLEND_THIN`; on) | the same 40 lettings, and 100 new TxDOT lettings for the TxDOT side | Score production and production with these switches off, on the unit-line scope. Switch them off if the P80 under rate is above 20%, or the mean capped line error is not below the switches-off run's. Switch: `pricing_rule(close_first=False, fallback_close=False, muni_cells=False, blend_thin=False)`. |
| The recent-bid blend for city lines (a candidate, off) | the first 40 independently verified, scorable new DFW municipal lettings | Seal both predictions before each letting is scored. Adopt it only if it passes track U of the adoption rule on that cohort; otherwise production stays. |
| The guard's aim at 16% (`GUARD_TARGET`, on) | 30 scorable municipal lettings of the first calendar year after the lettings the aim was chosen on | Under rate above 20%: lower the aim by 2 points. Under rate at most 18%, with an in-band share more than 3 points below that of the guard aimed at 20%: consider an aim of 18%, as a new change written down before it is scored. |
| The narrow year carry (on) | lettings of that same year: 30 municipal, 100 TxDOT | Keep it if the municipal under rate is at most 20% and the in-band share is not more than 2 points below the full carry's; otherwise switch to the full carry. |

**Sealed forecasts waiting for bids.** Three public contracts have forecasts sealed before their bid openings. Each is scored once its actual bids are public.

- **Rockwall County Cedar Creek Dam No. 9** (original form). Twenty-one of its 22 base items are priced, including all 11 LS rows. Irrigation water has no matching rate. The two topsoil rows show a worksheet limitation: the same three much smaller projects supplied both prices until the original thickness and work scope were entered. The county's two printed topsoil depths have no direct historical match after searching across item types and screening the quantity: all recent candidate descriptions within the quantity range specify 4 inches, against 6 or 12 inches on the contract. It waits for its final addenda and actual bids.
- **Van Zandt County Dam No. 103** (original form, a supplemental statewide case). Its 25-item base has 11 LS rows, 13 priced physical rows and one unpriced irrigation-water item. County award ranking can include duration. It stays outside the DFW prospective cohort.
- **Austin contract CLMC1159**: seven unit-price forecasts sealed before its scheduled opening.

After any data rebuild: the leak guards must pass, the README's figures and item tables are regenerated, the bundle is rebuilt and released, and the site is redeployed (section 8; `deploy/README.md`, section B).

## 5. Known issues and ideas, by area

**Model (on the owner's request only; listed so they are not rediscovered)**

- The newest same-item price first helps TxDOT (P50 error −0.9 to −1.5 points) but not cities: city history is too thin (45% of city lines have a close match within 12 months). A TxDOT-only version would need its own pass or fail rule, written down before scoring, and a guard for the open top quantity band (25,000 units and more).
- Recent municipal medians as the market price of city lines (the worksheet's three-project rule; `docs/METHOD.md`, section 1.6) fail all three adoption tracks. On 235 matched municipal lettings in 2024–2026, P80 falls below the low bid on 30 lettings (12.77%) instead of 32 (13.62%), but the median overshoot rises from 44.80% to 46.54%, and the absolute amount error of 9,598 matched unit-price lines rises 3.23%, from $307.81M to $317.75M. The median P50 error moves from 19.52% to 19.43%. TxDOT is identical on all 807 lettings.
- On the unit-line measure, the candidate `round11_core_not2` (off) passes the unit-price track (line error −4.2%, under count 31 → 30). It waits for its check on new lettings (section 4).
- City lump sums (mobilization, traffic control, site preparation, SWPPP) are priced at about the same dollar amount on every job; bidders price them as a share of the job. Share pricing fixes the lines but not job totals: on small jobs it exposes unit-priced lines that run low. The two must be fixed together.
- The largest city misses come from weakly matched main items on large jobs, and from specialty items (marked "not covered").
- City water pipe, asphalt and unclassified lines carry the most dollars still to gain (`README.md`, item tables).
- Recent years run higher than history: in 2026 the P80 under rate was 17% (municipal) and 23% (TxDOT).
- **P70's 70% is a calibration target, not a demonstrated coverage.** With P70 fitted forward on all earlier lettings of each market (at least 40), on the covered scope:
  - Municipal, 2024–2026, 235 lettings: P70 is under the actual low bid on 49 (20.851064%), median overshoot 32.911168%; the 30% under-rate threshold set in advance passes. P80 on the same lettings: 32 under (13.617021%), median overshoot 44.796202%.
  - TxDOT, 2023–2026, 807 lettings: P70 is under on 255 (31.598513%), median overshoot 25.641039%; the threshold fails. P80: 125 under (15.489467%), median overshoot 31.461125%. In 2026, P70 is under on 82 of 207 TxDOT lettings (39.613527%).

  The median overshoot is taken among estimates at or above the actual. These are forward diagnostics on the public development lettings, not an independent held-out test. The TxDOT failure stands as measured: no other percentile or guard was chosen after scoring. Never relabel P80 accuracy figures as P70 or claim a demonstrated 70% future coverage.
- Do not spend experiments on centring windows, recency weights or segment levels: a level shared by all jobs cancels out of P80 (`docs/METHOD.md`).

**Parser and data**

- 263 parsed rows from three PDFs carry unmapped ligatures printed as `(cid:NNN)` (for example "ti", "tt", "ft" in one font). The text reads wrong in references and weakens matching for those rows.
- City data is thin for many item types; some cities publish bid tabs only behind vendor portals, which are not collected (registering as a vendor is the owner's decision).
- The documents repository lacks about 65 public tabs of the working corpus (section 3).
- Statewide city and county documents that are still in source review stay out of training and the bundle until their source checks pass. Scored as unseen documents with strictly earlier public data, nine of the ten base schedules that passed source review are scorable: P80 falls short once, with a 60.90% median overshoot and a 38.12% median P50 error. Four have printed engineer estimates: enough to compare raw median errors, too few for a matched not-under comparison. The replay uses public bids only and leaves the locked test set sealed.

**Web app**

- "Check: weak match" lines list "Did you mean" suggestions whose first entry can be the line's own text when the same letting is in the history. Cosmetic.
- Long "Did you mean" lists could be collapsed; not decided.
- **AI mode is a placeholder.** The upload step shows "AI mode — coming later" with a disabled "Read by AI" button. The intent: upload a job's engineering drawings and documents through the same drop area, and have an AI list the work items and quantities as a takeoff for the estimator to check. Nothing is built. The "read a PDF with an AI model" code (`ui/ingest/claude_reader.py`) is off in public mode and folded into this placeholder.
- Project and phase history (keeping each design phase's OPCC and comparing phases) is not built.

## 6. How the product behaves

These are requirements, not suggestions.

- **Plain words.** No jargon, codes, abbreviations a contractor would not use, or text cut with "…". "Item type", not "family". Explanations are visible without hovering. Warnings are one sentence with what to do, and can be ticked off.
- **A fixed layout.** Rows and columns do not jump when a number changes. Long descriptions wrap; nothing is truncated.
- **The OPCC as estimators print it.** Title, project block (name, date, prepared by, project no.), then item no., description, units, quantity, unit cost, total cost; Sub-Total, Construction Contingency, Project Total; an interim-review box at the bottom right from Units to Total Cost, compact and left-aligned (the seal goes there on submission). US Letter, portrait, one page wide, a bold serif for headings, no inner grid lines in print. No company name anywhere: the blanks say "Company" and "TBPE Firm Registration No.".
- **Conventions.** Mobilization about 5% of the other items (an automatic price like the others, kept to one decimal); a construction contingency is always present, 10% by default; picked prices keep one decimal, with no rounding up (typed prices are never rounded); temporary erosion control and mobilization are the engineer's input, with the model's price offered as a quick pick.
- **One export.** Excel workbook and the same OPCC as PDF. Formulas also carry their values so previews that do not calculate show the right totals. The sheet must read well in any viewer: check a rendered image, not only the file.
- **P50 | P70 switch,** P70 by default (P50 where P70 is not available); P80 stays in the API and the workbook, and a saved worksheet keeps the meaning of the basis it was saved with. A not-covered line has exactly one number wherever it is typed.
- **Lump sums and lines without a price are the user's.** The model prices no lump-sum line, and a removal-only line with no price of its own stays blank. Every line the model does not price needs the user's line total before Estimate; the totals shown put the user's prices first.
- **The worksheet's Recent bid median** takes three distinct matching public projects in the same market, dated strictly before the bid date and within two calendar years of it (those within one year first), moves each project's bidder-median unit price to the bid year with the same market's matched-item index from earlier bids only, and takes the median of the three. With fewer than three it stays blank. It never borrows another market or invents an inflation rate. It is a starting price for the worksheet, not a model price and not an accuracy claim; typed prices, manual selections, quotes and fixed allowances stay as they are (`ui/history_prices.py`, `ui/history_inflation.py`; `docs/METHOD.md`, section 1.5).
- **Dates are the user's own day** (the page sends its local date; the server runs on UTC).
- **Uploads go in through one drop area.** No extra buttons or filters.
- **The user's prices are output only** and never feed any table.

## 7. Working rules learned the hard way

- **Judge the floor forward in time.** Leave-one-out hid a downward drift; constants that looked clean gave 24% under on recent lettings.
- **An adaptive rule aimed at the floor sits on it** and breaches about half the time: the guard aims at 16% with a 20% cap.
- **A parser change that corrects ground truth** (a low bid, a date, a label) is judged on the lettings whose truth did not change.
- **A symptom count is not a defect count.** Split misses by cause before fixing: data error, real underestimate, specialty item.
- **A minority unit can mark a different product** (seeding by the acre vs sod by the square yard). Do not pool units blindly; conversion is shown as a hint only.
- **Abandon is not remove, and neither is new work.** Pipe abandonment (plug, grout in place) has its own history.
- **Fixing one biased line class can expose another.** Check job totals, not only the lines.
- **Never over-sample the scarce, important work type into a holdout.** It takes most of that work type out of training.
- **A public harvest can bring in a copy of a private test file.** On the owner's machine the twin scan runs before every rebuild. A harvest made elsewhere must be checked there before its tables are used for a test on the private set.
- **For pavement, check the priced work as well as the unit** (an example is in section 10).
- **Python on macOS from python.org ships no CA bundle:** use `SSL_CERT_FILE=/etc/ssl/cert.pem`, or `curl`, before deciding a site blocks you.
- **pdftotext must be on PATH** for the pipeline; without it several steps fall back silently and classifications drift (`rebuild_all.sh` stops instead).
- **Chinese program keys** in four files (bootstrap group names, access-log actions) are data: do not translate them.

## 8. After a data rebuild

1. `bash src/rebuild_all.sh` ends with `DONE`, and `provenance_check.py` and `train_test_guard.py` passed inside it.
2. Rebuild the semantic tier's description index: `python -B src/semantic_embed.py build`. `build_bundle.py` stops on an index older than `master_panel.csv`.
3. Freeze complete forward forecasts and score the covered, non-LS project amounts with `src/opcc_accuracy.py` (section 10). Publish the eligible and held project counts and the basis of the actual amounts. Regenerate the page's figures, `MARKET_ACCURACY` and `UNDER_CURVE` in `ui/engine_production.py`, from the forward run.
4. `ui/build_item_accuracy.py` rebuilds `ui/item_accuracy.json`; regenerate the README's item tables from it.
5. `deploy/README.md`, section B: bundle, package, identity check, release, deploy.
6. If a registered change was installed, record the build in the registry.

The scripts for step 3 and for the README tables (forward scoreboard, matched not-under overshoot, under curve, table generator) are small and kept in the owner's working area, outside this repository. Bring them in, cleaned, when data work resumes.

## 9. The private configuration

Company-specific content is kept out of the code; keeping it out changes no number:

- `src/local_config.py` reads an optional private file. It supplies three things: the names of files with a site-level layout (`parse_bidtabs.SITE_LEVEL_FILES`), the name of a researched-dates table (`build_master._apply_local_date_overrides`), and extra engineer's-estimate labels (`parse_bidtabs.ENGINEER_RE`). With the private file present, the compiled patterns and sets are the same as with that content written into the code. Without it, every value is empty.
- Comments and self-test strings name no private file. Report text written by `build_master.py`, `index_by_market.py`, `load_erosion_statewide.py` and `build_project_metadata.py` is English (`award_reconciliation.csv` uses the value "DIFF"; nothing reads it back).
- `rebuild_all.sh` skips the four company-only steps where their scripts are absent.
- A full rebuild with an empty parse cache (all 1,686 files parsed again, 0 cache hits) gives 80 of the 81 CSV tables in `data/clean` byte-identical to those built with the content in the code; the 81st, `award_reconciliation.csv`, is identical once that one word is mapped. Both leak guards pass. The parser's self-tests pass with and without the private file. The UI suite passes on a full working copy and on a fresh checkout with the public bundle.

## 10. Scoring project accuracy

Lump-sum pay items are left out of unit-price comparisons. A lump sum covers the scope of a particular project, so two prices for one LS may buy different work. Apply the exclusion to both the baseline and each candidate before calculating line errors, ranking error causes, resampling, or judging an improvement. Use the pay item's unit, including source spellings such as `L.S.` and `Lump Sum`. A quantity of one by itself does not identify a lump sum.

For **project OPCC accuracy**, issue each full-schedule forecast first. Score
covered, non-LS base rows. Determine the low bidder from the complete original
base bid, then use that bidder's extensions on the retained rows. A printed zero is
a price. A missing winning amount, missing eligible model price, or empty or
nonpositive comparison subtotal makes the job unscorable. Keep single EA rows
and covered low-confidence prices. Count the union of LS and Not Covered once.
Use the same row IDs for the incumbent, candidate and any engineer benchmark.

Run `.venv/bin/python src/opcc_accuracy.py receipts.jsonl` for a project
summary. Provide one public project per line with a unique `project_key`,
`headline` (P50/P70/P80 dollars keyed by lowercase name) and `lines`. Each line
has a stable `row_id`, original and normalized units (`unit_raw`, `unit`),
its estimator `status`, and `winner_amount` in dollars from the original low
bidder. Supply `market_amount` on priced rows and `fixed_amount` on owner-set
rows. Optional `engineer_amount` must cover the same retained lines. For each
percentile, hold specified amounts at face value and distribute the balance
among all priced lines proportional to their market amounts before excluding
LS and alternatives. This preserves the forecast made with the original project size and mix.
The error is (retained estimate / retained low-bid amount) minus one. Each
scored letting contributes one observation. Report held jobs and the counts
behind the P80 floor. Historical forecasts without P70 still count for each
available percentile. For model comparisons pass `--compare candidate.jsonl`;
the report identifies unequal project scopes and uses a common denominator for
each percentile. Historical whole-bid figures retain their original
definitions and must be replayed before comparison with these results.

For new original-tab audits, mark each issued position with `bid_scope` set
to `base` or `alternate` and pass `--verify-base-bid` to the scoring command.
Include all originally issued rows and their model allocations, even if an
alternate was eventually awarded. The report distinguishes complete base-only
issues from base amounts allocated out of a mixed issue. Unlabelled
receipts appear under `unspecified`. A partly labelled or unknown section
holds the job. The strict check requires the frozen `quantity` and the
printed `winner_quantity` and `winner_unit_price` on every retained row,
as well as the issued `model_unit_price` on priced rows. Record `unit`
and `winner_unit` in the same canonical payment units, preserving scale.
Both extensions must reconcile within half a cent. Differences in quantity,
payment unit or extended dollars hold the project and identify the row.
Record the original payment unit on excluded rows too. A printed LS keeps
the line out of both subtotals even if the model read a parenthetical CY or
SF quantity as its payment basis. The issued price still participates in
the original whole-schedule allocation.
An explicitly reported common-row sensitivity can accompany this hold.
Reissuing a base-only schedule requires running the estimator again.

**The municipal development replay** scores 174 of 235 schedules, with the
original low bidder's panel quantities and unit prices. Of 7,526 positions on
scored jobs, 889 are LS, 12 are Not Covered, and five meet both conditions. The
other 6,630 positions enter both sides. Two jobs with verified zero-quantity
positions have zero extensions on both sides; an unknown quantity has no such
interpretation. The production estimator meets or exceeds actual on 81/174 at
P50, 112/174 at P70 and 134/174 at P80. Median absolute errors are 21.0%, 25.9%
and 38.8%. On these same jobs, scoring all covered lines (lump sums included)
gives P80 coverage of 151/174. These counts rest on the panel, without the
original-document base-scope audit, so they cannot establish base-only coverage.
The original Watauga parking lot, Watauga Park Vista and Aubrey Phase 2A W5
tabulations identify priced alternates in the historical comparison. Watauga's
Water/Wastewater CIP Group 2 also contains two fractional VLF quantities that
were rounded in the archive. The low bidder can be correctly identified while
the rows on both sides still differ from the original base. The historical
score falls below the 80% floor. Historical bidder counts and uncertain source
availability limit the interpretation. Among 12 scored projects with items
directly affected by using three recent references in place of one, that
choice reduces the sum of absolute P70 errors by $6,331.51. P80 meets or
exceeds the comparable bid subtotal on 134 of 174 for both policies.

**The recent-bid blend** (section 4) passes the development unit-price gate and
waits for independent confirmation. Three agreeing recent projects reduce
developmental unit error on 21 positions, but the 90% interval includes an
increase. With forward calibration, the blend's P80 count rises from 134 to 135
of 174. None of the 358 independently reviewed physical items on
five external contracts has three qualified references within two years.

**Pavement example.** Check the priced work as well as the unit. Two friction
treatments and a reinforcing grid reproduced a $1.69/SY estimate for a 2-inch
asphalt surface whose original low bidder priced it at $14.90/SY. The preceding
city contract supported a $17.00/SY forecast on that item alone. The opened
target's three-bid median was $18.13/SY. The native replay brought that
project's P50 to within 0.84% of the actual low bid.

Five separate public city and county bid tabs also have independently
reconciled winning extensions and dated archived forecasts. All five estimates
exceed the retained actual at each percentile. Only one has engineer
extensions on the same lines. Keep this small retrospective sample separate
from the development replay.

`ui/build_item_accuracy.py` reproduces the README and UI item tables under
their own scoring definition, which includes lump sums. For a new experiment,
use the physical-unit eligibility check before computing either side's line
metrics.

The historical evaluation engine reads a full-period quantity-band multiplier
table (documented in `src/holdout_eval.py`). Some reconstructed unit rates and
project totals, including development calibrations, can therefore use
information from after the letting. Label these historical comparisons
accordingly. A strict as-of-opening comparison also needs date-correct
multiplier and calibration inputs.

Keep source collection, independent evaluation and production adoption separate.
