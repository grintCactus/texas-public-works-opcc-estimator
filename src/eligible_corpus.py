"""Build contractor baskets from comparable physical base rows, before using prices.

The public archive normally supplies normalized units and no section locator.
Such records are archive-derived. The resulting scoped winner is not an award.
"""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from itertools import groupby
import json
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import bidder_identity, coverage, opcc_accuracy, rate_kind
    from .verified_base_position import verifies_base_name
else:
    import bidder_identity, coverage, opcc_accuracy, rate_kind
    from verified_base_position import verifies_base_name

MARKETS = {"city_bidtab": "municipal", "txdot": "txdot", "txdot_archive": "txdot"}
FALSE = {"false", "no", "n", "0"}
TRUE = {"true", "yes", "y", "1"}
ALT = re.compile(r"^(?:(?:bid|additive|deductive|add|deduct)\s+)?(?:alternate|alternative|alt\.?\s*[-#]?\s*\d)(?:\b|\s)", re.I)
SCOPE_FIELDS = ("bid_scope", "section_role", "scope")
# These are section labels, not words to search for inside a pay-item description.
NONBASE_SECTION = re.compile(
    r"(?:(?:(?:bid|additive|deductive|add|deduct) )?(?:alt|alternate|alternative)s?"
    r"|(?:additive|deductive|optional|option)s?|non ?base)"
    r"(?: (?:bid|item|section|schedule|option)s?)*(?: (?:no |number )?(?:[a-z]|[ivx]{2,5}|[0-9]+[a-z]?))?"
)
MONEY_LINE = re.compile(r"^\s*(?:(?:owner[- ](?:set|specified)|cash|bid)\s+)?(?:allowances?|contingenc\w*|force\s*accounts?)\b", re.I)
# The original-document review in municipal_corrected_base_scope showed that
# these public files carried priced optional sections or rounded quantities.
# Withhold each file until its physical base schedule is explicitly certified.
KNOWN_FILE_HOLDS = (
    "_www-cip-group-2_", "_pr-parkvista-2026_", "_26-003_public_works_parking_lot_",
    "_bhc-2021147_phase_2a_w5_", "/wu_2022_water_sanitary_sewer_improvements.pdf",
    "_tnp-man23368_49th_year_cdbg_", "_bid_01-26_renner_road_at_wyndham_",
    "_complete_streets_downtown_phase_2a_",
)
# Original public PDF, SHA-256 and printed page / item. The two unit columns
# differ when a plan quantity was used to convert a printed lump sum.
PAYMENT_UNIT_REVIEWS = {
    "2023-06-02_23-6622_Bid_Tabulation.pdf": {
        "sha256": "99417b9637ae45f73a7ff71ecbbdda4d87631268c35726be599a0dd620cbca83",
        "page_items": {"1": ["20", "21"]}, "printed_unit": "LS",
    },
    "2025-11-14_25-8014_Bid_Tabulation.pdf": {
        "sha256": "d1ae8bbd03eb555846756490732ac6f24e3b7f57947b815dde56586ad9580856",
        "page_items": {"1": ["24", "25"], "4": ["L.7"]}, "printed_unit": "LS",
    },
    "2026-04-16_26-4556_Bid_Tabulation_-_Lake_Avalon_Boardwalk_a.pdf": {
        "sha256": "8c35c9b8ef66d21367d10102306802a5a05f5e685902fd35aab2f688ac591d35",
        "page_items": {"1": ["#1-1", "#1-2", "#1-4", "#1-5"]}, "printed_unit": "LUMP SUM",
        "archive_items": ["Boardwalk Removal (1888 SF)", "Concrete Pads on Island Removal (336 SF)",
                          "Bridge Removal (413 SF)", "Sidewalk Abutment at Bridge Removal (129 SF)"],
    },
    "2022-04-21_Bid_2202-031_Shaddock_Creek_Lane_Mini_Roundabouts_Bid_Tabulation.pdf": {
        "sha256": "90e0957428a9ed5b0263716c4948c69657aa3352bd5fd8e77c4f09f783bd719c",
        "page_items": {"1": ["L4"]}, "printed_unit": "EA",
        "note": "Seven plants, paid each; 7 GALLON describes the container size.",
    },
}
LUMP_SUM_PROVENANCE = {"ls_quantity_in_description", "lump_sum_with_quantity", "ls_description"}
CASH_UNITS = {"FEE", "FEES", "USD", "$", "DOL", "DOLLAR", "DOLLARS"}
ADMIN_FEE = re.compile(r"^\s*(?:(?:minimum|permit|administrative|application|inspection)\s+)?"
                      r"fees?(?:\s+(?:per|for)\s+work\s+order)?\s*$", re.I)

BID_FIELDS = ("project_key", "market", "bid_date", "bidder", "subtotal",
              "is_scoped_low", "n_bidders", "date_precision")
# Do not propagate an old amount, margin, rank, bidder count or bid-derived
# feature, even when a caller supplies an extended panel schema.
OBSERVED = set(("source source_set owner project_key bid_date date_precision item_no "
                "description desc_norm item_family size_in material work_type unit quantity bidder "
                "unit_price text_source ocr_check size_bucket item_key unit_raw bid_scope "
                "section_role scope row_id printed_item").split())
UNKNOWN = {"", "?", "-", "N/A", "NA", "UNKNOWN", "TBD", "UNSPECIFIED"}
NONPHYSICAL = {"LS", "ALLOW", "ALW", "ALLOWANCE", "BA", "DOL", "DOLLAR", "DOLLARS",
               "JOB", "LOT", "PCT", "PERCENT", "%", "SUM", "ALL", "DOLL", "DL"}
EXCLUDED_STATUS = {"not_covered", "not_covered_whole", "uncovered", "no_coverage", "no_cover",
                   "new_item", "new_item_other", "owner_set"}
UNRESOLVED_SCOPE = {"unknown_bid_scope", "unknown_payment_unit", "unit_conflict",
                    "ambiguous_original_payment_unit", "missing_or_invalid_quantity"}
UNCOVERED_CLASSES = {name for name, _ in coverage._CLASSES}


def _normalized_text(value):
    return " ".join(str("" if value is None else value).strip().lower().split())


def printed_unit_label(value):
    """Remove a terminal period only from a recognized physical payment symbol."""
    unit = str(value or "").strip().upper()
    if unit.endswith(".") and unit[:-1] in PHYSICAL_ABBREVIATIONS:
        return unit[:-1]
    return unit


def _canonical_unit(v):
    # Keep measurement scale: MG and GAL, SF and SY, etc. never collapse.
    unit = printed_unit_label(v)
    if unit in UNKNOWN:
        return ""
    if re.fullmatch(r"[A-Z][A-Z0-9]{0,7}", unit) and unit in STANDARD_UNITS:
        return unit
    alias = UNIT_ALIASES.get(unit)
    if alias:
        return alias
    return ""


STANDARD_UNITS = set("EA LF VF SF SY CF CY TON LB GAL MG AC STA MO DAY HR WK MI HD "
                     "CYC PAIR DOZ SET CS ACFT ACREFT SQ IN FT2 FT3 M M2 M3 KG KL "
                     "RLM LM GM SM CM BAG BDL BOX CASE PKG BTL FTG CFH MHR MH "
                     "TRIP LOAD UNIT DOL ALLOW JOB LOT PCT".split())
PHYSICAL_ABBREVIATIONS = STANDARD_UNITS - NONPHYSICAL
UNIT_ALIASES = {
    "EACH": "EA", "VLF": "VF", "VERTICAL FOOT": "VF", "VERTICAL FEET": "VF",
    "FOOT": "LF", "FEET": "LF", "FT": "LF", "LINEAR FOOT": "LF", "LINEAR FEET": "LF",
    "L.F.": "LF", "SQUARE FOOT": "SF", "SQUARE FEET": "SF", "SQ FT": "SF",
    "SQUARE YARD": "SY", "SQUARE YARDS": "SY", "SQ YD": "SY", "S.Y.": "SY",
    "CUBIC YARD": "CY", "CUBIC YARDS": "CY", "CU YD": "CY", "C.Y.": "CY",
    "CUBIC FEET": "CF", "CUBIC FOOT": "CF", "TONS": "TON", "TN": "TON",
    "POUND": "LB", "POUNDS": "LB", "LBS": "LB", "GAL.": "GAL", "GALLONS": "GAL",
    "GALLON": "GAL", "TGL": "MG", "THOUSAND GALLONS": "MG", "1,000 GAL": "MG",
    "1000 GAL": "MG", "1000 GALLONS": "MG", "1,000 GALLONS": "MG",
    "ACRE": "AC", "ACRES": "AC", "STATION": "STA", "MONTH": "MO", "MONTHS": "MO",
    "HOUR": "HR", "HOURS": "HR", "HRS": "HR", "DAYS": "DAY", "WEEK": "WK",
    "WEEKS": "WK", "MILE": "MI", "MILES": "MI", "CYCLE": "CYC", "CYCLES": "CYC",
}


def _decimal(value):
    try:
        n = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return n if n.is_finite() else None


def bid_scope_reason(row):
    """Identify a known nonbase section or a printed but unresolved section.

    Legacy panels lack these columns altogether; the caller records the
    archive-only provenance of their base status.
    """
    labels = set()
    for field in SCOPE_FIELDS:
        if field not in row:
            continue
        label = re.sub(r"[^a-z0-9]+", " ", _normalized_text(row[field])).strip()
        if label in {"base", "base bid", "base items", "base bid items"}:
            labels.add("base")
        elif NONBASE_SECTION.fullmatch(label):
            labels.add("alternate")
        else:
            return "unknown_bid_scope"
    if len(labels) > 1:
        return "unknown_bid_scope"
    explicit_alternate = _normalized_text(row.get("is_alternate")) in TRUE
    if labels == {"base"} and explicit_alternate:
        return "unknown_bid_scope"
    if labels == {"alternate"} or explicit_alternate:
        return "alternate"
    desc = str(row.get("description") or row.get("desc_norm") or "")
    if ALT.match(str(row.get("item_no") or "")):
        return "alternate"
    if ALT.match(desc) and not verifies_base_name(row):
        return "alternate"
    return ""


@lru_cache(maxsize=2048)
def _old_plan_quantity(description):
    # The parser uses absolute imports for sibling modules when run as a script.
    src = str(Path(__file__).resolve().parent)
    if src not in sys.path:
        sys.path.insert(0, src)
    from parse_bidtabs import ls_quantity_in_description
    return ls_quantity_in_description(description)


def original_payment_reason(row, desc, unit):
    """Only a printed payment unit or a retained ETL flag proves a lump sum."""
    original = [row[k] for k in ("unit_raw", "printed_unit", "original_unit", "winner_unit")
                if row.get(k)]
    if (opcc_accuracy.lump_sum(row)
            or any(opcc_accuracy.lump_sum({"unit":u}) for u in original)
            or any(_normalized_text(row.get(k)) in LUMP_SUM_PROVENANCE
                   for k in ("unit_note", "qty_source"))):
        return "lump_sum"
    printed = {printed_unit_label(u) for u in original}
    if ("AL" in printed and printed_unit_label(unit) in {"ALLOW", "ALLOWANCE", "ALW"}
            and re.search(r"\ballowances?\b", desc, re.I)):
        if printed <= {"AL", "ALLOW", "ALLOWANCE", "ALW"}:
            return "specified_allowance"
        return "unit_conflict"
    key = str(row.get("project_key") or "").partition("::")[0].rsplit("/", 1)[-1]
    proof = PAYMENT_UNIT_REVIEWS.get(key)
    if proof and proof["printed_unit"] in {"LS", "LUMP SUM"}:
        item_no = str(row.get("item_no") or "").casefold().strip()
        identifiers = [x for items in proof["page_items"].values() for x in items]
        identifiers.extend(proof.get("archive_items", []))
        if any(x.casefold() in (item_no, desc.casefold()) for x in identifiers):
            return "lump_sum"
    if original:
        # A reliable raw physical rate takes precedence over a coincidental
        # annotation; a disagreement must be resolved on the original form.
        measured = {_canonical_unit(u) for u in original}
        if "" in measured or not _canonical_unit(unit):
            return "unknown_payment_unit"
        return "" if measured == {_canonical_unit(unit)} else "unit_conflict"
    if "(" not in desc or row.get("source") not in (None, "", "city_bidtab"):
        return ""
    quantity_unit = _old_plan_quantity(desc)
    if quantity_unit and quantity_unit[1] == _canonical_unit(unit):
        if _decimal(row.get("quantity")) == _decimal(quantity_unit[0]):
            return "ambiguous_original_payment_unit"
    return ""


def exclusion_reason(row):
    """Price-blind; accepts a historical panel row or a target schedule row."""
    desc = str(row.get("description") or row.get("desc_norm") or "")
    family = str(row.get("item_family") or row.get("family") or "")
    unit = row.get("unit", "")
    scope = bid_scope_reason(row)
    if scope == "unknown_bid_scope":
        return scope
    if scope:
        return scope
    payment = original_payment_reason(row, desc, unit)
    if payment:
        return payment
    statuses = {re.sub(r"\W+", "_", _normalized_text(row.get(field))).strip("_")
                for field in ("status", "pricing_status", "coverage_status", "coverage_class")}
    decision = (_normalized_text(row.get("pricing_mode")) == "engineer"
                and _normalized_text(row.get("family_src")) == "user" and family == "other")
    canonical = _canonical_unit(unit)
    if (statuses & (EXCLUDED_STATUS | UNCOVERED_CLASSES) or decision
            or any(_normalized_text(row.get(k)) in TRUE for k in
                   ("is_alternate", "not_covered", "uncovered", "is_uncovered", "new_item", "owner_fixed"))
            or _normalized_text(row.get("covered")) in FALSE
            or coverage.is_uncovered(row.get("desc_norm") or desc, family, canonical or unit)):
        return "outside_model"
    if str(unit or "").strip().upper() in CASH_UNITS or ADMIN_FEE.fullmatch(desc):
        return "nonbid_fee"
    if family == "contingency" or MONEY_LINE.search(desc):
        return "specified_allowance"
    raw = row.get("unit_raw")
    if ("unit_raw" in row and not _canonical_unit(raw)) or not canonical:
        return "unknown_payment_unit"
    if raw and _canonical_unit(raw) != canonical:
        return "unit_conflict"
    if canonical in NONPHYSICAL or rate_kind.classify(desc, canonical) != rate_kind.UNIT_RATE:
        return "not_physical_rate"
    return ""


def eligible_item(row):
    return not exclusion_reason(row)


def _bidder(row):
    return bidder_identity.key_of(str(row.get("bidder") or ""))


def _project_result(rows):
    bidders = defaultdict(dict)
    identities = {}
    dates, markets = set(), set()
    for r in rows:
        bidder = _bidder(r)
        desc = _normalized_text(r.get("desc_norm") or r.get("description"))
        unit = _canonical_unit(r.get("unit"))
        number = _normalized_text(r.get("row_id") or r.get("item_no")) or desc
        if not desc or not number:
            return "missing_line_identity", None
        if not bidder:
            return "missing_contractor_identity", None
        identity = (desc, unit, _decimal(r["quantity"]))
        if number in identities and identities[number] != identity:
            return "inconsistent_payment_row", None
        identities[number] = identity
        q = identity[2]
        if q is None or q < 0:
            return "missing_or_invalid_quantity", None
        if q == 0:
            extension = Decimal(0)
        else:
            price = _decimal(r.get("unit_price"))
            if price is None or price < 0:
                return "missing_or_invalid_eligible_quote", None
            extension = q * price
        if number in bidders[bidder]:
            return "ambiguous_repeat_payment", None
        bidders[bidder][number] = (r, extension)
        dates.add((r.get("bid_date"), r.get("date_precision") or "unknown"))
        markets.add(MARKETS[r["source"]])
    if len(dates) != 1 or len(markets) != 1:
        return "conflicting_project_metadata", None
    day, precision = next(iter(dates))
    try:
        date.fromisoformat(day or "")
    except ValueError:
        return "missing_project_date", None
    if any(len(items) != len(identities) for items in bidders.values()):
        return "incomplete_eligible_basket", None
    amounts = {b: sum(x[1] for x in items.values()) for b,items in bidders.items()}
    lowest = min(amounts.values())
    winners = [b for b, a in amounts.items() if a == lowest]
    if lowest <= 0:
        return "nonpositive_scoped_subtotal", None
    if len(winners) != 1:
        return "tied_scoped_low", None
    return None, (bidders, amounts, winners[0], next(iter(markets)), day, precision)


def _observations(path, db, counts, held):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        fields = rd.fieldnames or []
        required = {"source_set", "source", "project_key", "bid_date", "bidder", "unit",
                    "quantity", "unit_price", "is_engineer_estimate", "item_no", "description"}
        if missing := required.difference(fields):
            raise ValueError("Missing public panel fields: " + ", ".join(sorted(missing)))
        encountered = set()
        for r in rd:
            if r["source_set"] != "external" or r["source"] not in MARKETS:
                counts["nontraining_source"] += 1
                continue
            if _normalized_text(r["is_engineer_estimate"]) not in FALSE:
                counts["contractor_role_not_established"] += 1
                continue
            key = r["project_key"]
            if not key:
                counts["missing_project_key"] += 1
                continue
            encountered.add(key)
            if any(tag in key.lower() for tag in KNOWN_FILE_HOLDS):
                held[key] = "original_document_scope_or_quantity_conflict"
                continue
            reason = exclusion_reason(r)
            if reason:
                counts[reason] += 1
                # A missing or disputed quantity/unit cannot prove that a
                # differently sized common basket was complete.
                if reason in {"unit_conflict", "unknown_payment_unit", "unknown_bid_scope",
                              "ambiguous_original_payment_unit"}:
                    held.setdefault(key, reason)
                continue
            quantity = _decimal(r.get("quantity"))
            if quantity is None or quantity < 0:
                held.setdefault(key, "missing_or_invalid_quantity")
                continue
            retained = {k: r[k] for k in OBSERVED if k in r and k != "unit_price"}
            # A printed zero quantity establishes its extension regardless of
            # a unit price. Retain the physical row but withhold that quote
            # from downstream reference fits, including quantity-blind fits.
            retained["unit_price"] = r["unit_price"] if quantity else ""
            db.execute("INSERT INTO observations VALUES (?,?)",
                       (key, json.dumps(retained, ensure_ascii=True, separators=(",", ":"))))
        observed = {k for k, in db.execute("SELECT DISTINCT project_key FROM observations")}
        for key in encountered.difference(observed, held):
            held[key] = "no_eligible_rows"
        return fields


def build(panel_path, out_dir):
    """Write an isolated candidate panel and per-bidder basket subtotals."""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    outputs = ("master_panel.csv", "eligible_bids.csv", "quality.json")
    if any((target / name).exists() for name in outputs):
        raise FileExistsError("Candidate outputs already exist; choose a fresh directory")
    counts, held = Counter(), {}
    quality = {"accepted_projects": 0, "accepted_rows": 0, "accepted_bidders": 0,
               "retained_zero_quantity_rows": 0}
    with TemporaryDirectory(dir=target) as stage:
        stage = Path(stage)
        db = sqlite3.connect(str(stage / "staging.db"))
        try:
            db.execute("CREATE TABLE observations (project_key TEXT NOT NULL, entry TEXT NOT NULL)")
            fields = _observations(panel_path, db, counts, held)
            db.execute("CREATE INDEX by_project ON observations(project_key)")
            with (stage / outputs[0]).open("w", encoding="utf-8-sig", newline="") as p, \
                 (stage / outputs[1]).open("w", encoding="utf-8", newline="") as b:
                panel = csv.DictWriter(p, fields, extrasaction="ignore")
                bids = csv.DictWriter(b, BID_FIELDS)
                panel.writeheader(); bids.writeheader()
                cursor = db.execute("SELECT project_key,entry FROM observations ORDER BY project_key")
                for key, records in groupby(cursor, lambda x: x[0]):
                    if key in held:
                        continue
                    reason, result = _project_result(json.loads(x[1]) for x in records)
                    if reason:
                        held[key] = reason
                        continue
                    bidders, sums, winner, market, day, precision = result
                    n = len(bidders)
                    first = next(iter(bidders.values()))
                    classified = [r.get("item_family", "") not in ("", "other", "needs_review")
                                  for r, _ in first.values()]
                    share = sum(classified) / len(classified)
                    if share < .5:
                        held[key] = "not_construction_on_eligible_rows"
                        continue
                    quality["accepted_projects"] += 1
                    quality["accepted_bidders"] += n
                    for bidder in sorted(bidders):
                        low = bidder == winner
                        bids.writerow(dict(project_key=key, market=market, bid_date=day,
                                           date_precision=precision, bidder=bidder,
                                           subtotal=format(sums[bidder], "f"),
                                           is_scoped_low=low, n_bidders=n))
                        for number, (r, _) in sorted(bidders[bidder].items()):
                            unit = _canonical_unit(r["unit"])
                            r.update(unit=unit, bidder=bidder, bidder_norm=bidder,
                                     price_basis="all_bids", award_basis="eligible_schedule",
                                     is_engineer_estimate=False, is_low_bidder=low,
                                     n_bidders=n, competition_class=("competitive" if n>=3 else
                                     "thin" if n==2 else "sole"), rate_kind=rate_kind.UNIT_RATE,
                                     constr_share=share, project_kind="construction",
                                     constr_row=int(r.get("item_family","") not in ("","other","needs_review")),
                                     year=day[:4])
                            panel.writerow(r)
                            quality["retained_zero_quantity_rows"] += _decimal(r["quantity"]) == 0
                            quality["accepted_rows"] += 1
        finally:
            db.close()
        quality.update(excluded_observations=dict(sorted(counts.items())),
                       held_projects=dict(sorted(held.items())),
                       held_by_reason=dict(sorted(Counter(held.values()).items())),
                       printed_unit_source_reviews=PAYMENT_UNIT_REVIEWS,
                       unit_evidence=("explicit_raw_field" if "unit_raw" in fields else "archive_normalized_only"),
                       scope_evidence=("explicit_section_field" if set(SCOPE_FIELDS).intersection(fields) else "archive_base_provenance_only"),
                       source_limits="The published archive cannot restore omitted bidders, zero quotes or unparsed payments. Missing source-unit or section columns are not original-document verification.")
        (stage / outputs[2]).write_text(json.dumps(quality,sort_keys=True,indent=2)+"\n",encoding="utf8")
        for name in outputs:
            (stage / name).replace(target / name)
    return quality


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel")
    parser.add_argument("output")
    args = parser.parse_args()
    summary = build(args.panel, args.output)
    print(json.dumps({key: value for key,value in summary.items() if key != "held_projects"}))
