"""The Frisco facility-name exception is specific to one blank proposal row."""

import unittest

from src.verified_base_position import verifies_base_name


def original_schedule_row():
    return {
        "project_key": "external/frisco/2024-02-22_Bid_2401-054_FY_2024_Sidewalk_Repairs_Bid_Tabulation.pdf::printed-base",
        "owner": "City of Frisco", "market": "municipal", "row_id": "8", "item_no": "8",
        "quantity": 89.0, "unit": "EA", "unit_raw": "EA", "bid_scope": "base", "source_page": 44,
        "description": "ALTERNATE BARRIER FREE RAMP, complete in place",
        "evidence_printed_unit": "EA", "evidence_printed_quantity": "89",
        "source_scope_witness": {
            "kind": "issued_blank_contiguous_bid_form",
            "source_sha256": "fda198973e3028ccd6b46bb262b845c0fbde3ac283583c379c7bb9471b0a0b83",
            "pdf_page": 44, "spec_no": "321655", "item_no": "8",
        },
    }


class VerifiedBaseNameTest(unittest.TestCase):
    def test_original_blank_row(self):
        self.assertTrue(verifies_base_name(original_schedule_row()))

    def test_required_identity_fields(self):
        row = original_schedule_row()
        for field in ("project_key", "owner", "market", "row_id", "item_no", "description", "source_page",
                      "unit", "unit_raw", "quantity", "bid_scope", "source_scope_witness"):
            with self.subTest(missing=field):
                self.assertFalse(verifies_base_name({k:v for k,v in row.items() if k != field}))

    def test_different_document_position_and_units(self):
        row = original_schedule_row()
        changes = (
            ("owner", "City of Plano"), ("market", "txdot"),
            ("project_key", row["project_key"].replace("2401-054", "2401-050")),
            ("project_key", row["project_key"].replace("/frisco/", "/plano/")),
            ("project_key", row["project_key"].replace("::printed-base", "::addendum")),
            ("row_id", "5"), ("item_no", "5"), ("spec_no", "321656"), ("source_page", 92),
            ("unit", "DOL"), ("unit_raw", "UNKNOWN"), ("unit_raw", "LS"), ("quantity", 88.9),
            ("quantity", "$89"), ("evidence_printed_quantity", "88"), ("original_unit", "LF"),
            ("evidence_printed_unit", "SY"), ("printed_unit", "?"),
            ("description", "ALTERNATE BARRIER FREE RAMP"), ("description", "BID ALTERNATE 8"),
        )
        for name,value in changes:
            with self.subTest(field=name, value=value):
                self.assertFalse(verifies_base_name({**row, name:value}))

    def test_exact_evidence(self):
        row = original_schedule_row()
        witness = row["source_scope_witness"]
        changes = {"source_sha256": "0" * 64, "kind": "completed_bid_tab", "pdf_page": 92,
                   "spec_no": "321656", "item_no": "9"}
        for key,value in changes.items():
            with self.subTest(key=key):
                self.assertFalse(verifies_base_name({**row, "source_scope_witness": {**witness, key:value}}))
                self.assertFalse(verifies_base_name({**row, "source_scope_witness":
                                                     {k:v for k,v in witness.items() if k != key}}))
        for malformed in (None, "verified", []):
            self.assertFalse(verifies_base_name({**row, "source_scope_witness": malformed}))

    def test_explicit_section_always_controls(self):
        row = original_schedule_row()
        for key,value in (("bid_scope", "alternate"), ("scope", "alternate"), ("section_role", "optional"),
                          ("section_role", "additive"), ("scope", "unresolved section"),
                          ("is_alternate", True), ("is_alternate", "yes"), ("is_alternate", "unknown")):
            with self.subTest(field=key, value=value):
                self.assertFalse(verifies_base_name({**row, key:value}))
        self.assertTrue(verifies_base_name({**row, "is_alternate": False, "section_role": "base bid"}))


if __name__ == "__main__":
    unittest.main()
