"""Identify independent lettings while preserving original archive keys in receipts.

The file aliases share Git blobs in public archive e5d736f901bb52cb7f9086be4568066418acee9c.
For the adjudicated multi-contract packet see docs/UNIT_SOURCE_IDENTITY.md.
"""
from functools import lru_cache
import re

_BYTE_IDENTICAL_GROUPS = (
    (
        "external/_pre2020/collin_county/2020-04-20_48292_Award_-_CCCCD_Bid_Tabulation_by_Line_Item_Spreadsheet.pdf",
        "external/collin_county/2021-12-13_51388_Award_-_CCCCD_Bid_Tabulation_by_Line_Item_Spreadsheet.pdf",
        "external/collin_county/2022-11-21_53175_Award_-_CCCCD_Bid_Tabulation_by_Line_Item_Spreadsheet.pdf",
    ),
    (
        "external/_pre2020/collin_county/2020-09-14_49005_2020-136_Change_Order_1_Bid_Tab_Updated_08.04.20.pdf",
        "external/_pre2020/collin_county/2020-09-14_49007_2020-136_Change_Order_1_Bid_Tab_Updated_08.04.20.pdf",
        "external/_pre2020/collin_county/2020-09-28_49006_2020-136_Change_Order_1_Bid_Tab_Updated_08.04.20.pdf",
    ),
    (
        "external/_pre2020/hill_county_ewp/HC-EWP-04_Richland_Creek_49_65_66_70_71A_Abstract_of_Bids.pdf",
        "external/_pre2020/nrcs_ewp/HillCounty_EWP-04_Richland_Creek_Abstract_of_Bids.pdf",
    ),
    (
        "external/_pre2020/hill_county_ewp/HC-EWP-05_Abstract_of_Bids.pdf",
        "external/_pre2020/nrcs_ewp/HillCounty_EWP-05_RC45_46_86_Tehuacana_Creek_Abstract_of_Bids.pdf",
    ),
    (
        "external/_pre2020/legistar/mesquite/2020-04-03_20-4765_Bid_Tabulation.pdf",
        "external/_pre2020/mesquite/2019-037.pdf",
    ),
    (
        "external/_pre2020/legistar/mesquite/2020-06-11_20-4855_Bid_Tabulation.pdf",
        "external/_pre2020/mesquite/2020-073.pdf",
    ),
    (
        "external/_pre2020/legistar/mesquite/2020-11-13_20-5135_Bid_Tabulation.pdf",
        "external/_pre2020/mesquite/2020-093.pdf",
    ),
    (
        "external/collin_county/2021-06-28_50499_Change_Order_2_-_QUOTE_2019-188_Tabulation.pdf",
        "external/collin_county/2021-06-28_50506_Change_Order_2_-_QUOTE_2019-188_Tabulation.pdf",
    ),
    (
        "external/collin_county/2021-06-28_50505_50499_Change_Order_2_-_QUOTE_2019-188_Tabulation.pdf",
        "external/collin_county/2021-06-28_50507_Change_Order_2_-_QUOTE_2019-188_Tabulation.pdf",
    ),
    (
        "external/collin_county/2021-10-04_51011_2020-368_Quote_Tabulation.pdf",
        "external/collin_county/2021-10-04_51012_2020-368_Quote_Tabulation.pdf",
    ),
    (
        "external/collin_county/2022-02-14_51599_Change_Order_3_2019-188_Bid_Tabulation.pdf",
        "external/collin_county/2022-02-14_51600_Change_Order_3_2019-188_Bid_Tabulation.pdf",
    ),
    (
        "external/collin_county/2022-06-20_52219_52221_Whole_tabulation_after_change_order_4.pdf",
        "external/collin_county/2022-06-20_52221_52221_Whole_tabulation_after_change_order_4.pdf",
    ),
    (
        "external/collin_county/2022-06-20_52239_2020-125_Bid_Tabulation_Change_Order_2.pdf",
        "external/collin_county/2022-06-20_52241_2020-125_Bid_Tabulation_Change_Order_2.pdf",
    ),
    (
        "external/collin_county/2022-06-20_52242_Change_Order_3_-_2020-186_AWARD_Bid_Tabulation_by_Supplier_Spreadsheet.pdf",
        "external/collin_county/2022-06-20_52243_Change_Order_3_-_2020-186_AWARD_Bid_Tabulation_by_Supplier_Spreadsheet.pdf",
        "external/collin_county/2022-06-20_52245_Change_Order_3_-_2020-186_AWARD_Bid_Tabulation_by_Supplier_Spreadsheet.pdf",
    ),
    (
        "external/collin_county/2022-09-12_52596_2020-368_Tabulation_Change_Order_2_Renew_2.pdf",
        "external/collin_county/2022-09-12_52597_2020-368_Tabulation_Change_Order_2_Renew_2.pdf",
    ),
    (
        "external/collin_county/2022-11-07_53087_REVISED_Bid_tab_FY23_10.26.22.pdf",
        "external/collin_county/2022-11-07_53090_REVISED_Bid_tab_FY23_10.26.22.pdf",
        "external/collin_county/2022-11-14_53091_REVISED_Bid_tab_FY23_10.26.22.pdf",
        "external/collin_county/2022-11-14_53092_REVISED_Bid_tab_FY23_10.26.22.pdf",
    ),
    (
        "external/collin_county/2022-12-05_53266_Revised_Bid_tab_2022-283_Nov_2022.pdf",
        "external/collin_county/2022-12-05_53267_Revised_Bid_tab_2022-283_Nov_2022.pdf",
        "external/collin_county/2022-12-05_53268_Revised_Bid_tab_2022-283_Nov_2022.pdf",
    ),
    (
        "external/collin_county/2023-03-06_53667_Bid_Tabulation_2023-123.pdf",
        "external/collin_county/2023-123_General_Road_Reconstruction_BidTab.pdf",
    ),
    (
        "external/collin_county/2023-05-01_53898_2022-055_Change_Order_-_Award_Tabulation.pdf",
        "external/collin_county/2023-05-01_53899_2022-055_Change_Order_-_Award_Tabulation.pdf",
        "external/collin_county/2023-05-01_53900_2022-055_Change_Order_-_Award_Tabulation.pdf",
    ),
    (
        "external/collin_county/2024-06-10_56024_56024_IFB_9200_JRH1052REBID_BID_TAB_v2_CommentsRemoved.pdf",
        "external/collin_county/2024-09-09_56559_Bid_Tabulation.pdf",
    ),
    (
        "external/collin_county/2024-10-14_56865_2024-440_Full_Bid_Tabulation.pdf",
        "external/collin_county/2025-01-13_57255_2024-440_Full_Bid_Tabulation.pdf",
    ),
    (
        "external/collin_county/2025-03-31_57748_Change_Order_Tabulation_-_2023-073_As_of_3.19.2025.pdf",
        "external/collin_county/2025-03-31_57749_Change_Order_Tabulation_-_2023-073_As_of_3.19.2025.pdf",
        "external/collin_county/2025-03-31_57750_Change_Order_Tabulation_-_2023-073_As_of_3.19.2025.pdf",
    ),
    (
        "external/garland/Garland_Bid_Schedule_2025-01-08.pdf",
        "external/garland/Garland_Engineering_Bid_Schedule_2025.pdf",
    ),
    (
        "external/legistar/coppell/2025-03-17_2025-7970_Bid_Tab.pdf.pdf",
        "external/legistar/coppell/2026-04-03_2026-0174_Bid_Tabulation.pdf.pdf",
    ),
    (
        "external/legistar/farmersbranch/2025-04-24_R2025-072_Bid_Tab.pdf",
        "external/legistar/farmersbranch/2025-06-18_R2025-109_Bid_Tab.pdf",
    ),
    (
        "external/legistar/mansfield/2023-09-13_23-5594_Bid_Tab_-_Rose_Park_Parking.pdf.pdf",
        "external/legistar/mansfield/2023-09-18_23-5611_Exhibit_A_-_Bid_Tabulation.pdf",
    ),
)

_CANONICAL_PATH = {
    alias: paths[0]
    for paths in _BYTE_IDENTICAL_GROUPS
    for alias in paths[1:]
}

_GRAND_PRAIRIE_PACKET = (
    "external/grand_prairie/2024-05-21_Dry_Branch_Channel_Slope_"
    "Reconstruction_DevCommittee_Packet_with_Bid_Tabulation.pdf"
)
# Printed bid-tab pages in the May 21, 2024 council packet. Some pages are
# award narratives. Only sections on the identified bid tables are classified.
_GRAND_PRAIRIE_PAGES = {
    53: "rfb-24089",
    57: "wo-02207503-02305203", 58: "wo-02207503-02305203", 59: "wo-02207503-02305203",
    75: "bid-24103", 76: "bid-24103",
}
_SECTION = re.compile(r"(?:p(\d+)t\d+|coords_p(\d+))(?:\+\w+)*")


@lru_cache(maxsize=8192)
def _parts(market, project_key):
    market = (market or "").strip().casefold()
    key = (project_key or "").strip()
    if not key:
        return "", ""
    if market != "municipal":
        return f"{market}:{key}", ""
    path, _, section = key.partition("::")
    path = _CANONICAL_PATH.get(path, path)
    contract = ""
    if path == _GRAND_PRAIRIE_PACKET:
        page = _SECTION.fullmatch(section)
        if page:
            contract = _GRAND_PRAIRIE_PAGES.get(int(page.group(1) or page.group(2)), "")
    return f"{market}:{path}", contract


def source_identity(market, project_key):
    """Return an independent source key. An unnamed future project has no source."""
    document, contract = _parts(market, project_key)
    return f"{document}::{contract}" if contract else document


def same_source(market, left, right):
    """Exclude a possible self reference, including an unidentified contract in a packet."""
    left_doc, left_contract = _parts(market, left)
    right_doc, right_contract = _parts(market, right)
    return bool(left_doc and left_doc == right_doc
                and (not left_contract or not right_contract or left_contract == right_contract))


def ambiguous_source(market, project_key):
    """A donor in a verified multi-contract packet needs an assigned contract."""
    document, contract = _parts(market, project_key)
    return document == "municipal:" + _GRAND_PRAIRIE_PACKET and not contract


def source_date_hold(market, project_key, day):
    """Hold a letting whose recorded opening lacks or contradicts a verified date."""
    document, contract = _parts(market, project_key)
    if document != "municipal:" + _GRAND_PRAIRIE_PACKET:
        return False
    if contract == "bid-24103":
        return True
    verified = {
        "rfb-24089": "2024-04-03",
        "wo-02207503-02305203": "2024-04-30",
    }
    return contract in verified and str(day) != verified[contract]
