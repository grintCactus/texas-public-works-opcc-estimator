"""Recognize a facility type printed on one verified blank municipal bid form."""

from collections.abc import Mapping


# City of Frisco solicitation 2401-054, Exhibit A. On PDF page 44 all fourteen
# unit and extended price cells are blank and the form ends with one total.
FRISCO_SIDEWALK_PROJECT = (
    "external/frisco/2024-02-22_Bid_2401-054_FY_2024_Sidewalk_Repairs_"
    "Bid_Tabulation.pdf::printed-base"
)
BLANK_FORM_SHA256 = "fda198973e3028ccd6b46bb262b845c0fbde3ac283583c379c7bb9471b0a0b83"
RAMP_DESCRIPTION = "ALTERNATE BARRIER FREE RAMP, complete in place"


def verifies_base_name(row):
    """Allow the printed item name only under its exact verified schedule identity.

    Callers supply the case owner, market and original project key alongside the
    issued blank-form row. This verifies the name only; explicit section and
    coverage checks still apply. No bidder or bid amount is used.
    """
    if not isinstance(row, Mapping) or row.get("project_key") != FRISCO_SIDEWALK_PROJECT:
        return False
    if row.get("owner") != "City of Frisco" or row.get("market") != "municipal":
        return False
    if row.get("bid_scope") != "base":
        return False
    base_labels = {"base", "base bid", "base items", "base bid items"}
    if any(str(row[key]).strip().lower() not in base_labels for key in ("section_role", "scope") if key in row):
        return False
    if "is_alternate" in row and str(row["is_alternate"]).strip().lower() not in {"false", "0", "no", "n"}:
        return False
    if row.get("description") != RAMP_DESCRIPTION or row.get("row_id") != "8" or row.get("item_no") != "8":
        return False
    if row.get("source_page") != 44 or row.get("quantity") not in (89, "89", "89.0"):
        return False
    if row.get("unit") != "EA" or row.get("unit_raw") != "EA":
        return False
    if any(row[key] != "EA" for key in ("printed_unit", "original_unit", "evidence_printed_unit") if key in row):
        return False
    if "evidence_printed_quantity" in row and row["evidence_printed_quantity"] != "89":
        return False
    witness = row.get("source_scope_witness")
    return (isinstance(witness, Mapping)
            and witness.get("kind") == "issued_blank_contiguous_bid_form"
            and witness.get("source_sha256") == BLANK_FORM_SHA256
            and witness.get("pdf_page") == 44
            and witness.get("spec_no") == "321655"
            and witness.get("item_no") == "8"
            and row.get("spec_no", "321655") == "321655")
