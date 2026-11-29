"""One public contractor-median unit price per identifiable pay position.

Only this position's scope, identity, quantity and quotes are used. A
complete bid schedule, a winner and the other pay items' prices are not inputs.
"""
import argparse
from collections import Counter
import csv
from datetime import date
from decimal import Decimal
from itertools import groupby
import json
from pathlib import Path
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory

if __package__:
    from . import eligible_corpus as C
    from . import public_holdout
else:
    import eligible_corpus as C
    import public_holdout


FIELDS = ("source", "market", "project_key", "bid_date", "date_precision", "row_id",
          "item_no", "description", "desc_norm", "item_family", "unit", "quantity",
          "size_bucket", "size_in", "material", "work_type", "owner", "item_key",
          "n_bidders", "median_unit_price", "unit_raw", "unit_evidence", "availability_evidence")
# Log the original provenance after filtering, without copying any other amount.
META = ("source", "bid_date", "date_precision", "item_no", "description", "desc_norm",
        "item_family", "unit", "quantity", "size_bucket", "size_in", "material",
        "work_type", "owner", "item_key")
LINE_HOLDS = {"unknown_bid_scope", "unit_conflict", "unknown_payment_unit",
              "ambiguous_original_payment_unit"}
UNCLASSIFIED = {"", "other", "needs_review", "unknown", "unclassified"}
NONCONTRACTOR = {"average", "averagebid", "median", "medianbid", "engineersestimate",
                 "engineerestimate", "engineer", "contract", "nobid", "declined"}


def line_id(row):
    return C._normalized_text(row.get("row_id") or row.get("item_no") or row.get("printed_item")
                              or row.get("desc_norm") or row.get("description"))


def position_metadata(row):
    metadata = {key: str(row.get(key) or "").strip() for key in META}
    metadata["desc_norm"] = C._normalized_text(row.get("desc_norm") or row.get("description"))
    metadata["unit"] = C._canonical_unit(row.get("unit"))
    metadata["date_precision"] = metadata["date_precision"] or "unknown"
    quantity = C._decimal(row.get("quantity"))
    if quantity is None or quantity < 0:
        return None, "missing_or_invalid_quantity"
    if quantity == 0:
        return None, "zero_quantity"
    try:
        date.fromisoformat(metadata["bid_date"])
    except ValueError:
        return None, "missing_or_invalid_date"
    if not metadata["desc_norm"]:
        return None, "unidentified_description"
    if C._normalized_text(metadata["item_family"]) in UNCLASSIFIED:
        # A documented original family assignment can resolve a generic archive
        # family. A project classification or other line's price cannot.
        original = str(row.get("verified_item_family") or "").strip()
        if (C._normalized_text(original) in UNCLASSIFIED or
                not str(row.get("classification_source_locator") or "").strip()):
            return None, "unconfirmed_construction_item"
        metadata["item_family"] = original
    metadata["quantity"] = format(quantity.normalize(), "f")
    # A normalized archive unit does not establish the original printed cell.
    raw = str(row.get("unit_raw") or row.get("printed_unit") or row.get("original_unit") or "").strip()
    metadata["unit_raw"] = raw
    metadata["unit_evidence"] = "supplied_source_unit" if raw else "archive_normalized_only"
    if raw and C._normalized_text(row.get("unit_note")) == "unit_in_description":
        metadata["unit_raw"] = ""
        metadata["unit_evidence"] = "recovered_from_description"
    key = str(row.get("project_key") or "").partition("::")[0].rsplit("/", 1)[-1]
    original = C.PAYMENT_UNIT_REVIEWS.get(key)
    if original and original["printed_unit"] == metadata["unit"] and any(
            str(row.get("item_no") or "") in ids for ids in original["page_items"].values()):
        metadata["unit_raw"] = original["printed_unit"]
        metadata["unit_evidence"] = "verified_original_payment_unit"
    metadata["availability_evidence"] = ("archive_recorded_opening" if metadata["date_precision"]
                                        in {"precise","exact","day"} else "archive_imprecise_date")

    size = C._decimal(metadata["size_in"])
    if size is not None:
        metadata["size_in"] = format(size.normalize(), "f")
    return metadata, ""


def _scan(panel, db, counts, known_holds):
    required = {"source", "source_set", "project_key", "is_engineer_estimate", "bidder",
                "bid_date", "item_no", "description", "item_family", "unit", "quantity", "unit_price"}
    registered_holdouts = {}
    with Path(panel).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if missing := required.difference(reader.fieldnames or ()):
            raise ValueError("Missing public panel fields: " + ", ".join(sorted(missing)))
        for r in reader:
            if r["source"] not in C.MARKETS or r["source_set"] != "external":
                counts["outside_public_contractor_sources"] += 1
                continue
            if C._normalized_text(r["is_engineer_estimate"]) not in C.FALSE:
                counts["noncontractor_role"] += 1
                continue
            project = r["project_key"]
            if not project:
                counts["missing_project_identity"] += 1
                continue
            if project not in registered_holdouts:
                registered_holdouts[project] = public_holdout.is_holdout(project)
            if registered_holdouts[project]:
                counts["registered_holdout_source"] += 1
                continue
            if any(token in project.lower() for token in C.KNOWN_FILE_HOLDS):
                known_holds.add(project)
                counts["documented_source_scope_conflict"] += 1
                continue
            number = line_id(r)
            if not number:
                counts["missing_row_identity"] += 1
                continue
            firm = C._bidder(r)
            if not firm or firm in NONCONTRACTOR:
                counts["unidentified_contractor"] += 1
                continue
            reason = C.exclusion_reason(r)
            if reason:
                counts[reason] += 1
                if reason in LINE_HOLDS:
                    db.execute("INSERT INTO positions VALUES (?,?,?,?,?,?)",
                               (project,number,firm,reason,"",""))
                continue
            meta, reason = position_metadata(r)
            if reason:
                counts[reason] += 1
                db.execute("INSERT INTO positions VALUES (?,?,?,?,?,?)",
                           (project,number,firm,reason,"",""))
                continue
            # Read the quote only after deciding membership. Missing and
            # non-finite values never become zero or eliminate another bidder.
            value = C._decimal(r["unit_price"])
            if value is None or value < 0:
                counts["missing_or_invalid_contractor_quote"] += 1
                rate = ""
            else:
                rate = format(value.normalize(), "f")
            db.execute("INSERT INTO positions VALUES (?,?,?,?,?,?)",
                       (project,number,firm,"",json.dumps(meta,separators=(",",":")),rate))
        return reader.fieldnames


def _position(records, with_quartile=False):
    metadata, signature = None, None
    quotes = {}
    reasons = set()
    for _, _, firm, reason, raw_meta, price in records:
        if reason:
            reasons.add(reason)
            continue
        m = json.loads(raw_meta)
        sig = tuple(m[k] for k in META if k not in ("description", "item_no"))
        if signature is not None and sig != signature:
            reasons.add("conflicting_item_identity")
        if metadata is None or (m["description"],m["item_no"]) < (metadata["description"],metadata["item_no"]):
            metadata = m
        signature = sig
        if price:
            value = Decimal(price)
            if firm in quotes and (quotes[firm] != value or not m["item_no"]):
                reasons.add("ambiguous_repeated_contractor_quote")
            quotes[firm] = value
    if reasons:
        return None, sorted(reasons)
    if not quotes:
        return None, ["no_usable_contractor_quotes"]
    prices = sorted(quotes.values())
    result = dict(metadata, n_bidders=len(prices), median_unit_price=format(median(prices), "f"))
    if with_quartile:
        left, remainder = divmod(len(prices) - 1, 4)
        quartile = prices[left]
        if remainder:
            quartile += (prices[left + 1] - prices[left]) * remainder / 4
        result["q25_unit_price"] = format(quartile, "f")
    return result, []


def build(panel_path, out_dir, *, with_quartile=False):
    """Build a disk-backed, deterministic public unit quote archive."""
    directory = Path(out_dir)
    directory.mkdir(parents=True,exist_ok=True)
    data_file = "unit_quote_observations.csv" if with_quartile else "unit_observations.csv"
    audit_file = "quality.json"
    if any((directory/name).exists() for name in (data_file,audit_file)):
        raise FileExistsError("A unit observation archive already exists; use a new output directory")
    ignored, held, markets = Counter(), Counter(), Counter()
    source_holds, projects = set(), set()
    contractor_votes = 0
    with TemporaryDirectory(dir=directory) as work:
        work = Path(work)
        db = sqlite3.connect(str(work/"staging.db"))
        try:
            db.execute("CREATE TABLE positions(project TEXT, pos TEXT, firm TEXT, reason TEXT, metadata TEXT, rate TEXT)")
            fields = _scan(panel_path,db,ignored,source_holds)
            db.execute("CREATE INDEX by_pos ON positions(project,pos)")
            with (work/data_file).open("w",encoding="utf-8",newline="") as out:
                output_fields = FIELDS + ("q25_unit_price",) if with_quartile else FIELDS
                output = csv.DictWriter(out, fieldnames=output_fields)
                output.writeheader()
                cursor=db.execute("SELECT project,pos,firm,reason,metadata,rate FROM positions ORDER BY project,pos")
                for (project,number), rows in groupby(cursor,lambda r:(r[0],r[1])):
                    m, reasons = _position(rows, with_quartile)
                    if reasons:
                        held.update(reasons)
                        continue
                    market = C.MARKETS[m["source"]]
                    output.writerow(dict(m,project_key=project, row_id=number,market=market))
                    projects.add(project)
                    markets[market] += 1
                    contractor_votes += m["n_bidders"]
        finally:
            db.close()
        report=dict(unit_observations=sum(markets.values()),distinct_projects=len(projects),
                    contractor_unit_votes=contractor_votes,observations_by_market=dict(markets),
                    skipped_source_rows=dict(sorted(ignored.items())),
                    position_hold_reasons=dict(sorted(held.items())),known_source_holds=sorted(source_holds),
                    unit_evidence="explicit_raw_field" if "unit_raw" in fields else "archive_normalized_only",
                    scope_evidence="explicit_section_field" if set(C.SCOPE_FIELDS).intersection(fields)
                    else "archive_base_provenance_only", printed_unit_source_reviews=C.PAYMENT_UNIT_REVIEWS)
        (work/audit_file).write_text(json.dumps(report,sort_keys=True,indent=2)+"\n",encoding="utf-8")
        for name in (data_file,audit_file):
            (work/name).replace(directory/name)
    return report


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("panel")
    cli.add_argument("out_dir")
    cli.add_argument("--with-quartile", action="store_true",
                     help="Also calculate the lower quartile from distinct bidders on the same pay position.")
    args=cli.parse_args()
    summary=build(args.panel, args.out_dir, with_quartile=args.with_quartile)
    print(json.dumps({k:summary[k] for k in ("unit_observations","distinct_projects","contractor_unit_votes","observations_by_market")}))
