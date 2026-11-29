"""Independent source, alias and verified packet boundaries."""
import unittest

from src.unit_source_identity import ambiguous_source, same_source, source_date_hold, source_identity


class SourceIdentityTests(unittest.TestCase):
    def test_richardson_is_one_letting_across_bid_tab_pages(self):
        path = "external/richardson/2021-11-17_Bid_08-22_Nantucket_Branch_Channel_Improvements_Bid_Tabulation.pdf"
        self.assertEqual(source_identity("municipal", path+"::p2t0"), source_identity("municipal", path+"::p3t0"))
        self.assertTrue(same_source("municipal", path, path+"::p3t0"))
        self.assertFalse(same_source("municipal", path, path.replace("richardson/", "other/")))
        self.assertNotEqual(source_identity("txdot", path), source_identity("municipal", path))
        self.assertNotEqual(source_identity("txdot", path+"::A"), source_identity("txdot", path+"::B"))
        self.assertEqual(source_identity("municipal", None), "")
        self.assertFalse(same_source("municipal", "", ""))

    def test_same_bytes_different_archive_names_cannot_be_own_history(self):
        a = "external/garland/Garland_Bid_Schedule_2025-01-08.pdf::p4t0"
        b = "external/garland/Garland_Engineering_Bid_Schedule_2025.pdf::p5t0"
        self.assertTrue(same_source("municipal", a, b))
        self.assertEqual(source_identity("municipal", a), source_identity("municipal", b))

    def test_grand_prairie_three_documented_contracts(self):
        path = ("external/grand_prairie/2024-05-21_Dry_Branch_Channel_Slope_"
                "Reconstruction_DevCommittee_Packet_with_Bid_Tabulation.pdf")
        a, b, c = [path+"::"+s for s in ("p53t0", "p59t0", "p76t0+inferred_cols")]
        self.assertEqual(3,len({source_identity("municipal", k) for k in (a,b,c)}))
        self.assertFalse(same_source("municipal", a,b))
        self.assertFalse(same_source("municipal", b,c))
        self.assertTrue(same_source("municipal", c, path+"::p75t0"))
        self.assertTrue(same_source("municipal", a, path+"::unverified"))
        self.assertTrue(same_source("municipal", path, c))
        self.assertTrue(ambiguous_source("municipal", path+"::unverified"))
        self.assertFalse(ambiguous_source("municipal", b))
        self.assertTrue(source_date_hold("municipal", a, "2024-04-30"))
        self.assertFalse(source_date_hold("municipal", a, "2024-04-03"))
        self.assertFalse(source_date_hold("municipal", b, "2024-04-30"))
        self.assertTrue(source_date_hold("municipal", b, "2024-04-29"))
        self.assertTrue(source_date_hold("municipal", c, "2024-04-30"))
        self.assertFalse(source_date_hold("txdot", c, "2024-04-30"))
