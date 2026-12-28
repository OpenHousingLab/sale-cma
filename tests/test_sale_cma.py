import contextlib
import copy
import datetime as dt
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
SCRIPT = ROOT / "scripts" / "sale_cma.py"
SPEC = importlib.util.spec_from_file_location("sale_cma", SCRIPT)
CMA = importlib.util.module_from_spec(SPEC)
sys.dont_write_bytecode = True
SPEC.loader.exec_module(CMA)


def listing(reference, **values):
    return {
        "ListingId": reference, "UnparsedAddress": f"{(reference or 'D100')[1:]} Nettlepaper Street",
        "UnitNumber": "2", "PostalCode": "00001", "City": "Sampleton",
        "MlsStatus": "Active", "ListPrice": 690000, "BedroomsTotal": 2,
        "BathroomsTotalDecimal": 2, "LivingArea": 1050, "PropertySubType": "Condominium",
        "ListingContractDate": "2041-06-15", "YearBuilt": 2009, **values,
    }


def sale(reference, **values):
    return listing(reference, **{"MlsStatus": "Closed", "CloseDate": "2041-07-02",
                                 "PurchaseContractDate": "2041-06-26", "ClosePrice": 680000, **values})


def failed(reference, **values):
    return listing(reference, **{"MlsStatus": "Expired", "OffMarketDate": "2041-06-29", **values})


def ids(evidence, group):
    return [row["listing_id"] for row in evidence["groups"][group]]


def codes(items):
    return {item["code"] for item in items}


def decision_using(*refs):
    return {
        "broker_reviewed": True, "market_change": None,
        "comps": [{"id": ref, "adjustments": []} for ref in refs],
        "value": {"low": 625000 if len(refs) < 3 else 645000, "likely": 680000,
                  "high": 735000 if len(refs) < 3 else 715000, "basis": list(refs), "why": "Example."},
        "refused": None, "what_if": [], "caveats": ["Limited condition evidence."], "questions": [],
    }


@contextlib.contextmanager
def local_server(respond):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            status, body, headers = respond(self.path, len(requests))
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode("utf-8"))

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


class SaleCMATests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix=".sale-cma-test-", dir=ROOT)
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        self.subject = CMA.read_json(EXAMPLES / "subject.json")
        self.subject["seen_in_person"] = True

    def json_file(self, name, data):
        path = self.directory / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8", newline="\n")
        return path

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = CMA.main([str(arg) for arg in args])
        return code, out.getvalue(), err.getvalue()

    def prepare(self, records):
        subject = self.json_file("subject.json", self.subject)
        source = self.json_file("listings.json", records)
        return CMA.prepare(subject, [source])

    def fetch(self, url, token="fictional-cma-token", *opts):
        subject = self.json_file("subject.json", self.subject)
        target = self.directory / "raw.json"
        with patch.dict(os.environ, {"SALE_CMA_TOKEN": token}):
            result = self.run_cli("fetch", "--subject", subject, "--base-url", url,
                                  "--out", target, *opts)
        return result, target

    def assert_groups(self, evidence, **expected):
        for group, references in expected.items():
            self.assertEqual(ids(evidence, group), references, group)

    def test_columns_and_ambiguous_encoding_mapping(self):
        path = self.directory / "listings.csv"
        path.write_bytes("Listing #;Rue;Town;List Price;Asking Price;Status code;Beds;Condo Fee\n"
                         "D101;9 Spiralmint Street;Sampleton;689000;700000;ACT;2;465\n"
                         "D102;7 Rêverfern Lane;Sampleton;700001;700002;ACT;2;405\n".encode("cp1252"))
        code, out, err = self.run_cli("columns", path)
        self.assertEqual((code, err), (0, ""))
        result = json.loads(out)
        self.assertEqual(result["ambiguous"], {"price_asked": ["List Price", "Asking Price"]})
        self.assertEqual(result["suggested_mapping"]["listing_id"], "Listing #")
        subject = self.json_file("subject.json", self.subject)
        with self.assertRaisesRegex(CMA.BadInput, "ambiguous headers"):
            CMA.prepare(subject, [path])
        mapping = self.json_file("mapping.json", {"columns": {"address": "Rue", "status": "Status code",
                                                               "price_asked": "List Price"}, "status": {"ACT": "active"}})
        evidence = CMA.prepare(subject, [path], mapping)
        self.assert_groups(evidence, active=["D101", "D102"])
        self.assertEqual(evidence["groups"]["active"][0]["price_asked"], 689000)
        self.assertEqual(evidence["groups"]["active"][1]["address"], "7 Rêverfern Lane")
        result, _ = CMA.suggest(["MLS #", "UnparsedAddress", "MlsStatus", "StandardStatus", "ListPrice", "Beds"])
        self.assertEqual(result["suggested_mapping"]["listing_id"], "MLS #")
        self.assertEqual(result["suggested_mapping"]["status"], "MlsStatus")

    def test_csv_physical_lines_extra_cells_and_blank_line(self):
        path = self.directory / "listings.csv"
        path.write_text('ListingId,Street Address,Listing Status,List Price,Beds,Public Remarks\n'
                        'D101,3 Glimmerreed Lane,Active,685000,2,"Line one\nline two"\n'
                        'D102,4 Glimmerreed Lane,Active,650000,2,Note,Extra\n\n', encoding="utf-8")
        evidence = CMA.prepare(self.json_file("subject.json", self.subject), [path])
        self.assert_groups(evidence, active=["D101"], needs_check=["D102"])
        self.assertEqual(evidence["groups"]["needs_check"][0]["line"], 4)
        self.assertEqual(evidence["source_files"][0]["rows"], 2)
        path.write_text('Address,Status\n"Broken', encoding="utf-8")
        with self.assertRaisesRegex(CMA.BadInput, "listings.csv line 2"):
            CMA.csv_input(path)

    def test_reso_fallback_and_multiple_sources(self):
        subject = self.json_file("subject.json", self.subject)
        first = self.json_file("first.json", {"value": [listing("D101", UnparsedAddress=None,
                                 StreetNumber="5", StreetName="Silverspool", StreetSuffix="Road",
                                 MlsStatus=None, StandardStatus="Active")], "truncated": True})
        second = self.json_file("second.json", [listing("D102", PropertyType="Residential")])
        evidence = CMA.prepare(subject, [first, second])
        self.assert_groups(evidence, active=["D101", "D102"])
        self.assertEqual(evidence["groups"]["active"][0]["address"], "5 Silverspool Road")
        self.assertTrue(evidence["truncated"])
        self.assertIn("truncated", " ".join(evidence["notes"]))

    def test_status_vocabulary_and_mapping(self):
        expected = {
            "closed": ("Closed", "Sold"),
            "active": ("Active", "New", "Price Changed", "Back on Market", "Extended", "Reactivated", "Coming Soon"),
            "pending": ("Pending", "Under Agreement", "Contingent", "Active Under Contract"),
            "failed": ("Expired", "Canceled", "Cancelled", "Withdrawn", "Temporarily Withdrawn"),
        }
        for kind, names in expected.items():
            rows = [sale(f"D{i}", MlsStatus=name) if kind == "closed" else
                    listing(f"D{i}", MlsStatus=name, OffMarketDate="2041-06-20") for i, name in enumerate(names)]
            with self.subTest(kind=kind):
                self.assertEqual(len(names), len(self.prepare(rows)["groups"][kind]))
        evidence = self.prepare([listing(f"D{i}", MlsStatus=name)
                                 for i, name in enumerate(("Leased", "Rented", "Killed", "Delete", "Something else"))])
        self.assertEqual(len(evidence["groups"]["needs_check"]), 5)

    def test_sale_amounts_and_excluded_reso_types(self):
        types = ("Residential Lease", "Residential Income", "Land", "Commercial Sale", "Business Opportunity", "Farm")
        rows = [listing(f"D{i}", PropertyType=kind) for i, kind in enumerate(types)]
        rows.extend([listing("D100", ListPrice=19999), sale("D101", ClosePrice=19999),
                     sale("D102", ClosePrice=20000, ConcessionsAmount=20000), sale("D103", ClosePrice=None),
                     sale("D104", CloseDate=None), listing("D105", ListPrice=20000),
                     sale("D106", ConcessionsAmount=6500), sale("D107", ConcessionsAmount=-1),
                     listing("D108", AssociationFee=-1), listing("D109", LotSizeSquareFeet=-1),
                     listing("D110", BelowGradeFinishedArea=-1), listing("D111", GarageSpaces=-1),
                     listing("D112", OriginalListPrice=0), listing("D113", ListPrice=True)])
        evidence = self.prepare(rows)
        self.assert_groups(evidence, active=["D105"], closed=["D106"])
        self.assertEqual(len(evidence["groups"]["needs_check"]), len(rows) - 2)
        self.assertEqual(evidence["groups"]["closed"][0]["net_price"], 673500)
        self.assertIn("concession", evidence["groups"]["closed"][0]["flags"])
        self.assertEqual(evidence["summary"]["closed_net_prices"], {"min": 673500, "max": 673500, "median": 673500})
        self.assertIn("too low for a sale", CMA.json_text(evidence["groups"]["needs_check"]))

    def test_reso_csv_separates_type_from_subtype(self):
        path = self.directory / "listings.csv"
        path.write_text("ListingId,UnparsedAddress,MlsStatus,ListPrice,BedroomsTotal,PropertyType,PropertySubType\n"
                        "D101,1 Reedspindle Lane,Active,680000,2,Residential,Condominium\n"
                        "D102,2 Reedspindle Lane,Active,685000,2,Residential Income,Condominium\n",
                        encoding="utf-8")
        evidence = CMA.prepare(self.json_file("subject.json", self.subject), [path])
        self.assert_groups(evidence, active=["D101"], needs_check=["D102"])
        self.assertEqual(evidence["groups"]["active"][0]["property_type"], "Condominium")

    def test_subject_validation(self):
        for update, match in (({"property_type": "Multi-family"}, "multi-family"),
                              ({"property_type": None}, "property_type"), ({"label": ""}, "label"),
                              ({"seen_in_person": 1}, "seen_in_person"), ({"beds": True}, "beds"),
                              ({"as_of": "2041-02-29"}, "date"), ({"condition": "E"}, "condition"),
                              ({"settings": {"min_closed": True}}, "non-negative integer"),
                              ({"settings": {"max_days": 1}}, "cannot exceed")):
            with self.subTest(update=update):
                path = self.json_file("modified.json", self.subject | update)
                with self.assertRaisesRegex(CMA.BadInput, match):
                    CMA.load_subject(path)

    def test_price_date_age_boundaries_and_history(self):
        as_of = dt.date.fromisoformat(self.subject["as_of"])
        def price_date(age):
            return (as_of - dt.timedelta(days=age)).isoformat()
        evidence = self.prepare([
            sale("D101", PurchaseContractDate=price_date(180), ListingContractDate=None),
            sale("D102", PurchaseContractDate=price_date(181), ListingContractDate=None),
            sale("D103", PurchaseContractDate=price_date(365), ListingContractDate=None),
            sale("D104", PurchaseContractDate=price_date(366), ListingContractDate=None),
            sale("D105", PurchaseContractDate=None),
            sale("D106", PurchaseContractDate="2041-07-03"),
            sale("D107", UnparsedAddress="16 Wispfern Ln #2, Sampleton 00001", UnitNumber=None,
                 PurchaseContractDate=price_date(366), ListingContractDate=None),
            sale("D108", UnparsedAddress="16 Wispfern Lane", UnitNumber="3"),
            failed("D109", ListingContractDate=price_date(366), OffMarketDate=None),
            failed("D110", ListingContractDate=price_date(365), OffMarketDate=None),
        ])
        self.assert_groups(evidence, closed=["D101", "D102", "D103", "D105", "D108"], older=["D104", "D109"],
                           needs_check=["D106"], subject_history=["D107"], failed=["D110"])
        closed = evidence["groups"]["closed"]
        self.assertEqual([row["tier"] for row in closed], ["recent", "past_year", "past_year", "recent", "recent"])
        self.assertEqual(closed[3]["priced_on"], "2041-07-02")
        self.assertIn("price_date_estimated", closed[3]["flags"])
        self.assertIn("same_building", closed[4]["flags"])

    def test_future_event_fields_and_invalid_date(self):
        rows = [listing(f"D10{i}", **{field: "2041-07-11"}) for i, field in enumerate(
                ("ListingContractDate", "OffMarketDate", "PurchaseContractDate", "CloseDate"))]
        rows.append(listing("D105", ListingContractDate="2041-02-30"))
        evidence = self.prepare(rows)
        self.assertEqual(len(evidence["groups"]["needs_check"]), 5)
        self.assertEqual(evidence["groups"]["needs_check"][0]["reasons"], ["event_after_as_of"])
        self.assertIn("valid date", evidence["groups"]["needs_check"][-1]["problems"][0]["reason"])

    def test_layout_and_type_gates(self):
        rows = [
            listing("D101", PropertySubType="Single Family Detached"),
            listing("D102", PropertySubType="Condex", LivingArea=1250, BathroomsTotalDecimal=3, BelowGradeFinishedArea=40),
            listing("D103", PropertySubType="Undocumented", LivingArea=None),
            listing("D104", BedroomsTotal=3), listing("D105", BathroomsTotalDecimal=3.5),
            listing("D106", LivingArea=1366), listing("D107", LivingArea=1365),
            listing("D108", LivingArea=892.5), listing("D109", PropertySubType="Multi-Family"),
            listing("D110", PropertySubType="Attached", BathroomsTotalDecimal=1.5),
        ]
        evidence = self.prepare(rows)
        self.assert_groups(evidence, other_type=["D101", "D109"], other_layout=["D104", "D105", "D106"],
                           active=["D102", "D103", "D107", "D108", "D110"])
        self.assertEqual(evidence["groups"]["other_layout"][2]["reasons"], ["size_differs"])
        flags = {row["listing_id"]: set(row["flags"]) for row in evidence["groups"]["active"]}
        self.assertEqual(flags["D102"], {"type_difference", "bath_difference", "size_difference", "below_grade_space"})
        self.assertEqual(flags["D103"], {"property_type_unknown", "size_unknown"})
        self.assertEqual(flags["D107"], {"size_difference"})
        self.assertEqual(flags["D108"], set())
        self.assertEqual(flags["D110"], {"type_difference", "bath_difference"})

    def test_detached_lot_and_beds(self):
        self.subject.update(property_type="Single Family", lot_sqft=4000)
        rows = [listing(f"D10{i}", PropertySubType="Single Family", BedroomsTotal=beds, LotSizeSquareFeet=lot)
                for i, (beds, lot) in enumerate(((3, 6000), (2, 6001), (2, 1999), (4, 4000), (1, 2000)))]
        evidence = self.prepare(rows)
        flags = {row["listing_id"]: row["flags"] for row in evidence["groups"]["active"]}
        self.assertEqual(flags, {"D100": ["bed_difference"], "D101": ["lot_difference"],
                                 "D102": ["lot_difference"], "D104": ["bed_difference"]})
        self.assert_groups(evidence, other_layout=["D103"])

    def test_fee_periods_and_unknown(self):
        periods = ("Monthly", "Quarterly", "Semi-Annually", "Annually", "Bi-Monthly", None, "Unclear")
        rows = [listing(f"D10{i}", AssociationFee=1200, AssociationFeeFrequency=period)
                for i, period in enumerate(periods)]
        rows.append(listing("D107", AssociationFee=0))
        active = self.prepare(rows)["groups"]["active"]
        self.assertEqual([row["fee_monthly"] for row in active], [1200, 400, 200, 100, 600, 1200, 1200, 0])
        self.assertEqual([row["listing_id"] for row in active if "fee_period_unknown" in row["flags"]], ["D105", "D106"])

    def test_restrictions_use_word_boundaries_and_newness_uses_event_year(self):
        text = ("deed restriction", "DEED-RESTRICTED", "affordable housing", "affordable unit",
                "affordable program", "income limit", "income-restricted", "Income Eligible", "55+ community",
                "55 or older", "age restricted", "short sale", "foreclosure", "bank-owned", "REO", "auction",
                "estate sale", "not arm’s length", "family sale", "moreover, 155+ affordable fixtures",
                "unaffordable housing", "auctioneer", "bank ownership", "a foreclosureproof claim")
        rows = [sale(f"D{100+i}", PublicRemarks=remark) for i, remark in enumerate(text)]
        evidence = self.prepare(rows)
        tagged = [row["listing_id"] for row in evidence["groups"]["closed"] if "restricted_sale" in row["flags"]]
        self.assertEqual(tagged, [f"D{100+i}" for i in range(19)])
        self.subject["settings"]["min_closed"] = 6
        self.assertEqual(self.prepare(rows)["thin"], ["closed"])
        self.subject["settings"]["min_closed"] = 5
        self.assertEqual(self.prepare(rows)["thin"], [])
        new_rows = [sale("D201", NewConstructionYN="Y"), sale("D202", YearBuilt=2039, CloseDate="2041-01-20",
                    PurchaseContractDate="2040-12-28", ListingContractDate="2040-12-05"),
                    sale("D203", YearBuilt=2039)]
        self.assertEqual([row["listing_id"] for row in self.prepare(new_rows)["groups"]["closed"]
                          if "new_construction" in row["flags"]], ["D201", "D202"])
        self.subject["year_built"] = 2040
        self.assertFalse(any("new_construction" in row["flags"] for row in self.prepare(new_rows)["groups"]["closed"]))

    def test_same_id_updated_and_unreadable_versions(self):
        evidence = self.prepare([
            listing("D101", ListPrice=722000, ModificationTimestamp="6/20/2041 3:03 PM"),
            listing("D101", ListPrice=718000, ModificationTimestamp="2041-06-20T22:00:00+01:00"),
            listing("D102"), sale("D102", ClosePrice="bad"), listing("D103"), sale("D103"),
        ])
        self.assert_groups(evidence, closed=["D103"], active=["D101"],
                           duplicate=["D101", "D103"], needs_check=["D102", "D102"])
        self.assertEqual(evidence["groups"]["active"][0]["price_asked"], 718000)
        self.assertEqual([row["reasons"][0] for row in evidence["groups"]["needs_check"]],
                         ["another_row_for_this_listing_is_unreadable", "invalid_row"])

    def test_generated_ids_stable_and_collision_safe(self):
        rows = [sale(None, ListPrice=691000), sale(None, ListPrice=687000),
                sale(None, CloseDate="2041-07-03"), listing(None, ListingContractDate=None),
                listing(None, ListingContractDate=None, ListPrice=720000)]
        def refs(records):
            evidence = self.prepare(records)
            return {row["listing_id"]: (row["price_asked"], row["closed"])
                    for group in evidence["groups"].values() for row in group}
        self.assertEqual(refs(rows), refs(list(reversed(rows))))
        self.assertEqual(len(refs(rows)), len(rows))
        self.assertTrue(all(reference.startswith("row-") for reference in refs(rows)))

    def test_address_and_unit_identity(self):
        self.subject["address"] += ", Sampleton 00001"
        evidence = self.prepare([
            sale("D101", UnparsedAddress="16 Wispfern Ln, Apt.2, Sampleton 00001", UnitNumber=None,
                 PostalCode="1"),
            sale("D102", UnparsedAddress="16 Wispfern Lane #4, Sampleton 00001", UnitNumber=None),
            sale("D103", UnparsedAddress="16 Wispfern Ln, Sampleton 00001", UnitNumber=None),
            sale("D104", UnparsedAddress="16 Wispfern Lane", PostalCode=None),
            sale("D105", UnparsedAddress="16 Wispfern Lane", PostalCode="00002"),
            sale("D106", UnparsedAddress="16 Wispfern Lane", City="Elsewhere"),
            sale("D107", UnparsedAddress="31 Wisplet Lane", UnitNumber=None, PostalCode=None),
            sale("D108", UnparsedAddress="31 Wisplet Lane", UnitNumber="1", PostalCode="00001"),
            sale("D109", UnparsedAddress="31 Wisplet Lane", UnitNumber="1", PostalCode="00002"),
        ])
        self.assert_groups(evidence, subject_history=["D101"], closed=["D102", "D105", "D106", "D108", "D109"],
                           needs_check=["D103", "D104", "D107"])
        self.assertIn("same_building", evidence["groups"]["closed"][0]["flags"])
        self.assertIn("unit_unknown", evidence["groups"]["needs_check"][0]["flags"])
        self.assertEqual(evidence["groups"]["subject_history"][0]["zip"], "00001")

    def test_detached_house_without_a_unit_is_one_home(self):
        house = {"UnparsedAddress": "8 Quillmarsh Road", "UnitNumber": None, "LivingArea": 2400,
                 "BedroomsTotal": 4, "LotSizeSquareFeet": 9000, "PropertySubType": "Single Family Residence"}
        self.subject.update(unit=None, beds=4, sqft=2400, lot_sqft=9000, property_type="Single Family Residence")
        rows = [failed("D301", **house, ListPrice=1200000, ListingContractDate="2041-01-10", OffMarketDate="2041-03-01"),
                sale("D101", **house, ListPrice=1100000, ClosePrice=1090000, ListingContractDate="2041-03-20",
                     PurchaseContractDate="2041-04-10", CloseDate="2041-05-20")]
        evidence = self.prepare(rows)
        self.assert_groups(evidence, closed=["D101"], failed=["D301"])
        sold = evidence["groups"]["closed"][0]
        self.assertEqual((sold["flags"], sold["run_first_ask"], sold["market_days"]), (["relisted"], 1200000, 71))
        self.assertIn("later_sold_for_less", evidence["groups"]["failed"][0]["flags"])
        rows[0]["PropertySubType"] = "Condominium"
        evidence = self.prepare(rows)
        self.assertIn("unit_unknown", evidence["groups"]["closed"][0]["flags"])

    def test_same_sale_and_same_active_unit_are_deduplicated(self):
        address = "5 Wovenbell Court"
        evidence = self.prepare([
            sale("D101", UnparsedAddress=address, PurchaseContractDate=None),
            sale("D102", UnparsedAddress=address),
            sale("D103", UnparsedAddress=address, CloseDate="2041-07-03"),
            sale("D104", UnparsedAddress=address, BedroomsTotal=3),
            listing("D201", UnparsedAddress="6 Wovenbell Court", ListPrice=695000),
            listing("D202", UnparsedAddress="6 Wovenbell Ct", ListPrice=680000),
        ])
        self.assert_groups(evidence, closed=["D101", "D103"], active=["D202"],
                           duplicate=["D102", "D201"], other_layout=["D104"])
        self.assertEqual(evidence["groups"]["closed"][0]["priced_on"], "2041-06-26")

    def test_rows_for_one_sale_keep_every_known_fact(self):
        plain, full = sale("D101"), sale("D101", ConcessionsAmount=7000, PublicRemarks="Income restrictions apply.")
        for rows in ([plain, full], [full, plain], [plain, full | {"ListingId": "D102"}]):
            kept = self.prepare([row | {"UnparsedAddress": "5 Wovenbell Court"} for row in rows])["groups"]["closed"]
            self.assertEqual([(row["net_price"], "restricted_sale" in row["flags"]) for row in kept], [(673000, True)])
        address = {"UnparsedAddress": "5 Wovenbell Court", "ListingContractDate": None, "CloseDate": "2040-08-10"}
        evidence = self.prepare([sale("D101", PurchaseContractDate="2040-07-09", **address),
                                 sale("D102", PurchaseContractDate=None, **address)])
        self.assert_groups(evidence, older=["D101"], duplicate=["D102"], closed=[])
        revised = self.prepare([sale("D101", ModificationTimestamp="2041-07-03"),
                                sale("D101", ModificationTimestamp="2041-07-05", CloseDate="2041-07-01", ClosePrice=650000)])
        self.assertEqual(revised["groups"]["closed"][0]["net_price"], 650000)

    def in_two_files(self, first, second):
        """Group sizes and prices must not depend on which file comes first."""
        seen = []
        for number, rows in enumerate(([first, second], [second, first])):
            files = [self.json_file(f"{number}-{i}.json", [row]) for i, row in enumerate(rows)]
            groups = CMA.prepare(self.json_file("subject.json", self.subject), files)["groups"]
            seen.append({group: sorted((row["listing_id"], row.get("net_price"), row["reasons"][0]) for row in rows)
                         for group, rows in groups.items() if rows})
        self.assertEqual(seen[0], seen[1])
        return seen[0]

    def test_versions_of_one_listing(self):
        old, new = {"ModificationTimestamp": "2041-07-03"}, {"ModificationTimestamp": "2041-07-05"}
        groups = self.in_two_files(sale("D101"), sale("D101", ClosePrice=650000))
        self.assertEqual({row[2] for row in groups["needs_check"]}, {"versions_of_this_sale_disagree"})
        revised = self.prepare([sale("D101", **old), sale("D101", ClosePrice=650000, CloseDate="2041-07-01", **new), listing("D101")])
        self.assertEqual(revised["groups"]["closed"][0]["net_price"], 650000)
        for credit, net in ((3000, 677000), (0, 680000), (None, 673000)):
            groups = self.in_two_files(sale("D101", ConcessionsAmount=7000, **old), sale("D101", ConcessionsAmount=credit, **new))
            self.assertEqual(groups["closed"], [("D101", net, "comparable_sale")])
        home = {"UnparsedAddress": "16 Wispfern Lane"}
        groups = self.in_two_files(sale("D101", UnitNumber="2", **home), sale("D101", UnitNumber="4", ConcessionsAmount=7000, **home))
        self.assertEqual([row[2] for row in groups["needs_check"]], ["same_listing_id_for_different_homes"] * 2)
        dates = {"ListingContractDate": "2040-06-15"}
        evidence = self.prepare([
            listing("D101", MlsStatus="Pending", PurchaseContractDate="2040-07-09", ModificationTimestamp="2040-07-10", **dates),
            sale("D101", PurchaseContractDate=None, CloseDate="2040-08-10", ModificationTimestamp="2040-08-11", **dates)])
        self.assert_groups(evidence, older=["D101"], closed=[])

    def test_unit_numbers_that_disagree_never_reach_the_value(self):
        for street, address, unit in (("16 Wispfern Lane", "16 Wispfern Lane #2", "12"), ("5 Wovenbell Court", "5 Wovenbell Court #2", "102")):
            evidence = self.prepare([sale("D101", UnparsedAddress=address, UnitNumber=unit, ConcessionsAmount=7000),
                                     sale("D102", UnparsedAddress=street, UnitNumber=unit)])
            self.assert_groups(evidence, needs_check=["D101"], closed=["D102"])
            self.assertEqual(evidence["groups"]["closed"][0]["net_price"], 680000)
        for first, second in (("1-24", "24"), ("61 G", "G"), ("4-1", "1"), ("Unit 02", "2")):
            self.assertTrue(CMA.same_unit(first, second, "6 Wovenbell Court"))
        for first, second in (("12", "2"), ("102", "2"), ("1-24", "4"), ("2A", "A")):
            self.assertFalse(CMA.same_unit(first, second, "6 Wovenbell Court"))
        evidence = self.prepare([sale("D101", UnparsedAddress="24 Wovenbell Court #4", UnitNumber="24-4"),
                                 sale("D102", UnparsedAddress="24 Wovenbell Court", UnitNumber="4")])
        self.assert_groups(evidence, closed=["D101"], duplicate=["D102"], needs_check=[])

    def test_one_house_with_and_without_a_unit(self):
        self.subject.update(property_type="Detached", unit=None)
        for address, group in (("16 Wispfern Lane", "subject_history"), ("5 Wovenbell Court", "closed")):
            house = {"PropertySubType": "Detached", "UnparsedAddress": address}
            evidence = self.prepare([sale("D101", UnitNumber=None, **house), sale("D102", UnitNumber="1", **house)])
            self.assertEqual(ids(evidence, "closed") + ids(evidence, "subject_history") + ids(evidence, "duplicate"), ["D101", "D102"]
                             if group == "closed" else ids(evidence, "subject_history") + ids(evidence, "duplicate"))
            self.assertIn("D101", ids(evidence, group))

    def test_missing_zip_does_not_make_a_second_home(self):
        address = sale("D101")["UnparsedAddress"]
        evidence = self.prepare([sale("D101"), sale("D102", UnparsedAddress=address, PostalCode=None, CloseDate="2041-07-03"),
                                 sale("D103"), sale("D104")])
        decision = decision_using("D101", "D102", "D103", "D104")
        self.assertIn("same_home_twice_in_basis", codes(CMA.validate_decision(evidence, decision)[1]))

    def test_pending_listing_that_was_taken_down(self):
        pending = listing("D200", MlsStatus="Pending", PurchaseContractDate="2041-06-24")
        evidence = self.prepare([pending, pending | {"ListingId": "D201", "MlsStatus": "Withdrawn", "OffMarketDate": "2041-06-29"}])
        self.assert_groups(evidence, superseded=["D200"], failed=["D201"], pending=[])
        evidence = self.prepare([pending, failed("D201", UnparsedAddress=pending["UnparsedAddress"],
                                                 ListingContractDate="2041-05-01", OffMarketDate="2041-06-10")])
        self.assert_groups(evidence, pending=["D200"], failed=["D201"])

    def test_refused_price_must_have_been_tried(self):
        gone = failed("D201", ListPrice=750000, ListingContractDate=None, OffMarketDate="2041-06-10")

        def problems(rows, price, **entry):
            decision = decision_using("D101")
            decision["comps"].append({"id": "D201", "adjustments": [], **entry})
            decision["refused"] = {"price": price, "basis": ["D201"], "why": "Example."}
            return codes(CMA.validate_decision(self.prepare(rows), decision)[1])

        self.assertEqual(problems([sale("D101"), gone], 750000), set())
        self.assertEqual(problems([sale("D101"), gone], 950000), {"refused_price_was_not_asked_for_these_homes"})
        self.assertEqual(problems([sale("D101"), gone], 760000, adjustments=[{"reason": "Parking.", "amount": 10000}]), set())
        sold = sale("D202", UnparsedAddress=gone["UnparsedAddress"], ListPrice=750000, ClosePrice=750000)
        self.assertEqual(problems([sale("D101"), gone, sold], 750000), {"a_buyer_paid_the_refused_price"})
        limited = gone | {"PublicRemarks": "Deed restricted."}
        self.assertEqual(problems([sale("D101"), limited], 750000), {"basis_flag_requires_use_anyway"})
        self.assertEqual(problems([sale("D101"), limited], 750000, use_anyway="Example."), set())

    def test_seller_credit_cannot_be_taken_off_twice(self):
        evidence = self.prepare([sale("D101", ConcessionsAmount=10000)])
        for reasons, blocked in ((["Seller credit", "Closing cost help"], True), (["卖家补贴"], True), (["Older roof."], False)):
            decision = decision_using("D101")
            decision["comps"][0]["adjustments"] = [{"reason": reason, "amount": -5000} for reason in reasons]
            decision["value"].update(low=600000, likely=660000, high=720000)
            self.assertEqual("concession_already_deducted" in codes(CMA.validate_decision(evidence, decision)[1]), blocked)

    def test_restriction_wording(self):
        for text, expected in (
                ("Lovely single family sale with attached garage.", False), ("Not a short sale.", False),
                ("No income restrictions.", False), ("No income or age restrictions.", False), ("Best real estate sale.", False),
                ("Sale between family members.", True), ("This is a related-party transaction.", True),
                ("Must be 62 or older.", True), ("Non arms-length.", True), ("Not to be missed, foreclosure.", True),
                ("Do not miss this estate sale.", True), ("Not a short sale. Deed restricted.", True)):
            self.assertIs(CMA.restricted(text), expected, text)

    def test_narrowest_range_uses_the_nearest_step(self):
        for price, low, high, fits in ((660000, 645000, 675000, False), (660000, 640000, 680000, True),
                                       (2000000, 1940000, 2050000, True), (2000000, 1950000, 2050000, False)):
            evidence = self.prepare([sale(f"D10{i}", ClosePrice=price) for i in range(1, 5)])
            decision = decision_using("D101", "D102", "D103", "D104")
            decision["value"].update(low=low, likely=price, high=high)
            self.assertEqual("range_too_narrow" not in codes(CMA.validate_decision(evidence, decision)[1]), fits, price)

    def test_open_records_after_an_agreement_and_date_order(self):
        house = {"UnparsedAddress": "5 Wovenbell Court"}
        agreed = {"MlsStatus": "Pending", "PurchaseContractDate": "2041-06-26"}
        evidence = self.prepare([listing("D101", ListingContractDate="2041-05-01", **house), listing("D102", **agreed, **house)])
        self.assert_groups(evidence, superseded=["D101"], pending=["D102"])
        self.assertEqual(evidence["groups"]["pending"][0]["market_days"], 56)
        evidence = self.prepare([listing("D101", **agreed, **house), sale("D102", **house)])
        self.assert_groups(evidence, superseded=["D101"], closed=["D102"], pending=[])
        evidence = self.prepare([listing("D101", ListingContractDate="2041-05-01", ListPrice=650000, **house),
                                 listing("D102", ListPrice=700000, **house)])
        self.assert_groups(evidence, active=["D102"], duplicate=["D101"])
        evidence = self.prepare([sale("D101", PurchaseContractDate="2040-10-01")])
        self.assertEqual(evidence["groups"]["needs_check"][0]["reasons"], ["event_before_listed"])

    def test_subject_unit_spelling_and_sold_price_column(self):
        home = {"UnparsedAddress": "16 Wispfern Lane Unit 2"}
        evidence = self.prepare([sale("D101", UnitNumber="02", **home), sale("D102", UnitNumber="4", **home)])
        self.assert_groups(evidence, subject_history=["D101"], needs_check=["D102"], closed=[])
        mapping = self.json_file("mapping.json", {"columns": {"price_sold": "ListPrice"}})
        with self.assertRaisesRegex(CMA.BadInput, "asking price"):
            CMA.prepare(self.json_file("subject.json", self.subject), [self.json_file("listings.json", [sale("D101")])], mapping)

    def test_decisions_that_must_not_pass(self):
        def problems(evidence, decision):
            return codes(CMA.validate_decision(evidence, decision)[1])

        rows = [sale(f"D10{i}", UnparsedAddress="8 Quillmarsh Road", UnitNumber=None, CloseDate=f"2041-07-0{i}",
                     PropertySubType=kind) for i, kind in ((1, "Single Family Residence"), (2, "Condominium"))]
        self.subject["property_type"] = "Townhouse"
        twice = self.prepare([row | {"PropertySubType": "Townhouse"} for row in rows])
        self.assertIn("same_home_twice_in_basis", problems(twice, decision_using("D101", "D102")))
        self.subject["property_type"] = "Condominium"

        evidence = self.prepare([sale("D101", ConcessionsAmount=7000),
                                 sale("D102", ListPrice=740000, OriginalListPrice=750000, ClosePrice=760000)])
        decision = decision_using("D101")
        decision["comps"][0]["adjustments"] = [{"reason": "Older roof.", "amount": -7000}]
        decision["comps"].append({"id": "D102", "adjustments": []})
        decision["refused"] = {"price": 750000, "basis": ["D102"], "why": "Cut."}
        decision["what_if"] = [{"case": "Example.", "change": [-750000, -700000], "why": "Example."}]
        self.assertLessEqual({"a_buyer_paid_the_refused_price", "resulting_value_must_be_positive"}, problems(evidence, decision))
        self.assertIn("adjustment_equals_concession_already_deducted", codes(CMA.validate_decision(evidence, decision)[2]))

        cheap = self.prepare([sale(f"D10{i}", ClosePrice=160000) for i in range(1, 5)])
        decision = decision_using("D101", "D102", "D103", "D104")
        decision["value"].update(low=160000, likely=160000, high=160000)
        self.assertIn("range_too_narrow", problems(cheap, decision))
        decision["value"].update(low=155000, high=165000)
        self.assertEqual(problems(cheap, decision), set())

    def test_market_runs_gap_overlap_sale_reset_and_no_listed_date(self):
        base = dt.date(2041, 1, 5)
        def date(days):
            return (base + dt.timedelta(days=days)).isoformat()
        rows = []
        for i, gap in enumerate((59, 60, -4)):
            address = f"{i+1} Whistleheath Road"
            rows.extend([
                failed(f"D1{i}1", UnparsedAddress=address, ListingContractDate=date(0), OffMarketDate=date(20),
                       ListPrice=710000, OriginalListPrice=720000),
                listing(f"D1{i}2", UnparsedAddress=address, ListingContractDate=date(20 + gap), ListPrice=705000,
                        MlsStatus="Pending" if gap < 0 else "Active"),
            ])
        rows.extend([
            sale("D201", UnparsedAddress="7 Whistleheath Road", ListingContractDate=date(0),
                 PurchaseContractDate=date(10), CloseDate=date(35)),
            listing("D202", UnparsedAddress="7 Whistleheath Road", ListingContractDate=date(36), ListPrice=730000),
            listing("D301", ListingContractDate=None, OriginalListPrice=700000),
        ])
        evidence = self.prepare(rows)
        active = {row["listing_id"]: row for row in evidence["groups"]["active"]}
        today = (dt.date.fromisoformat(self.subject["as_of"]) - base).days
        self.assertEqual(active["D102"]["market_days"], 20 + today - 79)
        self.assertEqual(active["D102"]["run_first_ask"], 720000)
        self.assertEqual(active["D102"]["price_cut"], 15000)
        self.assertIn("relisted", active["D102"]["flags"])
        self.assertEqual(active["D112"]["market_days"], today - 80)
        self.assertNotIn("relisted", active["D112"]["flags"])
        self.assertEqual(evidence["groups"]["pending"][0]["market_days"], today)
        self.assertEqual(active["D202"]["market_days"], today - 36)
        self.assertNotIn("relisted", active["D202"]["flags"])
        self.assertIsNone(active["D301"]["market_days"])
        self.assertEqual(active["D301"]["price_cut"], 10000)

    def test_listing_end_fallback_and_stale_boundary(self):
        evidence = self.prepare([
            sale("D101", PurchaseContractDate=None, OffMarketDate="2041-06-24"),
            sale("D102", PurchaseContractDate=None),
            listing("D103", MlsStatus="Pending", PurchaseContractDate="2041-06-19", OffMarketDate="2041-06-21"),
            listing("D104", MlsStatus="Pending", OffMarketDate="2041-06-21"),
            listing("D105", MlsStatus="Pending"),
            failed("D106", OffMarketDate=None),
            listing("D107", ListingContractDate="2041-05-26"),
            listing("D108", ListingContractDate="2041-05-27"),
        ])
        self.assertEqual([row["market_days"] for row in evidence["groups"]["closed"]], [9, 17])
        self.assertEqual([row["market_days"] for row in evidence["groups"]["pending"]], [4, 6, 25])
        self.assertIsNone(evidence["groups"]["failed"][0]["market_days"])
        self.assertEqual([row["market_days"] for row in evidence["groups"]["active"]], [45, 44])
        self.assertIn("stale", evidence["groups"]["active"][0]["flags"])
        self.assertNotIn("stale", evidence["groups"]["active"][1]["flags"])

    def test_failed_outcomes_and_active_supersession(self):
        rows = []
        for i, future in enumerate((
            sale("D210", ClosePrice=700000, ConcessionsAmount=10000),
            sale("D211", ClosePrice=700000, ConcessionsAmount=10001),
            listing("D212", ListPrice=690000, ListingContractDate="2041-07-01"),
            listing("D213", ListPrice=689999, ListingContractDate="2041-07-01"),
            listing("D214", MlsStatus="Pending", PurchaseContractDate="2041-06-25"),
        )):
            address = f"{i+1} Wovenreed Court"
            rows.extend((failed(f"D20{i}", UnparsedAddress=address, OffMarketDate="2041-06-20"),
                         future | {"UnparsedAddress": address}))
        rows.extend([
            failed("D301", UnparsedAddress="1 Twillnova Lane", ListPrice=700000, PublicRemarks="Hidden"),
            failed("D302", UnparsedAddress="1 Twillnova Lane", ListPrice=690000),
            listing("D401", UnparsedAddress="2 Twillnova Lane", ListingContractDate="2041-04-01"),
            sale("D402", UnparsedAddress="2 Twillnova Lane"),
            listing("D403", UnparsedAddress="3 Twillnova Lane", ListingContractDate=None),
            sale("D404", UnparsedAddress="3 Twillnova Lane"),
            listing("D405", UnparsedAddress="4 Twillnova Lane"),
            failed("D406", UnparsedAddress="4 Twillnova Lane", OffMarketDate="2041-07-11"),
        ])
        evidence = self.prepare(rows)
        self.assert_groups(evidence, failed=["D201", "D203", "D204", "D302"], active=["D212", "D213", "D405"],
                           superseded=["D200", "D202", "D401"], duplicate=["D301"], needs_check=["D403", "D406"])
        failed_rows = evidence["groups"]["failed"]
        self.assertIn("later_sold_for_less", failed_rows[0]["flags"])
        self.assertIn("relisted_for_less", failed_rows[1]["flags"])
        self.assertNotIn("later_sold_for_less", failed_rows[2]["flags"])
        self.assertEqual(evidence["groups"]["duplicate"][0]["reasons"], ["same_home_failed_more_than_once"])
        self.assertIsNone(evidence["groups"]["duplicate"][0]["remarks"])

    def test_time_adjustment_applies_to_net_on_closed_only(self):
        self.assertEqual(CMA.time_adjustment(670000, 0.5, 61), 6500)
        self.assertEqual(CMA.time_adjustment(670000, -0.5, 61), -6500)
        self.assertEqual(CMA.time_adjustment(304375, 0.25, 10), 500)
        self.assertEqual(CMA.time_adjustment(304375, -0.25, 10), -500)
        evidence = self.prepare([sale("D101", ListingContractDate="2041-05-01", PurchaseContractDate="2041-05-10", ConcessionsAmount=10000),
                                 listing("D201"), listing("D211", MlsStatus="Pending")])
        decision = decision_using("D101")
        decision["comps"][0]["adjustments"] = [{"reason": "Garage difference.", "amount": 3500}]
        decision["comps"].extend([{"id": "D201", "adjustments": []}, {"id": "D211", "adjustments": []}])
        decision["market_change"] = {"monthly_percent": 0.5, "source": "Fictional paired sales."}
        comps, problems, _ = CMA.validate_decision(evidence, decision)
        self.assertFalse(problems)
        self.assertEqual((comps["D101"]["time_amount"], comps["D101"]["adjusted"]), (6500, 680000))
        self.assertEqual((comps["D201"]["time_amount"], comps["D201"]["adjusted"]), (None, 690000))
        self.assertIsNone(comps["D211"]["time_amount"])

    def test_support_boundaries_and_leave_one_out(self):
        def support(prices, recent, largest):
            return CMA.support_for([{"adjusted": price, "record": {"tier": "recent" if i < recent else "past_year"},
                                     "adjustment_share": largest if i == 0 else 0}
                                    for i, price in enumerate(prices)])
        self.assertEqual(support([576000, 600000, 600000, 624000], 4, .10)["level"], "good")
        self.assertEqual(support([576000, 600000, 600000, 624001], 4, .10)["level"], "fair")
        self.assertEqual(support([576000, 600000, 600000, 624000], 3, .10)["level"], "fair")
        self.assertEqual(support([576000, 600000, 600000, 624000], 4, .10001)["level"], "fair")
        self.assertEqual(support([555000, 600000, 645000], 3, .20)["level"], "fair")
        self.assertEqual(support([554999, 600000, 645000], 3, .20)["level"], "thin")
        self.assertEqual(support([555000, 600000, 645000], 3, .20001)["level"], "thin")
        self.assertEqual(support([600000, 630000], 2, 0)["leave_one_out"], None)
        self.assertEqual(support([590000, 610000, 650000, 670000], 4, 0)["leave_one_out"], (610000, 650000))

    def test_realistic_price_grid_always_reaches_a_range(self):
        def accepted(values, support):
            problems = []
            if any(value % CMA.price_step(value) for value in values):
                return False
            CMA.check_value_numbers(dict(zip(("low", "likely", "high"), values)), support,
                                    lambda path, code, **fields: problems.append(code), lambda *a, **kw: None)
            return not problems

        centers = (680000, 686321, 989999, 1000123, 1998710, 2000037, 2450725)
        for count in range(1, 7):
            for center in centers:
                for spacing in (0, 700, 18000, 48000):
                    prices = [center + (2 * i - count + 1) * spacing for i in range(count)]
                    basis = [{"adjusted": price, "record": {"tier": "recent"}, "adjustment_share": 0}
                             for price in prices]
                    support = CMA.support_for(basis)
                    candidates = [price for price in range(max(5000, center - center // 4) // 5000 * 5000,
                                                           center + center // 4, 5000)
                                  if price % (5000 if price < 1000000 else 10000 if price <= 2000000 else 25000) == 0]
                    middle = sorted(candidates, key=lambda price: abs(price - center))[:8]
                    distance = center * support["half_percent"] / 100
                    found = False
                    for likely in middle:
                        lows = sorted((p for p in candidates if p <= likely), key=lambda p: abs(p - (likely - distance)))[:4]
                        highs = sorted((p for p in candidates if p >= likely), key=lambda p: abs(p - (likely + distance)))[:4]
                        if any(accepted((lo, likely, hi), support) for lo in lows for hi in highs):
                            found = True
                            break
                    with self.subTest(count=count, center=center, spacing=spacing):
                        self.assertTrue(found)
        self.assertEqual([CMA.price_step(p) for p in (999999, 1000000, 2000000, 2000001)],
                         [5000, 10000, 10000, 25000])

    def test_value_numeric_blockers_and_rounding_exception(self):
        evidence = self.prepare([sale("D101", ClosePrice=670000), sale("D102"), sale("D103", ClosePrice=690000)])
        decision = decision_using("D101", "D102", "D103")
        for values, expected in (
            ({"low": 680000, "high": 670000}, {"value_range_out_of_order", "range_too_narrow"}),
            ({"likely": 680001.25}, {"false_precision"}),
            ({"likely": 695000}, {"likely_outside_adjusted_basis"}),
            ({"low": 640000, "high": 720000}, {"low_below_supported_range", "high_above_supported_range"}),
            ({"low": 655000, "high": 705000}, {"range_too_narrow"}),
        ):
            trial = copy.deepcopy(decision)
            trial["value"].update(values)
            with self.subTest(values=values):
                self.assertTrue(expected <= codes(CMA.validate_decision(evidence, trial)[1]))
        one_sale = self.prepare([sale("D101", ClosePrice=681200)])
        self.assertFalse(CMA.validate_decision(one_sale, decision_using("D101"))[1])
        trial = decision_using("D101")
        trial["value"]["likely"] = 685000
        self.assertIn("likely_outside_adjusted_basis", codes(CMA.validate_decision(one_sale, trial)[1]))

    def test_decision_structural_validation_collects_problems(self):
        evidence = self.prepare([sale("D101"), sale("D102", BedroomsTotal=1), listing("D201")])
        decision = {
            "broker_reviewed": 1, "market_change": {"monthly_percent": True, "source": " "},
            "comps": [0, {"id": [], "condition": "E", "note": True, "adjustments": {}},
                      {"id": "D201", "adjustments": [False, {"reason": "", "amount": float("inf")}]},
                      {"id": "D201", "adjustments": []}, {"id": "D102", "adjustments": []}],
            "value": {"low": False, "likely": "680000", "high": float("inf"),
                      "basis": ["D201", "D201", "D101", "D102", "D303"], "why": ""},
            "refused": {}, "what_if": [0, {"case": "", "change": [1], "why": " "},
                                     {"case": "Example", "change": [True, 2], "why": "Example"},
                                     {"case": "Example", "change": [1, -2], "why": "Example"}],
            "caveats": [False], "questions": "question",
        }
        expected = {"expected_boolean", "market_change_requires_source", "monthly_percent_must_be_finite",
                    "expected_object", "unknown_id", "invalid_condition", "expected_text", "expected_list",
                    "adjustment_requires_reason", "adjustment_must_be_finite", "duplicate_id",
                    "price_must_be_positive_and_finite", "asking_price_in_value_basis", "basis_not_in_comps",
                    "basis_group_not_allowed", "why_required", "fewer_than_three_sales_requires_caveat",
                    "expected_nonempty_list", "failed_stale_or_price_cut_basis_required", "case_required",
                    "requires_two_endpoints", "change_must_be_finite", "range_low_above_high", "expected_list_of_text"}
        self.assertEqual(codes(CMA.validate_decision(evidence, decision)[1]), expected)
        self.assertEqual(codes(CMA.validate_decision(evidence, [])[1]), {"expected_object"})
        for field, value, code in (("comps", {}, "expected_list"), ("value", None, "expected_object"),
                                   ("what_if", {}, "expected_list"), ("refused", [], "expected_object_or_null"),
                                   ("market_change", [], "expected_object_or_null")):
            trial = decision_using("D101") | {field: value}
            self.assertIn(code, codes(CMA.validate_decision(evidence, trial)[1]))
        trial = decision_using("D101")
        trial["comps"][0]["adjustments"] = [{"reason": "Example", "amount": -680000}]
        self.assertIn("adjusted_price_must_be_positive_and_finite", codes(CMA.validate_decision(evidence, trial)[1]))

    def test_sale_basis_notes_and_no_evidence_blockers(self):
        evidence = self.prepare([
            sale("D101", PublicRemarks="Age restricted program."),
            sale("D102", PropertySubType="Attached"), sale("D103", NewConstructionYN=True),
            listing("D211", MlsStatus="Pending"), failed("D301", ListPrice=720000),
        ])
        decision = decision_using("D101", "D102", "D103")
        decision["market_change"] = {"monthly_percent": -2.0001, "source": "Example."}
        decision["refused"] = {"price": 715000, "basis": ["D101"], "why": "Example."}
        evidence["subject"]["seen_in_person"] = False
        _, problems, _ = CMA.validate_decision(evidence, decision)
        self.assertEqual(codes(problems), {"basis_flag_requires_use_anyway", "monthly_percent_over_2",
                                          "unseen_home_requires_what_if", "refused_price_not_above_value_high",
                                          "failed_stale_or_price_cut_basis_required"})
        self.assertEqual([problem["flags"][0] for problem in problems if "flags" in problem],
                         ["restricted_sale", "type_difference", "new_construction", "restricted_sale"])
        for comp in decision["comps"]:
            comp["use_anyway"] = "Example."
        decision["market_change"] = {"monthly_percent": 0, "source": "Example."}
        decision["refused"] = {"price": 720000, "basis": ["D301"], "why": "Example."}
        decision["comps"].append({"id": "D301", "adjustments": []})
        decision["what_if"] = [{"case": "Walkthrough confirms condition.", "change": [0, 0], "why": "No change."}]
        self.assertFalse(CMA.validate_decision(evidence, decision)[1])
        for ref in ("D211", "D301"):
            trial = decision_using(ref)
            self.assertIn("asking_price_in_value_basis", codes(CMA.validate_decision(evidence, trial)[1]))
        evidence["groups"]["closed"] = []
        self.assertIn("no_closed_evidence", codes(CMA.validate_decision(evidence, decision)[1]))

    def test_all_warnings_and_explanations(self):
        self.subject.update(label="Example subject", as_of="2041-07-10", property_type="Townhouse")
        evidence = self.prepare([
            sale("D101", PropertySubType="Townhouse", PurchaseContractDate=None, ClosePrice=671000,
                 BedroomsTotal=3, BathroomsTotalDecimal=1.5, LivingArea=1250, BelowGradeFinishedArea=30,
                 AssociationFee=400, ConcessionsAmount=1000),
            sale("D102", PropertySubType="Townhouse", PurchaseContractDate=None, ClosePrice=695000),
            sale("D103", PropertySubType="Townhouse", PurchaseContractDate=None, ClosePrice=710000,
                 CloseDate="2040-10-18", ListingContractDate="2040-08-30"),
            sale("D104", PropertySubType="Townhouse"),
            listing("D201", PropertySubType="Townhouse", ListPrice=660000),
            listing("D202", PropertySubType="Townhouse"),
            failed("D301", PropertySubType="Townhouse", ListPrice=700000),
        ])
        with patch.object(CMA.dt, "date", type("FictionalDate", (dt.date,), {
            "today": classmethod(lambda cls: cls(2041, 7, 25)),
        })):
            decision = decision_using("D101", "D102", "D103")
            decision["value"].update(low=635000, likely=670000, high=710000)
            decision["caveats"] = []
            decision["comps"].extend([{"id": "D201", "adjustments": []},
                                      {"id": "D301", "adjustments": [{"reason": "Example", "amount": 80000},
                                                                     {"reason": "Example", "amount": -80000}]}])
            _, _, warnings = CMA.validate_decision(evidence, decision)
            self.assertEqual(codes(warnings), {"individual_adjustment_over_10_percent", "absolute_adjustments_over_20_percent",
                                              "likely_outside_leave_one_out_range", "high_at_or_above_lowest_failed_ask",
                                              "likely_above_lowest_active_ask", "same_building_or_recent_sales_omitted",
                                              "active_records_omitted", "unexplained_basis_flags",
                                              "past_year_basis_without_market_change_or_caveat",
                                              "evidence_older_than_14_days"})
            warnings_for_first = next(w for w in warnings if w["code"] == "unexplained_basis_flags" and w["id"] == "D101")
            self.assertEqual(set(warnings_for_first["flags"]), {"bed_difference", "bath_difference", "size_difference",
                                                                "below_grade_space", "fee_period_unknown",
                                                                "price_date_estimated", "concession"})
            self.assertIn({"code": "active_records_omitted", "count": 1, "ids": ["D202"]}, warnings)
            decision["market_change"] = {"monthly_percent": -1.01, "source": "Example."}
            evidence["subject"]["label"] += " (fictional)"
            evidence["groups"]["closed"][0]["flags"].append("lot_difference")
            evidence["groups"]["closed"][1]["flags"] = []
            decision["comps"][1]["note"] = "Condition checked."
            _, _, warnings = CMA.validate_decision(evidence, decision)
        self.assertIn("monthly_percent_over_1", codes(warnings))
        self.assertNotIn("evidence_older_than_14_days", codes(warnings))
        self.assertNotIn("past_year_basis_without_market_change_or_caveat", codes(warnings))
        first = next(w for w in warnings if w["code"] == "unexplained_basis_flags")
        self.assertIn("lot_difference", first["flags"])
        self.assertNotIn("price_date_estimated", first["flags"])

    def test_cli_exit_codes_no_overwrite_and_force(self):
        evidence = self.json_file("evidence.json", self.prepare([sale("D101")]))
        decision = self.json_file("decision.json", decision_using("D101"))
        output = self.directory / "nested" / "report.html"
        args = ("report", "--evidence", evidence, "--decision", decision, "--out", output)
        self.assertEqual(self.run_cli(*args)[0], 0)
        original = output.read_bytes()
        self.assertEqual(self.run_cli(*args)[0], 2)
        self.assertEqual(output.read_bytes(), original)
        broken = decision_using("D101") | {"broker_reviewed": None, "value": None}
        self.json_file("decision.json", broken)
        code, out, err = self.run_cli(*args, "--force")
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(codes(json.loads(out)), {"expected_boolean", "expected_object"})
        self.assertEqual(output.read_bytes(), original)
        missing = self.directory / "unwritten.html"
        self.assertEqual(self.run_cli(*args[:-1], missing)[0], 1)
        self.assertFalse(missing.exists())
        self.json_file("decision.json", decision_using("D101") | {"broker_reviewed": False})
        self.assertEqual(self.run_cli(*args, "--force")[0], 0)
        self.assertNotEqual(output.read_bytes(), original)
        self.assertEqual(self.run_cli("report")[0], 2)

    def test_report_escaping_localization_and_private_fields(self):
        self.subject["label"] = "<label&> (fictional)"
        self.subject["current_ask"] = 760000
        evidence = self.prepare([sale("D101", UnparsedAddress='1 <img src="x"> & Cicadasilk Lane',
                                      PublicRemarks="DO NOT SHOW PRIVATE TEST REMARKS"),
                                 listing("D201", OriginalListPrice=710000),
                                 listing("D211", MlsStatus="Pending"), failed("D301")])
        decision = decision_using("D101")
        decision["broker_reviewed"] = False
        decision["comps"][0]["adjustments"] = [{"amount": 0, "reason": "<reason>"}]
        decision["comps"][0]["note"] = "<note>"
        decision["comps"].extend([{"id": ref, "adjustments": []} for ref in ("D201", "D211", "D301")])
        decision["what_if"] = [{"case": "<script>", "change": [-45000, -30000], "why": "<why>"}]
        decision["caveats"] = ["<b>Caveat</b>"]
        decision["questions"] = ["<b>Question</b>"]
        decision["market_change"] = {"monthly_percent": 0, "source": "<source>"}
        comps, problems, _ = CMA.validate_decision(evidence, decision)
        self.assertFalse(problems)
        for lang in ("en", "zh"):
            with self.subTest(lang=lang):
                report = CMA.render(evidence, decision, comps, lang)
                for html in ("&lt;label&amp;&gt;", "&lt;img src=&quot;x&quot;&gt;", "&lt;script&gt;",
                             "&lt;reason&gt;", "&lt;note&gt;", "&lt;b&gt;Caveat&lt;/b&gt;",
                             "&lt;b&gt;Question&lt;/b&gt;", "&lt;source&gt;"):
                    self.assertIn(html, report)
                for literal in ("<img", "<script", "D101", "D201", "DO NOT SHOW", "listings.json", "MLS"):
                    self.assertNotIn(literal, report)
                for literal in ("Content-Security-Policy", "default-src 'none'", "@media print", "360", "<caption>",
                                "$635,000", "$650,000", "$25,000", "likely-line"):
                    self.assertIn(literal, report)
                self.assertEqual(report.count(CMA.COPY[lang]["asking_note"]), 1)
                self.assertIn(CMA.COPY[lang]["draft"], report)
                self.assertTrue(report.index(CMA.COPY[lang]["what_if"]) < report.index("<svg"))
                if lang == "zh":
                    self.assertNotRegex(report, "[—–]")

    def test_fetch_pagination_filter_limit_and_token_redaction(self):
        self.subject["zips"] = ["00001", "0'002"]
        secret = "fictional-token+for-local-testing"
        with local_server(lambda _path, count: (
            (200, {"value": [{"ListingId": "D101", "PublicRemarks": f"echo {secret}"}],
                   "@odata.nextLink": "Property?page=2"}, {}) if count == 1 else
            (200, {"value": [{"ListingId": "D102"}, {"ListingId": "D103"}]}, {})
        )) as (url, requests):
            result, target = self.fetch(f"{url}/reso/Property", secret, "--max", "2")
        self.assertEqual(result, (0, "", ""))
        result = CMA.read_json(target)
        self.assertTrue(result["truncated"])
        self.assertEqual([row["ListingId"] for row in result["value"]], ["D101", "D102"])
        self.assertEqual(result["value"][0]["PublicRemarks"], "[redacted]")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(requests[0][0]).query)
        since = dt.date(2041, 7, 10) - dt.timedelta(days=540)
        self.assertEqual(query["$filter"], [
            f"PropertyType eq 'Residential' and (PostalCode eq '00001' or PostalCode eq '0''002') "
            f"and BedroomsTotal ge 1 and BedroomsTotal le 3 and ModificationTimestamp ge {since}T00:00:00Z",
        ])
        self.assertEqual(query["$top"], ["200"])
        self.assertEqual(set(query["$select"][0].split(",")), set(CMA.RESO_FIELDS))
        self.assertEqual(requests[1][0], "/reso/Property?page=2")
        self.assertTrue(all(secret not in urllib.parse.unquote(path)
                            and auth == f"Bearer {secret}" for path, auth in requests))
        self.assertNotIn(secret, target.read_text(encoding="utf-8"))

    def test_fetch_drops_fields_one_refusal_at_a_time_and_keeps_newest(self):
        def respond(_path, count):
            if count == 1:
                return 400, {"error": {"message": "Cannot select the following field(s): StreetSuffix,GarageSpaces"}}, {}
            if count == 2:
                return 400, {"error": {"message": "'DaysOnMarket' is not a property of type Property"}}, {}
            return 200, {"value": [{"ListingId": "D101"}]}, {}

        with local_server(respond) as (url, requests):
            result, target = self.fetch(f"{url}/Property")
        self.assertEqual(result, (0, "", ""))
        self.assertEqual(len(requests), 3)
        self.assertEqual(set(CMA.read_json(target)["fields_not_offered"]), {"StreetSuffix", "GarageSpaces", "DaysOnMarket"})
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(requests[-1][0]).query)
        self.assertEqual(query["$orderby"], ["ModificationTimestamp desc"])

    def test_fetch_retries_only_missing_select_fields_and_5xx(self):
        def respond(_path, count):
            if count == 1:
                return 400, {"error": {"message": "Fields not offered: StreetSuffix, GarageSpaces"}}, {}
            if count in (2, 3, 4):
                return 503, {}, {}
            return 200, {"value": [{"ListingId": "D101"}]}, {}

        with patch.object(CMA.time, "sleep") as pause, local_server(respond) as (url, requests):
            result, target = self.fetch(f"{url}/Property", "fictional-cma-token", "--since", "2041-07-01",
                                        "--fields", "ListingId,StreetSuffix,PublicRemarks,GarageSpaces")
        self.assertEqual(result, (0, "", ""))
        self.assertEqual(pause.call_count, 3)
        self.assertEqual(len(requests), 5)
        for path, _ in requests[1:]:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            self.assertEqual(query["$select"], ["ListingId,PublicRemarks"])
            self.assertIn("2041-07-01T00:00:00Z", query["$filter"][0])
        self.assertEqual(CMA.read_json(target)["fields_not_offered"], ["StreetSuffix", "GarageSpaces"])
        self.assertFalse(CMA.read_json(target)["truncated"])

    def test_fetch_4xx_masks_token_without_retry_and_timeout_retries(self):
        secret = "fictional-secret+with+symbols"
        with local_server(lambda *_: (400, {"error": {"message": f"Invalid filter: {secret}\nSee details"}}, {})) as (
            url, requests
        ):
            result, target = self.fetch(f"{url}/Property", secret)
        self.assertEqual(len(requests), 1)
        self.assertEqual(result, (2, "", "RESO HTTP 400: [redacted]\n"))
        self.assertFalse(target.exists())
        with patch.object(CMA.time, "sleep") as pause, patch.object(
            CMA.urllib.request.OpenerDirector, "open", side_effect=socket.timeout
        ) as opener:
            result, target = self.fetch("http://localhost/Property", secret)
        self.assertEqual(opener.call_count, 4)
        self.assertEqual(pause.call_count, 3)
        self.assertEqual(result, (2, "", "RESO request timed out after three retries\n"))
        self.assertFalse(target.exists())

    def test_fetch_refuses_cross_origin_nextlink_redirect_and_token_in_url(self):
        secret = "fictional-cma-token"
        with local_server(lambda *_: (200, {"value": []}, {})) as (other, other_requests):
            for mode in ("page", "redirect", "token"):
                def respond(_path, _count):
                    if mode == "redirect":
                        return 302, {}, {"Location": f"{other}/Property"}
                    link = f"{other}/Property" if mode == "page" else f"/Property?echo={secret}"
                    return 200, {"value": [{"ListingId": "D101"}], "@odata.nextLink": link}, {}

                with self.subTest(mode=mode), local_server(respond) as (url, requests):
                    result, target = self.fetch(f"{url}/Property", secret)
                    self.assertEqual(len(requests), 1)
                    self.assertEqual(result[:2], (2, ""))
                    self.assertNotIn(secret, result[2])
                    self.assertFalse(target.exists())
                    self.assertIn("refused", result[2])
        self.assertEqual(other_requests, [])

    def test_fetch_redacts_nested_and_repeatedly_encoded_token(self):
        secret = "fictional-token+for-local-testing"
        encoded = urllib.parse.quote(urllib.parse.quote(secret, safe=""), safe="")
        payload = {"value": [{"ListingId": "D101", "PublicRemarks": [f"echo {encoded}", {encoded: secret}]}]}
        with local_server(lambda *_: (200, payload, {})) as (url, _):
            result, target = self.fetch(f"{url}/Property", secret)
        self.assertEqual(result, (0, "", ""))
        self.assertEqual(CMA.read_json(target)["value"][0]["PublicRemarks"],
                         ["[redacted]", {"[redacted]": "[redacted]"}])

    def test_fetch_accepts_same_origin_redirect(self):
        with local_server(lambda path, count: (
            (302, {}, {"Location": "/new/Property"}) if count == 1 else
            (200, {"value": [], "@odata.nextLink": "?page=2"}, {}) if count == 2 else
            (200, {"value": []}, {})
        )) as (url, requests):
            result, target = self.fetch(f"{url}/old/Property")
        self.assertEqual(result, (0, "", ""))
        self.assertEqual([path for path, _ in requests[1:]], ["/new/Property", "/new/Property?page=2"])
        self.assertTrue(all(auth == "Bearer fictional-cma-token" for _, auth in requests))
        self.assertFalse(CMA.read_json(target)["truncated"])

    def test_fetch_flags_a_server_that_stops_at_the_page_size(self):
        for count, expected in ((200, True), (199, False)):
            with self.subTest(count=count):
                rows = [{"ListingId": f"D{number}"} for number in range(count)]
                with local_server(lambda _path, _count: (200, {"value": rows}, {})) as (url, _):
                    result, target = self.fetch(f"{url}/Property", "fictional-cma-token", "--force")
                self.assertEqual(result, (0, "", ""))
                self.assertIs(CMA.read_json(target)["truncated"], expected)
        rows = [{"ListingId": f"D{number}"} for number in range(200)]
        for limit in ("200", "500"):
            with local_server(lambda path, _count: (200, {"value": rows[100:]} if "page=2" in path else
                                                    {"value": rows[:100], "@odata.nextLink": "?page=2"}, {})) as (url, _):
                result, target = self.fetch(f"{url}/Property", "fictional-cma-token", "--force", "--max", limit)
            self.assertEqual(result, (0, "", ""))
            self.assertIs(CMA.read_json(target)["truncated"], True)

    def test_examples_regenerate_byte_for_byte_using_cli(self):
        def execute(*args):
            process = subprocess.run([sys.executable, "-B", str(SCRIPT), *map(str, args)],
                                     capture_output=True, encoding="utf-8", check=False, timeout=10)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual(process.stderr, "")
            return process.stdout

        evidence = self.directory / "evidence.json"
        execute("prepare", "--subject", EXAMPLES / "subject.json", "--input", EXAMPLES / "listings.csv",
                "--out", evidence)
        self.assertEqual(evidence.read_bytes(), (EXAMPLES / "evidence.json").read_bytes())
        for suffix, language in (("", "en"), (".zh", "zh")):
            name = f"report{suffix}.html"
            output = self.directory / name
            out = execute("report", "--evidence", evidence, "--decision", EXAMPLES / f"decision{suffix}.json",
                          "--lang", language, "--out", output)
            self.assertEqual(json.loads(out), {"report": name, "status": "draft", "warnings": []})
            self.assertEqual(output.read_bytes(), (EXAMPLES / name).read_bytes())


if __name__ == "__main__":
    unittest.main()
