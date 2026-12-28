"""Prepare home sale evidence, retrieve listing data, and render a value decision."""

import argparse
import csv
import datetime as dt
import hashlib
import html
import http.client
import io
import ipaddress
import json
import math
import os
import re
import socket
import statistics
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


FIELDS = {
    "listing_id": ("ListingId", "MLS #", "MLS Number", "MLS No", "ML #", "ML Number", "Listing #", "Listing Number"),
    "address": ("UnparsedAddress", "Street Address", "Full Address", "Property Address"),
    "unit": ("UnitNumber", "Unit #", "Apt", "Apartment Number"),
    "city": ("City", "Town", "Municipality"),
    "zip": ("PostalCode", "Zip Code", "Postcode"),
    "status": ("MlsStatus", "Listing Status", "MLS Listing Status"),
    "price_asked": ("ListPrice", "Asking Price", "Price", "Ask Price", "List Price"),
    "price_first_asked": ("OriginalListPrice", "Orig Price", "Original Price", "OLP"),
    "price_sold": ("ClosePrice", "Sold Price", "Sale Price", "Closed Price", "Sold/Leased Price"),
    "concessions": ("ConcessionsAmount", "Seller Concessions", "Concessions"),
    "beds": ("BedroomsTotal", "Bedrooms", "BR", "Total Bedrooms", "Beds Total"),
    "baths": ("BathroomsTotalDecimal", "Bathrooms", "BA", "Total Baths"),
    "sqft": ("LivingArea", "Sq Ft", "Square Feet", "Living Sq Ft", "Total Sq Ft"),
    "below_grade_sqft": ("BelowGradeFinishedArea", "Finished Below Grade", "Below Grade Sq Ft"),
    "lot_sqft": ("LotSizeSquareFeet", "Lot Size", "Lot Sq Ft"),
    "year_built": ("YearBuilt", "Yr Built", "Built"),
    "property_type": ("PropertySubType", "Property Type", "Style", "Property Sub Type"),
    "fee": ("AssociationFee", "Condo Fee", "HOA Fee", "HOA", "Assoc Fee"),
    "fee_period": ("AssociationFeeFrequency", "Fee Frequency", "Fee Freq"),
    "parking_spaces": ("ParkingTotal", "Parking", "Parking Spaces", "Total Parking"),
    "garage_spaces": ("GarageSpaces", "Garage"),
    "new_construction": ("NewConstructionYN", "New Construction"),
    "listed": ("ListingContractDate", "List Date", "Date Listed", "Listing Date"),
    "agreed": ("PurchaseContractDate", "Under Agreement Date", "UA Date", "Contract Date", "Pending Date", "Date Agreed"),
    "closed": ("CloseDate", "Sold Date", "Closed Date", "Closing Date", "Sale Date"),
    "off_market": ("OffMarketDate", "Off Date", "Withdrawn Date"),
    "updated": ("ModificationTimestamp", "Last Modified", "Last Updated", "Update Date"),
    "days_on_market": ("DaysOnMarket", "DOM", "Days Listed"),
    "remarks": ("PublicRemarks", "Public Remarks", "Listing Remarks", "Description"),
}
ALTERNATIVES = {"status": ("StandardStatus",), "address": ("StreetNumber", "StreetName", "StreetSuffix")}
RESO_FIELDS = tuple(dict.fromkeys([v[0] for v in FIELDS.values()] + [
    name for names in ALTERNATIVES.values() for name in names
] + ["PropertyType"]))
REQUIRED = ("address", "status", "price_asked", "beds")
PRICES = ("price_asked", "price_first_asked", "price_sold")
NONNEGATIVE = ("beds", "baths", "sqft", "below_grade_sqft", "lot_sqft", "concessions", "fee",
               "parking_spaces", "garage_spaces", "days_on_market", "year_built")
DATES = ("listed", "agreed", "closed", "off_market")
SETTINGS = {"recent_days": 180, "max_days": 365, "relist_days": 60, "stale_days": 45,
            "size_percent": 30, "min_closed": 3}
KINDS = {
    "closed": ("closed", "sold"),
    "active": ("active", "new", "price changed", "back on market", "extended", "reactivated", "coming soon"),
    "pending": ("pending", "under agreement", "contingent", "active under contract"),
    "failed": ("failed", "expired", "canceled", "cancelled", "withdrawn", "temporarily withdrawn"),
}
RANK = {kind: i for i, kind in enumerate(("active", "pending", "failed", "closed"))}
COMPARABLE = ("closed", "active", "pending", "failed")
GROUPS = (*COMPARABLE, "subject_history", "other_type", "other_layout", "older",
          "superseded", "duplicate", "needs_check")
SHORTLIST = ("subject_history", *COMPARABLE)
FEE_DIVISORS = {"monthly": 1, "quarterly": 3, "semiannually": 6, "semiannual": 6,
                "annually": 12, "annual": 12, "bimonthly": 2}
REVIEW_FLAGS = ("restricted_sale", "type_difference", "new_construction")
EXPLAIN_FLAGS = ("bed_difference", "bath_difference", "size_difference", "below_grade_space",
                 "lot_difference", "fee_period_unknown", "price_date_estimated", "concession")
SUFFIXES = dict(zip("street avenue road drive place lane court boulevard terrace".split(),
                    "st ave rd dr pl ln ct blvd ter".split()))
US_ZIP = r"[0-9]{5}(?:-?[0-9]{4})?"
PAGE = 200
UNIT_PREFIX = r"(?:unit|apartment|apt)(?:\.\s*|\s+|(?=[#\d]))#?\s*"


class BadInput(ValueError):
    pass


def key(value):
    return "".join(c for c in value.casefold() if c.isalnum())


def clean(value):
    if isinstance(value, list):
        value = ", ".join(str(item) for item in value if item is not None)
    if value is None:
        return None
    return str(value).strip() or None


def full_zip(value):
    """Restore the leading zero a spreadsheet drops from ZIP codes such as 00001."""
    match = re.fullmatch(r"([0-9]{1,4})(-[0-9]{4})?", value or "")
    return match[1].zfill(5) + (match[2] or "") if match else value


STATUS = {key(name): kind for kind, names in KINDS.items() for name in names}


def number(value, positive=False):
    if isinstance(value, bool):
        raise ValueError("expected a number")
    if isinstance(value, str):
        value = value.strip()
        value = value.removeprefix("$").strip()
        if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[+-]?\.\d+", value):
            raise ValueError("expected a number")
        value = value.replace(",", "")
    try:
        value = float(value)
    except (TypeError, OverflowError, ValueError):
        raise ValueError("expected a finite number") from None
    if not math.isfinite(value) or (positive and value <= 0):
        raise ValueError("expected a positive finite number" if positive else "expected a finite number")
    return int(value) if value.is_integer() else value


def parse_stamp(value):
    """ISO or US date, with its time when the source gives one."""
    value = clean(value)
    if not value:
        return None
    match = re.fullmatch(r"(\d{1,2}/\d{1,2})/(\d{2}|\d{4})(?:,?\s+(\d{1,2}:\d{2})(:\d{2})?(?:\s*([AP]M))?)?", value, re.I)
    try:
        if match:
            date, year, clock, seconds, half = match.groups()
            text = f"{date}/{year} {clock or '0:00'}{seconds or ':00'}{half or ''}"
            return dt.datetime.strptime(text, ("%m/%d/%Y " if len(year) == 4 else "%m/%d/%y ")
                                        + ("%I:%M:%S%p" if half else "%H:%M:%S"))
        if re.match(r"\d{4}-\d{2}-\d{2}(?:$|[Tt ])", value):
            return dt.datetime.fromisoformat(value)
    except ValueError:
        pass
    raise ValueError("expected a valid date")


def parse_date(value):
    stamp = parse_stamp(value)
    return stamp and stamp.date()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def json_text(data):
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def check_output(path, force):
    if not force and os.path.lexists(path):
        raise BadInput(f"output already exists: {Path(path).name}; use --force to replace it")


def write_output(path, content, force):
    path = Path(path)
    check_output(path, force)
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, prefix=f".{path.name}.", delete=False) as file:
            staging = Path(file.name)
            file.write(content)
        if force:
            staging.replace(path)
        elif os.name == "nt":
            staging.rename(path)
        else:
            os.link(staging, path)
    except FileExistsError:
        raise BadInput(f"output already exists: {path.name}; use --force to replace it") from None
    finally:
        if staging is not None and staging.exists():
            staging.unlink()


def load_subject(path):
    obj = read_json(path)
    if not isinstance(obj, dict):
        raise BadInput("subject must be a JSON object")
    subject = {}
    for name in ("label", "address", "unit", "zip", "property_type", "condition"):
        value = obj.get(name)
        if value is not None and not isinstance(value, str):
            raise BadInput(f"subject {name} must be text")
        subject[name] = clean(value)
    if not subject["label"]:
        raise BadInput("subject requires label")
    if broad_type(subject["property_type"]) == "multi_family":
        raise BadInput("multi-family subjects are not supported")
    if not broad_type(subject["property_type"]):
        raise BadInput("subject property_type must describe a condo, townhouse or single-family home")
    for name in ("beds", "baths", "sqft", "lot_sqft", "year_built", "parking_spaces", "fee_monthly", "current_ask"):
        try:
            value = obj.get(name)
            subject[name] = None if value is None else number(value, name == "current_ask")
            if (value is not None and subject[name] < 0) or (name == "beds" and value is None):
                raise ValueError("a non-negative number is required")
        except ValueError as error:
            raise BadInput(f"subject {name}: {error}") from None
    try:
        as_of = parse_date(obj.get("as_of"))
        if as_of is None:
            raise ValueError("date is required")
    except ValueError as error:
        raise BadInput(f"subject as_of: {error}") from None
    subject["as_of"] = as_of.isoformat()
    if subject["condition"] not in (None, "A", "B", "C", "D"):
        raise BadInput("subject condition must be A, B, C, D or null")
    zips = obj.get("zips", [])
    if not isinstance(zips, list) or any(not nonempty(zip_code) for zip_code in zips):
        raise BadInput("subject zips must be a list of non-empty strings")
    subject["zips"] = list(dict.fromkeys(full_zip(zip_code.strip()) for zip_code in zips))
    _, embedded_zip = address_location(subject["address"])
    subject["zip"] = full_zip(subject["zip"]) or embedded_zip
    if subject["zip"] is None and len(subject["zips"]) == 1:
        subject["zip"] = subject["zips"][0]
    if subject["address"] and subject["zip"] is None:
        raise BadInput("set zip to the subject home's ZIP code")
    if type(obj.get("seen_in_person")) is not bool:
        raise BadInput("subject seen_in_person must be true or false")
    subject["seen_in_person"] = obj["seen_in_person"]
    settings = obj.get("settings", {})
    if not isinstance(settings, dict):
        raise BadInput("subject settings must be an object")
    subject["settings"] = SETTINGS | {k: settings[k] for k in SETTINGS if k in settings}
    for name, value in subject["settings"].items():
        if type(value) is not int or value < 0:
            raise BadInput(f"subject settings {name} must be a non-negative integer")
    if subject["settings"]["recent_days"] > subject["settings"]["max_days"]:
        raise BadInput("subject settings recent_days cannot exceed max_days")
    return subject


def csv_input(path, headers_only=False):
    content = Path(path).read_bytes()
    try:
        content = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = content.decode("cp1252")
    first_line = next((line for line in content.splitlines() if line.strip()), "")
    try:
        delimiter = csv.Sniffer().sniff(first_line, delimiters=",\t;").delimiter
    except csv.Error:
        delimiter = max((",", "\t", ";"), key=first_line.count)
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=delimiter, strict=True)
    try:
        for headers in reader:
            if any(clean(cell) for cell in headers):
                break
        else:
            raise BadInput(f"{Path(path).name} has no headers")
        if headers_only:
            return headers, []
        rows = []
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if any(clean(cell) for cell in row):
                extra = any(clean(cell) for cell in row[len(headers):])
                rows.append((line, dict(zip(headers, row)), "extra values beyond the headers" if extra else None))
    except csv.Error as error:
        raise BadInput(f"{Path(path).name} line {reader.line_num}: {error}") from None
    return headers, rows


def suggest(headers, overrides=None, reso=False):
    mapping, ambiguous, alternatives = {}, {}, {}
    recognised = {"PropertyType"} & set(headers)
    overrides = overrides or {}
    for field, aliases in FIELDS.items():
        keys = {key(alias) for alias in (field, *aliases)}
        matches = [header for header in headers if header != "PropertyType" and key(header) in keys]
        alternate = {}
        for name in ALTERNATIVES.get(field, ()):
            candidates = [header for header in headers if key(header) == key(name)]
            recognised.update(candidates)
            if len(candidates) == 1:
                alternate[name] = candidates[0]
            elif len(candidates) > 1:
                matches.extend(candidates)
        recognised.update(matches)
        alternatives.update(alternate)
        if field in overrides and headers.count(overrides[field]) == 1:
            mapping[field] = overrides[field]
            recognised.add(overrides[field])
        elif field in overrides and headers.count(overrides[field]) > 1:
            ambiguous[field] = [overrides[field]] * headers.count(overrides[field])
        elif reso and FIELDS[field][0] in matches:
            mapping[field] = FIELDS[field][0]
        elif len(matches) == 1:
            mapping[field] = matches[0]
        elif matches:
            ambiguous[field] = matches
        elif field == "status" and "StandardStatus" in alternate:
            mapping[field] = alternate["StandardStatus"]
    if "price_sold" in mapping and mapping["price_sold"] in (mapping.get("price_asked"), mapping.get("price_first_asked")):
        raise BadInput("price_sold cannot use an asking price column")
    available = set(mapping)
    if "StreetName" in alternatives and "StreetNumber" in alternatives and "address" not in ambiguous:
        available.add("address")
    return {
        "headers": headers, "suggested_mapping": mapping,
        "missing_required": [field for field in REQUIRED if field not in available],
        "missing_useful": [field for field in FIELDS if field not in REQUIRED and field not in available],
        "unrecognised": [header for header in headers if header not in recognised],
        "ambiguous": ambiguous,
    }, alternatives


def read_mapping(path):
    overrides = read_json(path) if path else {}
    if not isinstance(overrides, dict) or not overrides.keys() <= {"columns", "status"}:
        raise BadInput('mapping must be a JSON object with "columns" and "status"')
    columns, statuses = overrides.get("columns", {}), overrides.get("status", {})
    if not isinstance(columns, dict) or any(k not in FIELDS or not isinstance(v, str) or not v
                                           for k, v in columns.items()):
        raise BadInput("mapping columns must pair canonical fields with header names")
    if not isinstance(statuses, dict) or any(not isinstance(v, str) or v not in KINDS
                                            for v in statuses.values()):
        raise BadInput("mapping status values must be closed, active, pending or failed")
    return columns, STATUS | {key(status): kind for status, kind in statuses.items()}


def listing_input(path):
    if path.suffix.lower() == ".csv":
        headers, rows = csv_input(path)
        return headers, rows, False, False
    if path.suffix.lower() != ".json":
        raise BadInput(f"{path.name} must be a .csv or .json file")
    data = read_json(path)
    truncated = isinstance(data, dict) and data.get("truncated") is True
    if isinstance(data, dict):
        data = data.get("value")
    if not isinstance(data, list):
        raise BadInput(f"{path.name} must contain a list of records or a fetch result")
    headers = list(dict.fromkeys(header for row in data if isinstance(row, dict) for header in row))
    rows = [(line, row, None) if isinstance(row, dict) else (line, {}, "record must be an object")
            for line, row in enumerate(data, 1)]
    return headers, rows, True, truncated


def parse_listing(raw, mapping, alternatives, statuses, file, line):
    record = {"source": file, "line": line, "flags": []}
    problems = []
    for field in FIELDS:
        value = raw.get(mapping.get(field))
        if clean(value) is None and field == "address":
            pieces = [clean(raw.get(alternatives.get(name))) for name in ALTERNATIVES["address"]]
            if all(pieces[:2]):
                value = " ".join(piece for piece in pieces if piece)
        if clean(value) is None and field == "status":
            value = raw.get(alternatives.get("StandardStatus"))
        try:
            if clean(value) is None:
                value = None
                if field in REQUIRED:
                    raise ValueError("required value is blank")
            elif field in (*PRICES, *NONNEGATIVE):
                value = number(value, field in PRICES)
                if field in ("price_asked", "price_sold") and value < 20000:
                    raise ValueError("too low for a sale; is this a rental record?")
                if field in NONNEGATIVE and value < 0:
                    raise ValueError("expected a non-negative number")
            elif field in DATES:
                value = parse_date(value).isoformat()
            elif field == "new_construction":
                choice = clean(value).casefold()
                if choice not in ("yes", "y", "true", "1", "no", "n", "false", "0"):
                    raise ValueError("expected true or false")
                value = choice in ("yes", "y", "true", "1")
            else:
                value = clean(value)
            record[field] = value
        except ValueError as error:
            record[field] = None
            problems.append({"field": field, "reason": str(error)})
    record["kind"] = statuses.get(key(record["status"] or ""))
    if record["status"] and record["kind"] is None:
        problems.append({"field": "status", "reason": "unrecognised status"})
    city, zip_code = address_location(record["address"])
    record["zip"] = full_zip(record["zip"]) or zip_code
    record["city"] = record["city"] or city
    return record, problems


def zip_key(value):
    if value and re.fullmatch(US_ZIP, value):
        return value[:5]
    return key(value or "")


def unit_name(value, street=""):
    """Compare "Unit 02", "#2", "2" and, at number 24, "24-2" as the same unit."""
    house = re.match(r"\s*(\d+)", street)
    name = re.sub(rf"^{UNIT_PREFIX}", "", value or "", flags=re.I).strip()
    if house:
        name = re.sub(rf"^{house[1]}\s*[-/]\s*(?=\w)", "", name)
    name = key(name)
    return name.lstrip("0") or name


def same_unit(first, second, street):
    """"1-24" and "24" agree: some systems put the building number first. "12" and "2" do not."""
    names = [unit_name(value, street) for value in (first, second)]
    tails = [unit_name(re.split(r"[\s/-]+", value.strip())[-1]) for value in (first, second)]
    return names[0] == names[1] or tails[0] == names[1] or names[0] == tails[1]


def unit_key(record):
    base, embedded = split_address(record["address"])
    words = re.findall(r"[^\W_]+", re.sub(r"[.'’]", "", base.casefold()))
    if words:
        words[-1] = SUFFIXES.get(words[-1], words[-1])
    unit = unit_name(record["unit"] or embedded, base)
    zip_code, city = zip_key(record["zip"]), key(record.get("city") or "")
    location = ("zip", zip_code) if zip_code else ("city", city)
    return (" ".join(words), unit, location)


def compatible_cities(first, second):
    a, b = key(first or ""), key(second or "")
    return not a or not b or a == b


def split_address(address):
    """Street part and unit, from forms such as "1 Wispfern St Apt 4" or "1 Wispfern St # 4, Sampleton 00001"."""
    address = address or ""
    match = re.search(rf"(?:[\s,]+{UNIT_PREFIX}|\s*#\s*)([\w-]+)\s*(?=,|$)", address, flags=re.I)
    street = address[:match.start()] if match else address
    return street.split(",")[0].strip(), match[1] if match else None


def address_location(address):
    locality = (address or "").partition(",")[2].strip()
    locality = re.sub(rf"^(?:{UNIT_PREFIX}|#\s*)[\w-]+\s*(?:,|$)", "", locality, flags=re.I).strip()
    match = re.search(rf"\b({US_ZIP})\s*$", locality)
    zip_code = match[1] if match else None
    if match:
        locality = locality[:match.start()].rstrip(" ,")
    city = re.sub(r"(?:^|[\s,]+)[A-Z]{2}$", "", locality).strip(" ,")
    return city or None, zip_code


def broad_type(value):
    name = key(value or "")
    if name in ("singlefamily", "singlefamilyresidence", "singlefamilyhome", "detachedhouse",
                "detached", "house", "singlefamilydetached"):
        return "detached"
    if name in ("apartment", "apt", "condo", "condominium", "flat", "cooperative", "coop"):
        return "apartment"
    if name in ("townhouse", "townhome", "rowhouse", "attachedhouse", "condex", "attached", "singlefamilyattached"):
        return "attached"
    if ("multifamily" in name or name in ("duplex", "triplex", "quadruplex", "twofamily",
                                           "threefamily", "fourfamily", "2family", "3family", "4family")):
        return "multi_family"
    return None


def day(record, field):
    value = record.get(field)
    return dt.date.fromisoformat(value) if value else None


def finish_record(groups, record, group, reason):
    record["reasons"] = [reason]
    groups[group].append(record)


def updated_at(record):
    if record["updated"]:
        try:
            stamp = parse_stamp(record["updated"])
            return stamp.replace(tzinfo=None) - (stamp.utcoffset() or dt.timedelta())
        except (ValueError, OverflowError):
            pass
    return dt.datetime.min


def newest_version(versions):
    """The latest dated update beats older ones. Rows without an update time compete on their event dates."""
    dated = [record for record in versions if updated_at(record) != dt.datetime.min]
    others = [record for record in versions if updated_at(record) == dt.datetime.min]
    if dated:
        others.append(max(reversed(dated), key=lambda record: (updated_at(record), duplicate_rank(record))))
    return max(reversed(others), key=duplicate_rank)


def version_conflict(preferred, versions):
    """Why these rows cannot be read as one listing, or None."""
    homes = [unit_key(record) for record in versions]
    if (len({unit for _, unit, _ in homes if unit}) > 1
            or len({base.split()[0] for base, _, _ in homes if base}) > 1):
        return "same_listing_id_for_different_homes"
    if preferred["kind"] == "closed":
        for other in versions:
            undated = dt.datetime.min in (updated_at(other), updated_at(preferred))
            if other is preferred or other["kind"] != "closed" or not (undated or updated_at(other) == updated_at(preferred)):
                continue
            if any(None not in (other[field], preferred[field]) and other[field] != preferred[field]
                   for field in ("price_sold", "closed", "agreed", "concessions")):
                return "versions_of_this_sale_disagree"
    return None


def fill_from_older_versions(preferred, versions):
    """The newest version decides. Older ones only fill what it leaves blank."""
    if preferred["kind"] != "closed":
        return
    for other in sorted(versions, key=lambda record: (updated_at(record), duplicate_rank(record)), reverse=True):
        if other is preferred or (other["listed"] and preferred["listed"] and other["listed"] != preferred["listed"]):
            continue
        if other["kind"] == "closed" and preferred["concessions"] is None:
            preferred["concessions"] = other["concessions"]
        if (other["kind"] in ("closed", "pending") and not preferred["agreed"] and other["agreed"]
                and preferred["closed"] and other["agreed"] <= preferred["closed"]):
            preferred["agreed"] = other["agreed"]
        if restricted(other["remarks"]) and "restricted_sale" not in preferred["flags"]:
            preferred["flags"].append("restricted_sale")


def share_sale_facts(records):
    """Rows for one closing may each miss something. Keep every known credit, agreement date and restriction."""
    same_sale = defaultdict(list)
    for identity, record in records:
        if record["kind"] == "closed":
            same_sale[identity, record["closed"], record["price_sold"]].append(record)
    for rows in same_sale.values():
        if len(rows) > 1:
            credit = max(row["concessions"] or 0 for row in rows)
            agreed = min((row["agreed"] for row in rows if row["agreed"]), default=None)
            limited = any("restricted_sale" in row["flags"] or restricted(row["remarks"]) for row in rows)
            for row in rows:
                row["concessions"] = credit or row["concessions"]
                row["agreed"] = row["agreed"] or agreed
                if limited and "restricted_sale" not in row["flags"]:
                    row["flags"].append("restricted_sale")


def duplicate_rank(record):
    latest = max((day(record, name) or dt.date.min for name in ("closed", "agreed", "off_market", "listed")))
    return latest, updated_at(record), RANK[record["kind"]]


def short_hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def generate_ids(records):
    all_ids = {record["listing_id"] for record, _ in records if record["listing_id"]}
    missing = defaultdict(list)
    for record, problems in records:
        if not record["listing_id"]:
            event_field = {"closed": "closed", "pending": "agreed", "failed": "off_market"}.get(record["kind"])
            event = record.get(event_field)
            identity = (*unit_key(record), record["listed"], record["kind"])
            if event:
                identity += (event,)
            elif not record["listed"]:
                identity += (record["price_asked"],)
            reference = f"row-{short_hash(json.dumps(identity, ensure_ascii=False))}"
            content = json.dumps(({field: record[field] for field in (*FIELDS, "kind", "flags")}, problems),
                                 ensure_ascii=False, sort_keys=True)
            missing[reference].append((content, record))
    for reference, rows in sorted(missing.items()):
        for content, record in sorted(rows, key=lambda row: (row[0], row[1]["source"])):
            base = f"{reference}-{short_hash(content)}" if len(rows) > 1 or reference in all_ids else reference
            assigned = base
            suffix = 1
            while assigned in all_ids:
                suffix += 1
                assigned = f"{base}-{suffix}"
            all_ids.add(assigned)
            record["listing_id"] = assigned
            record["flags"].append("listing_id_generated")
    return bool(missing)


RESTRICTED = re.compile(
    r"\b(?:deed[\s-]+restrict(?:ion(?:s)?|ed)|affordable[\s-]+(?:housing|units?|programs?)"
    r"|income[\s-]+(?:limits?|restrict(?:ed|ions?)|eligible)|age[\s-]+restrict(?:ed|ions?)"
    r"|short[\s-]+sale|foreclosure|bank[\s-]+owned|reo|auction|estate[\s-]+sale"
    r"|no[nt][\s-]+(?:an[\s-]+)?arm['’]?s[\s-]+length|family[\s-]+sale|related[\s-]+part(?:y|ies)"
    r"|between[\s-]+(?:family|relatives|related))\b"
    r"|\b(?:55|62)(?:\s*\+(?!\w)|\s+(?:or|and)\s+(?:older|over)\b)",
    re.I,
)
# "No income restrictions", "not a short sale", "single family sale" and "real estate sale" are ordinary remarks.
ORDINARY = re.compile(r"\b(?:(?:no|not|never|without)(?:\s+(?:an?|any|age|income|deed|subject|to|or|and))*"
                      r"|single|multi|two|three|real)[\s-]+$", re.I)


def restricted(remarks):
    text = remarks or ""
    return any(not ORDINARY.search(text[:match.start()]) for match in RESTRICTED.finditer(text))


def sale_details(record, as_of):
    record.update(priced_on=None, net_price=None, tier=None, market_days=None,
                  run_first_ask=record["price_first_asked"] or record["price_asked"], price_cut=None,
                  fee_monthly=None)
    if any(day(record, field) > as_of for field in DATES if record[field]):
        return "event_after_as_of"
    if record["listed"] and any(record[field] and record[field] < record["listed"]
                                for field in ("agreed", "closed", "off_market")):
        return "event_before_listed"
    agreed, closed = day(record, "agreed"), day(record, "closed")
    if agreed and closed and agreed > closed:
        return "agreement_after_close"
    if record["kind"] == "closed":
        if record["price_sold"] is None or closed is None:
            record["problems"] = [{"field": field, "reason": "required for a closed sale"}
                                  for field in ("price_sold", "closed") if record[field] is None]
            return "sold_price_or_close_date_missing"
        concessions = record["concessions"] or 0
        record["net_price"] = record["price_sold"] - concessions
        if record["net_price"] <= 0:
            return "nonpositive_net_price"
        if concessions > 0:
            record["flags"].append("concession")
        if not agreed:
            record["flags"].append("price_date_estimated")
    priced_on = agreed or (closed if record["kind"] == "closed" else None)
    record["priced_on"] = priced_on.isoformat() if priced_on else None
    return None


def listing_end(record, as_of):
    kind = record["kind"]
    if kind == "active":
        return as_of
    off_market = day(record, "off_market")
    if kind == "failed":
        return off_market
    return day(record, "agreed") or off_market or (day(record, "closed") if kind == "closed" else as_of)


def market_run(record, others, as_of, relist_days):
    start = day(record, "listed")
    end = listing_end(record, as_of)
    if start and end and start <= end:
        barrier = max((day(other, "closed") for other in others if other is not record
                       and other["kind"] == "closed" and day(other, "closed") <= start), default=dt.date.min)
        order = start, record["listing_id"]
        intervals = []
        for other in others:
            other_start = day(other, "listed")
            other_end = listing_end(other, as_of)
            if (other_start is not None and other_end is not None and barrier <= other_start <= other_end
                    and (other_start, other["listing_id"]) <= order):
                # An older record left open cannot add days after this listing ended.
                intervals.append((other_start, min(other_end, end), other["listing_id"], other))
        intervals.sort(key=lambda interval: (interval[0], interval[2]))
        covered, count, edge, first = 0, 0, start, record
        for left, right, _, listing in intervals:
            if count == 0 or (left - edge).days >= relist_days:
                covered, count, edge, first = 0, 0, left, listing
            covered += max(0, (right - max(left, edge)).days)
            edge = max(edge, right)
            count += 1
        record["market_days"] = covered
        record["run_first_ask"] = first["price_first_asked"] or first["price_asked"]
        if count > 1:
            record["flags"].append("relisted")
    cut = record["run_first_ask"] - record["price_asked"]
    if cut > 0:
        record["price_cut"] = cut


def supersession(record, others):
    listed = day(record, "listed")
    uncertain = False
    for other in others:
        if other["kind"] == "active":
            continue
        event = day(other, "priced_on") or day(other, "off_market")
        other_listed = day(other, "listed")
        if listed and ((event and event > listed) or (not event and other_listed and other_listed > listed)):
            return "later_unit_event"
        if not listed or not event or event == listed:
            uncertain = True
    return "unit_event_order_unclear" if uncertain else None


def pending_outcome(record, others):
    began = day(record, "agreed") or day(record, "listed")
    others = [other for other in others if other is not record]
    if began and any((other["kind"] == "closed" and day(other, "closed") >= began)
                     or (other["kind"] == "failed" and record["agreed"] and (day(other, "off_market") or dt.date.min) > began)
                     or (day(other, "listed") or dt.date.min) > began for other in others):
        return "later_unit_event"
    return "unit_event_order_unclear" if not began and others else None


def failed_outcome(record, others):
    start = day(record, "listed")
    later = [other for other in others if start and other["kind"] in ("closed", "pending")
             and other["priced_on"] and day(other, "priced_on") >= start]
    sales = [other for other in later if other["kind"] == "closed"]
    if sales:
        sale = min(sales, key=lambda other: (other["priced_on"], other["closed"], other["listing_id"]))
        if sale["net_price"] >= record["price_asked"]:
            return "sold_at_or_above_failed_ask"
        record["flags"].append("later_sold_for_less")
    elif not later:
        active = [other["price_asked"] for other in others
                  if other["kind"] == "active" and not supersession(other, others)]
        if active:
            if min(active) >= record["price_asked"]:
                return "active_at_or_above_failed_ask"
            record["flags"].append("relisted_for_less")
    return None


def property_flags(record, subject, as_of):
    flags = record["flags"]
    fee = record["fee"]
    if fee is not None:
        divisor = FEE_DIVISORS.get(key(record["fee_period"] or ""))
        record["fee_monthly"] = round(fee / divisor, 2) if divisor and divisor > 1 else fee
        if fee > 0 and divisor is None:
            flags.append("fee_period_unknown")
    if restricted(record["remarks"]) and "restricted_sale" not in flags:
        flags.append("restricted_sale")
    reference_date = day(record, "priced_on") or as_of
    if ((record["new_construction"] or (record["year_built"] or 0) >= reference_date.year - 1)
            and (subject["year_built"] or 0) < reference_date.year - 1):
        flags.append("new_construction")
    if (record["below_grade_sqft"] or 0) > 0:
        flags.append("below_grade_space")


def comparable_layout(record, subject):
    subtype = broad_type(record["property_type"])
    subject_type = broad_type(subject["property_type"])
    flags = record["flags"]
    if subtype is None:
        flags.append("property_type_unknown")
    elif subtype != subject_type:
        if {subtype, subject_type} == {"apartment", "attached"}:
            flags.append("type_difference")
        else:
            return "other_type", "broad_property_type_differs"
    bed_diff = abs(record["beds"] - subject["beds"])
    if bed_diff >= 2 or (subject_type == "apartment" and bed_diff):
        return "other_layout", "bed_count_differs"
    if bed_diff == 1:
        flags.append("bed_difference")
    baths, subject_baths = record["baths"], subject["baths"]
    if baths is not None and subject_baths is not None:
        bath_diff = abs(baths - subject_baths)
        if bath_diff >= 1.5:
            return "other_layout", "bath_count_differs"
        if 0.5 <= bath_diff <= 1:
            flags.append("bath_difference")
    if not record["sqft"] or not subject["sqft"]:
        flags.append("size_unknown")
    else:
        size_diff = abs(record["sqft"] - subject["sqft"])
        if size_diff > subject["sqft"] * subject["settings"]["size_percent"] / 100:
            return "other_layout", "size_differs"
        if size_diff > subject["sqft"] * 0.15:
            flags.append("size_difference")
    if subject_type == "detached" and subject["lot_sqft"] and record["lot_sqft"] is not None:
        if abs(record["lot_sqft"] - subject["lot_sqft"]) > subject["lot_sqft"] * 0.5:
            flags.append("lot_difference")
    return None


def classify(record, subject, identity, same_address, as_of):
    settings = subject["settings"]
    base, unit, location = identity
    subject_base, subject_unit, subject_location = unit_key(subject)
    subject_city, _ = address_location(subject["address"])
    subject_street = base and base == subject_base and compatible_cities(record["city"], subject_city)
    same_building = subject_street and location == subject_location
    # A detached house has no unit number, so repeat listings at its address are the same home.
    one_house = broad_type(record["property_type"]) == "detached" and all(
        broad_type(other["property_type"]) == "detached" for other_unit, other in same_address if not other_unit)
    unit_unknown = not unit and len(same_address) > 1 and not one_house
    if unit_unknown:
        record["flags"].append("unit_unknown")
    if same_building and unit and subject_unit and unit != subject_unit:
        record["flags"].append("same_building")
    if subject_street and not record["zip"]:
        return "needs_check", "subject_address_zip_unclear"
    if location is None:
        return "needs_check", "address_zip_unclear"
    others = [other for other_unit, other in same_address if other_unit == unit and not unit_unknown]
    if unit_unknown:
        others = [record]
    market_run(record, others, as_of, settings["relist_days"])
    property_flags(record, subject, as_of)
    kind = record["kind"]
    if kind == "closed":
        age = (as_of - day(record, "priced_on")).days
        record["tier"] = ("recent" if age <= settings["recent_days"] else
                          "past_year" if age <= settings["max_days"] else None)
    if kind == "active" and record["market_days"] is not None and record["market_days"] >= settings["stale_days"]:
        record["flags"].append("stale")
    if same_building:
        if unit == subject_unit:
            return "subject_history", "same_as_subject_unit"
        if subject_unit and not unit:
            return "needs_check", "subject_address_unit_unclear"
    if kind in ("active", "pending"):
        result = supersession(record, others) if kind == "active" else pending_outcome(record, others)
        if result:
            return ("superseded" if result == "later_unit_event" else "needs_check"), result
    if kind == "failed":
        ended = day(record, "off_market") or day(record, "listed")
        if ended and (as_of - ended).days > settings["max_days"]:
            return "older", "failed_outside_window"
        result = failed_outcome(record, others)
        if result:
            return "superseded", result
    layout = comparable_layout(record, subject)
    if layout:
        return layout
    if kind == "closed" and record["tier"] is None:
        return "older", "sale_outside_window"
    return kind, {"closed": "comparable_sale", "active": "currently_offered",
                  "pending": "under_agreement", "failed": "did_not_sell"}[kind]


def deduplicate_units(groups, identities):
    candidates = defaultdict(list)
    for group, rows in groups.items():
        if group in ("needs_check", "superseded", "duplicate"):
            continue
        for record in rows:
            kind = record["kind"]
            if (kind == "failed" and group != "failed") or "unit_unknown" in record["flags"]:
                continue
            event = (record["closed"], record["price_sold"]) if kind == "closed" else None
            candidates[group, identities[record["listing_id"]], kind, event].append(record)

    def preference(record):
        if record["kind"] == "closed":
            return not record["agreed"], record["listing_id"]
        age = -(day(record, "listed") or dt.date.min).toordinal()
        if record["kind"] == "failed":
            return record["price_asked"], age, record["listing_id"]
        return age, (dt.datetime.min - updated_at(record)).total_seconds(), record["price_asked"], record["listing_id"]

    duplicates = set()
    for versions in candidates.values():
        kept = set()
        cities = {key(record["city"] or "") for record in versions} - {""}
        for record in sorted(versions, key=preference):
            city = key(record["city"] or "") if len(cities) > 1 else ""
            if city in kept:
                duplicates.add(record["listing_id"])
                reason = {"closed": "same_sale_repeated", "active": "same_unit_also_listed", "pending": "same_unit_also_listed",
                          "failed": "same_home_failed_more_than_once"}[record["kind"]]
                finish_record(groups, record, "duplicate", reason)
            else:
                kept.add(city)
    for group, rows in groups.items():
        if group not in ("needs_check", "superseded", "duplicate"):
            groups[group] = [record for record in rows if record["listing_id"] not in duplicates]


def prepare(subject_path, inputs, mapping_path=None):
    subject = load_subject(subject_path)
    overrides, statuses = read_mapping(mapping_path)
    groups = {group: [] for group in GROUPS}
    sources, records = [], []
    truncated = False
    selected_headers = set()
    for filename in inputs:
        path = Path(filename)
        headers, rows, reso, was_truncated = listing_input(path)
        truncated |= was_truncated
        sources.append({"basename": path.name, "rows": len(rows)})
        selected_headers.update(headers)
        columns, alternatives = suggest(headers, overrides, reso)
        if headers or rows or not reso:
            ambiguities = [f"{field} ({', '.join(names)})" for field, names in columns["ambiguous"].items()]
            if ambiguities:
                raise BadInput(f"{path.name} has ambiguous headers: {', '.join(ambiguities)}; use --mapping")
            if columns["missing_required"]:
                raise BadInput(f"{path.name} is missing required fields: {', '.join(columns['missing_required'])}")
        for line, raw, row_issue in rows:
            record, problems = parse_listing(raw, columns["suggested_mapping"], alternatives, statuses, path.name, line)
            if row_issue:
                problems.insert(0, {"field": "row", "reason": row_issue})
            if re.search(r"lease|income|land|commercial|business|farm",
                         key(clean(raw.get("PropertyType")) or "")):
                problems.append({"field": "PropertyType", "reason": "PropertyType is not supported for a home sale"})
            records.append((record, problems))
    missing_overrides = [header for header in overrides.values() if header not in selected_headers]
    if missing_overrides and selected_headers:
        raise BadInput(f"mapping header not found: {', '.join(missing_overrides)}")

    generated_ids = generate_ids(records)
    by_id = defaultdict(list)
    for record, problems in records:
        if problems:
            record["problems"] = problems
        by_id[record["listing_id"]].append(record)
    unique = []
    as_of = day(subject, "as_of")
    for versions in by_id.values():
        if any("problems" in record for record in versions):
            for record in versions:
                reason = "invalid_row" if "problems" in record else "another_row_for_this_listing_is_unreadable"
                finish_record(groups, record, "needs_check", reason)
            continue
        preferred = newest_version(versions)
        reason = version_conflict(preferred, versions)
        if reason:
            for record in versions:
                finish_record(groups, record, "needs_check", reason)
            continue
        street, embedded = split_address(preferred["address"])
        fill_from_older_versions(preferred, versions)
        reason = sale_details(preferred, as_of)
        if preferred["unit"] and embedded and not same_unit(preferred["unit"], embedded, street):
            reason = reason or "address_and_unit_disagree"
        if reason:
            finish_record(groups, preferred, "needs_check", reason)
        else:
            unique.append(preferred)
        for record in versions:
            if record is not preferred:
                finish_record(groups, record, "duplicate", "listing_id_repeated")
    identities = {record["listing_id"]: unit_key(record) for record in unique}
    street_zips = defaultdict(set)
    for record in unique:
        base, _, location = identities[record["listing_id"]]
        if base and re.fullmatch(US_ZIP, record["zip"] or ""):
            street_zips[base].add((record["city"], location[1]))

    buildings = defaultdict(list)
    for record in unique:
        ref = record["listing_id"]
        base, unit, location = identities[ref]
        if base and not record["zip"]:
            zips = {zip_code for city, zip_code in street_zips[base] if compatible_cities(record["city"], city)}
            if zips:
                location = ("zip", next(iter(zips))) if len(zips) == 1 else None
                identities[ref] = base, unit, location
        if location is not None:
            buildings[base, location].append((unit, record))
        street, embedded = split_address(record["address"])
        record["address"] = street or record["address"]
        record["unit"] = record["unit"] or embedded
    subject_base, subject_unit, _ = unit_key(subject)
    for (base, location), rows in buildings.items():
        # One detached house may be entered with and without a unit number.
        if (all(broad_type(record["property_type"]) == "detached" for _, record in rows)
                and len({unit for unit, _ in rows if unit}) == 1 and not (base == subject_base and subject_unit)):
            rows[:] = [("", record) for _, record in rows]
            for _, record in rows:
                identities[record["listing_id"]] = base, "", location
    for record in unique:
        base, unit, location = identities[record["listing_id"]]
        record["home"] = " | ".join((base, unit, location[1])) if base and location else None
    unusable = set()
    share_sale_facts([(identities[record["listing_id"]], record) for record in unique
                      if identities[record["listing_id"]][1] or broad_type(record["property_type"]) == "detached"])
    for record in unique:
        record["flags"] = [flag for flag in record["flags"] if flag not in ("concession", "price_date_estimated")]
        reason = sale_details(record, as_of)
        if reason:
            unusable.add(record["listing_id"])
            finish_record(groups, record, "needs_check", reason)
    unique = [record for record in unique if record["listing_id"] not in unusable]
    for record in unique:
        identity = identities[record["listing_id"]]
        base, _, location = identity
        same_address = [(other_unit, other) for other_unit, other in buildings[base, location]
                        if other["listing_id"] not in unusable and compatible_cities(record["city"], other["city"])]
        group, reason = classify(record, subject, identity, same_address, as_of)
        finish_record(groups, record, group, reason)
    deduplicate_units(groups, identities)
    for group, records_in_group in groups.items():
        if group not in SHORTLIST:
            for record in records_in_group:
                record["remarks"] = None
        records_in_group.sort(key=lambda record: (record["listing_id"], record["source"], record["line"]))

    def stats(group, field):
        values = [record[field] for record in groups[group]]
        return {"median": statistics.median(values), "min": min(values), "max": max(values)} if values else {
            "median": None, "min": None, "max": None,
        }

    counts = {group: len(rows) for group, rows in groups.items()}
    thin = ["closed"] if sum("restricted_sale" not in row["flags"] for row in groups["closed"]) < subject["settings"]["min_closed"] else []
    notes = ["Close dates are used as estimates when agreement dates are missing."]
    if truncated:
        notes.append("One or more fetched sources were truncated.")
    if generated_ids:
        notes.append("Rows with no listing ID use references based on unit location, list date, status kind "
                     "and the sale, agreement or off-market date when applicable. If both dates are absent, the asking price is used. "
                     "Collisions use suffixes based on parsed row content.")
    return {"schema": 1, "subject": subject, "source_files": sources, "groups": groups,
            "summary": {"counts": counts, "closed_net_prices": stats("closed", "net_price"),
                        "active_asks": stats("active", "price_asked")},
            "thin": thin, "notes": notes, "truncated": truncated}


def shortlist(evidence):
    """One line per record worth reviewing."""
    lines = ["counts: " + ", ".join(f"{group} {count}" for group, count in evidence["summary"]["counts"].items())]
    lines += ["note: " + note for note in evidence["notes"]]
    if evidence["thin"]:
        lines.append("thin: " + ", ".join(evidence["thin"]))
    for group in SHORTLIST:
        rows = evidence["groups"][group]
        if not rows:
            continue
        lines += ["", f"{group} ({len(rows)})",
                  "id | address | unit | beds | baths | sqft | price (net) | first ask | priced on | listed | market days | tier | flags"]
        for row in sorted(rows, key=lambda row: ("same_building" not in row["flags"], row["address"], row["unit"] or "")):
            values = (row["listing_id"], row["address"], row["unit"], row["beds"], row["baths"], row["sqft"],
                      row["net_price"] if row["kind"] == "closed" else row["price_asked"], row["run_first_ask"],
                      row["priced_on"], row["listed"], row["market_days"], row["tier"], " ".join(row["flags"]))
            lines.append(" | ".join("" if value is None else " ".join(str(value).split()) for value in values))
    return "\n".join(lines) + "\n"


def contains_token(text, token):
    if not token:
        return False
    for decode in (urllib.parse.unquote, urllib.parse.unquote_plus):
        candidate = text
        while token not in candidate:
            decoded = decode(candidate)
            if decoded == candidate:
                break
            candidate = decoded
        else:
            return True
    return False


def masked(text, token):
    return "[redacted]" if contains_token(text, token) else text


def safe_payload(value, token):
    if isinstance(value, str):
        return masked(value, token)
    if isinstance(value, list):
        return [safe_payload(item, token) for item in value]
    if isinstance(value, dict):
        return {masked(name, token): safe_payload(item, token) for name, item in value.items()}
    return value


def origin(url):
    parts = urllib.parse.urlsplit(url)
    scheme, host = parts.scheme, parts.hostname
    if scheme not in ("http", "https") or not host or parts.username is not None or parts.password is not None:
        raise BadInput("fetch requires an HTTP(S) URL without credentials")
    try:
        local = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if scheme != "https" and not local:
        raise BadInput("fetch requires HTTPS except on localhost")
    return scheme, host, parts.port or (443 if scheme == "https" else 80)


def check_link(url, expected_origin, token):
    if any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise BadInput("RESO URL contains control characters")
    if contains_token(url, token):
        raise BadInput("refused a RESO URL containing the API token")
    try:
        actual_origin = origin(url)
    except (ValueError, UnicodeError):
        raise BadInput("refused an invalid or cross-origin RESO URL") from None
    if actual_origin != expected_origin:
        raise BadInput("refused a cross-origin RESO nextLink or redirect")


class SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, expected_origin, token):
        self.expected_origin = expected_origin
        self.token = token

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        check_link(newurl, self.expected_origin, self.token)
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def server_message(body):
    message = body.strip()
    try:
        content = json.loads(body)
    except ValueError:
        return message
    if isinstance(content, dict):
        error = content.get("error", content)
        if isinstance(error, dict):
            error = error.get("message", error.get("detail"))
        if isinstance(error, dict):
            error = error.get("value")
        if isinstance(error, str):
            return error
    return message


def unsupported_fields(message, fields):
    """Requested fields the server named in its 400 message, whatever the wording around them."""
    named = {word.casefold() for word in re.findall(r"[A-Za-z_]\w*", message)}
    return [field for field in fields if field.casefold() in named]


class ServerError(BadInput):
    def __init__(self, status, message):
        self.status = status
        self.message = message
        short = " ".join(message.split())[:250]
        super().__init__(f"RESO HTTP {status}" + (f": {short}" if short else ""))


def request_page(opener, url, token):
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    for attempt in range(4):
        try:
            with opener.open(request, timeout=12) as response:
                page = json.loads(response.read().decode("utf-8-sig"))
                final_url = response.geturl()
            if not isinstance(page, dict) or not isinstance(page.get("value"), list):
                raise BadInput("RESO response must contain a value array")
            return page, final_url
        except urllib.error.HTTPError as error:
            with error:
                body = error.read(8192).decode("utf-8", errors="replace")
            if not 500 <= error.code <= 599 or attempt == 3:
                raise ServerError(error.code, masked(server_message(body), token)) from None
        except (TimeoutError, urllib.error.URLError) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            if not isinstance(reason, (TimeoutError, socket.timeout)):
                raise BadInput("RESO connection failed") from None
            if attempt == 3:
                raise BadInput("RESO request timed out after three retries") from None
        except http.client.HTTPException:
            raise BadInput("invalid or incomplete RESO HTTP response") from None
        time.sleep(0.25 * 2 ** attempt)


def fetch_pages(base_url, query, fields, limit, token, expected_origin):
    parts = urllib.parse.urlsplit(base_url)
    select = [("$select", ",".join(fields))] if fields else []
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True) + query + select
    url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query), fragment=""))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), SameOriginRedirects(expected_origin, token))
    rows, seen = [], set()
    while url:
        check_link(url, expected_origin, token)
        if url in seen:
            raise BadInput("RESO repeated a pagination link")
        seen.add(url)
        page, final_url = request_page(opener, url, token)
        if any(not isinstance(record, dict) for record in page["value"]):
            raise BadInput("RESO value array must contain listing objects")
        next_link = page.get("@odata.nextLink")
        if next_link is not None and not isinstance(next_link, str):
            raise BadInput("RESO nextLink must be a URL")
        url = urllib.parse.urljoin(final_url, next_link) if next_link else None
        if url:
            check_link(url, expected_origin, token)
        remaining = limit - len(rows)
        rows.extend(page["value"][:remaining])
        if len(rows) == limit:
            return rows, bool(url or len(page["value"]) > remaining or len(rows) == PAGE)
    # A server may treat $top as a cap on the whole query and send no further link.
    return rows, len(rows) == PAGE


def fetch(args):
    subject = load_subject(args.subject)
    token = os.environ.get("SALE_CMA_TOKEN")
    if not token or not token.isascii() or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in token):
        raise BadInput("set SALE_CMA_TOKEN to a valid bearer token")
    expected_origin = origin(args.base_url)
    check_link(args.base_url, expected_origin, token)
    if not subject["zips"]:
        raise BadInput("fetch requires at least one subject zip")
    if args.max <= 0:
        raise BadInput("--max must be positive")
    since = parse_date(args.since) if args.since else day(subject, "as_of") - dt.timedelta(days=540)
    if since is None:
        raise BadInput("--since must be a date")
    fields = list(dict.fromkeys(field.strip() for field in args.fields.split(","))) if args.fields else list(RESO_FIELDS)
    if not all(re.fullmatch(r"[A-Za-z_]\w*", field, re.ASCII) for field in fields):
        raise BadInput("--fields must be a comma-separated list of RESO field names")
    zip_terms = ["PostalCode eq '" + zip_code.replace("'", "''") + "'" for zip_code in subject["zips"]]
    filter_text = (f"PropertyType eq 'Residential' and ({' or '.join(zip_terms)}) "
                   f"and BedroomsTotal ge {subject['beds'] - 1} and BedroomsTotal le {subject['beds'] + 1} "
                   f"and ModificationTimestamp ge {since}T00:00:00Z")
    query = [("$filter", filter_text), ("$orderby", "ModificationTimestamp desc"), ("$top", PAGE)]
    dropped, kept = [], fields
    while True:
        try:
            rows, truncated = fetch_pages(args.base_url, query, kept, args.max, token, expected_origin)
            break
        except ServerError as error:
            refused = unsupported_fields(error.message, kept) if error.status == 400 else []
            if not refused or len(refused) == len(kept):
                raise
            dropped += refused
            kept = [field for field in kept if field not in refused]
    result = {"value": safe_payload(rows, token), "truncated": truncated, "fields_not_offered": dropped}
    write_output(args.out, json_text(result), args.force)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def decision_number(value):
    if type(value) not in (int, float):
        raise ValueError("expected a JSON number")
    return number(value)


def evidence_index(evidence):
    if not isinstance(evidence, dict) or type(evidence.get("schema")) is not int or evidence["schema"] != 1:
        raise BadInput("expected schema 1 evidence")
    groups, subject = evidence.get("groups"), evidence.get("subject")
    if (not isinstance(groups, dict) or not isinstance(subject, dict)
            or not nonempty(subject.get("label")) or not isinstance(evidence.get("thin"), list)
            or type(subject.get("seen_in_person")) is not bool or not day(subject, "as_of")):
        raise BadInput("invalid evidence; regenerate it with prepare")
    if subject.get("current_ask") is not None and decision_number(subject["current_ask"]) <= 0:
        raise BadInput("invalid current ask in evidence")
    index = {}
    for group in GROUPS:
        rows = groups.get(group, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not nonempty(row.get("listing_id"))
                                             for row in rows):
            raise BadInput(f"invalid evidence records in {group}")
        for row in rows:
            reference = row["listing_id"]
            if group in COMPARABLE:
                field = "net_price" if group == "closed" else "price_asked"
                flags = row.get("flags")
                valid = (nonempty(row.get("address")) and isinstance(flags, list)
                         and all(isinstance(flag, str) for flag in flags) and reference not in index
                         and decision_number(row.get(field)) > 0)
                if group == "closed":
                    priced_on = day(row, "priced_on")
                    valid = (valid and priced_on and priced_on <= day(subject, "as_of")
                             and row.get("tier") in ("recent", "past_year")
                             and decision_number(row.get("price_sold")) > 0)
                if not valid:
                    raise BadInput(f"invalid usable record in {group}")
            index.setdefault(reference, (group, row))
    return index


def time_adjustment(net_price, monthly, age_days):
    amount = Decimal(str(net_price)) * Decimal(str(monthly)) * age_days
    units = amount / (Decimal("30.4375") * 100 * 500)
    return int(units.to_integral_value(rounding=ROUND_HALF_UP)) * 500


def support_for(basis):
    prices = sorted(comp["adjusted"] for comp in basis)
    recent = sum(comp["record"]["tier"] == "recent" for comp in basis)
    spread = (prices[-1] - prices[0]) / statistics.median(prices)
    largest = max(comp["adjustment_share"] for comp in basis)
    if recent >= 4 and spread <= 0.08 and largest <= 0.10:
        level, half_percent = "good", 3
    elif len(prices) >= 3 and spread <= 0.15 and largest <= 0.20:
        level, half_percent = "fair", 5
    else:
        level, half_percent = "thin", 8
    medians = [statistics.median(prices[:i] + prices[i + 1:]) for i in range(len(prices))] if len(prices) >= 3 else []
    return {"level": level, "half_percent": half_percent, "prices": (prices[0], prices[-1]),
            "leave_one_out": (min(medians), max(medians)) if medians else None}


def price_step(price):
    if price < 1_000_000:
        return 5_000
    return 10_000 if price <= 2_000_000 else 25_000


def rounded_price(price, up):
    step = price_step(price)
    return (math.ceil if up else math.floor)(Decimal(str(price)) / step) * step


def nearest_price(price, up):
    """Nearest rounding step for that price. A tie goes toward the narrower range."""
    step = price_step(price)
    shift = Decimal("-0.5") if up else Decimal("0.5")
    return (math.ceil if up else math.floor)(Decimal(str(price)) / step + shift) * step


def check_value_numbers(prices, support, issue, warn):
    low, likely, high = (prices[name] for name in ("low", "likely", "high"))
    if any(price is None for price in (low, likely, high)):
        return
    if not low <= likely <= high:
        issue("value", "value_range_out_of_order")
    if support is None:
        return
    minimum, maximum = support["prices"]
    if not minimum <= likely <= maximum:
        # If every legal increment misses the evidence, allow the nearest one only.
        below = max(5000, rounded_price(minimum, up=False))
        above = rounded_price(maximum, up=True)
        nearest = min((below, above), key=lambda value: min(abs(value - minimum), abs(value - maximum)))
        if rounded_price(minimum, up=True) <= maximum or likely != nearest:
            issue("value.likely", "likely_outside_adjusted_basis")
    center = Decimal(str(likely))
    half = center * support["half_percent"] / 100
    permitted_low = rounded_price(min(Decimal(str(minimum)), center - half), up=False)
    permitted_high = rounded_price(max(Decimal(str(maximum)), center + half), up=True)
    if low < permitted_low:
        issue("value.low", "low_below_supported_range", minimum=permitted_low)
    if high > permitted_high:
        issue("value.high", "high_above_supported_range", maximum=permitted_high)
    step = price_step(likely)
    widest_low = min(nearest_price(center - half, up=False), likely - step)
    least_high = max(nearest_price(center + half, up=True), likely + step)
    if low > widest_low or high < least_high:
        issue("value", "range_too_narrow", low_at_most=int(widest_low), high_at_least=int(least_high))
    leave_out = support["leave_one_out"]
    if leave_out and not leave_out[0] <= likely <= leave_out[1]:
        warn("likely_outside_leave_one_out_range", low=leave_out[0], high=leave_out[1])


def market_rate(change, issue, warn):
    if change is None:
        return None
    if not isinstance(change, dict):
        issue("market_change", "expected_object_or_null")
        return None
    if not nonempty(change.get("source")):
        issue("market_change.source", "market_change_requires_source")
    try:
        monthly = decision_number(change.get("monthly_percent"))
    except ValueError:
        issue("market_change.monthly_percent", "monthly_percent_must_be_finite")
        return None
    if abs(monthly) > 2:
        issue("market_change.monthly_percent", "monthly_percent_over_2")
        return None
    if abs(monthly) > 1:
        warn("monthly_percent_over_1")
    return monthly


SELLER_CREDIT = re.compile(r"\b(?:concessions?|seller(?:['’]?s)?\s+(?:paid\s+)?(?:credits?|contributions?)|credits?\s+(?:to|from)\s+(?:the\s+)?"
                           r"(?:buyer|seller)|closing[\s-]+costs?|buy[\s-]?downs?)\b|补贴", re.I)


def read_comps(entries, index, subject, monthly, issue, warn):
    if not isinstance(entries, list):
        issue("comps", "expected_list")
        return {}
    comps, entered_ids = {}, set()
    for i, entry in enumerate(entries):
        path = f"comps[{i}]"
        if not isinstance(entry, dict):
            issue(path, "expected_object")
            continue
        reference = entry.get("id")
        known = nonempty(reference) and reference in index
        if not known:
            issue(f"{path}.id", "unknown_id", id=reference if isinstance(reference, str) else None)
        if nonempty(reference):
            if reference in entered_ids:
                issue(f"{path}.id", "duplicate_id", id=reference)
            entered_ids.add(reference)
        if entry.get("condition") not in (None, "A", "B", "C", "D"):
            issue(f"{path}.condition", "invalid_condition")
        for field in ("note", "use_anyway"):
            if entry.get(field) is not None and not isinstance(entry[field], str):
                issue(f"{path}.{field}", "expected_text")
        adjustments = entry.get("adjustments")
        if not isinstance(adjustments, list):
            issue(f"{path}.adjustments", "expected_list")
            adjustments = []
        amounts = []
        for j, item in enumerate(adjustments):
            item_path = f"{path}.adjustments[{j}]"
            if not isinstance(item, dict):
                issue(item_path, "expected_object")
                continue
            if not nonempty(item.get("reason")):
                issue(f"{item_path}.reason", "adjustment_requires_reason")
            try:
                amounts.append((j + 1, decision_number(item.get("amount"))))
            except ValueError:
                issue(f"{item_path}.amount", "adjustment_must_be_finite")
        if not known:
            continue
        group, record = index[reference]
        adjusted, time_amount, share = None, None, 0
        if group in COMPARABLE:
            price = record["net_price" if group == "closed" else "price_asked"]
            if group == "closed" and monthly is not None:
                time_amount = time_adjustment(price, monthly, (day(subject, "as_of") - day(record, "priced_on")).days)
            try:
                adjusted = decision_number(price + (time_amount or 0) + sum(amount for _, amount in amounts))
            except (ValueError, OverflowError):
                pass
            if adjusted is None or adjusted <= 0:
                issue(path, "adjusted_price_must_be_positive_and_finite", id=reference)
            for j, amount in amounts:
                if record.get("concessions") and amount < 0 and SELLER_CREDIT.search(str(adjustments[j - 1].get("reason") or "")):
                    issue(f"{path}.adjustments[{j - 1}]", "concession_already_deducted", id=reference)
                elif record.get("concessions") and amount == -record["concessions"]:
                    warn("adjustment_equals_concession_already_deducted", id=reference, adjustment=j)
                if abs(amount) > price * 0.10:
                    warn("individual_adjustment_over_10_percent", id=reference, adjustment=j)
            try:
                share = sum(abs(amount) for _, amount in amounts) / price
            except OverflowError:
                share = math.inf
            if share > 0.20:
                warn("absolute_adjustments_over_20_percent", id=reference)
        comps.setdefault(reference, {"group": group, "record": record, "entry": entry, "adjusted": adjusted,
                                     "time_amount": time_amount, "adjustment_share": share,
                                     "shift": sum(amount for _, amount in amounts)})
    return comps


def read_basis(plan, path, comps, index, issue):
    refs = plan.get("basis")
    if not isinstance(refs, list) or not refs:
        issue(f"{path}.basis", "expected_nonempty_list")
        return []
    resolved, seen, homes = [], set(), set()
    for reference in refs:
        if not nonempty(reference) or reference not in index:
            issue(f"{path}.basis", "unknown_id", id=reference if isinstance(reference, str) else None)
            continue
        if reference in seen:
            issue(f"{path}.basis", "duplicate_id", id=reference)
            continue
        seen.add(reference)
        if reference not in comps:
            issue(f"{path}.basis", "basis_not_in_comps", id=reference)
        group, record = index[reference]
        home = record.get("home")
        if path == "value" and home:
            if home in homes:
                issue(f"{path}.basis", "same_home_twice_in_basis", id=reference)
            homes.add(home)
        if path == "value" and record.get("kind", group) in ("active", "pending", "failed"):
            issue(f"{path}.basis", "asking_price_in_value_basis", id=reference, group=group)
        elif group not in (("closed",) if path == "value" else COMPARABLE):
            issue(f"{path}.basis", "basis_group_not_allowed", id=reference, group=group)
        elif reference in comps:
            resolved.append(comps[reference])
    return resolved


def positive_price(obj, field, path, issue):
    try:
        price = decision_number(obj.get(field))
        if price <= 0:
            raise ValueError
    except ValueError:
        issue(f"{path}.{field}", "price_must_be_positive_and_finite")
        return None
    return price


def check_scenarios(scenarios, seen_in_person, likely, issue):
    if not isinstance(scenarios, list):
        issue("what_if", "expected_list")
        return
    if not scenarios and not seen_in_person:
        issue("what_if", "unseen_home_requires_what_if")
    for i, scenario in enumerate(scenarios):
        path = f"what_if[{i}]"
        if not isinstance(scenario, dict):
            issue(path, "expected_object")
            continue
        if not nonempty(scenario.get("case")):
            issue(f"{path}.case", "case_required")
        if not nonempty(scenario.get("why")):
            issue(f"{path}.why", "why_required")
        change = scenario.get("change")
        if not isinstance(change, list) or len(change) != 2:
            issue(f"{path}.change", "requires_two_endpoints")
            continue
        try:
            low, high = map(decision_number, change)
        except ValueError:
            issue(f"{path}.change", "change_must_be_finite")
            continue
        if low > high:
            issue(f"{path}.change", "range_low_above_high")
        elif likely is not None and likely + low <= 0:
            issue(f"{path}.change", "resulting_value_must_be_positive")


def check_use_anyway(path, basis, issue):
    for comp in basis:
        required = [flag for flag in REVIEW_FLAGS if flag in comp["record"]["flags"]]
        if required and not nonempty(comp["entry"].get("use_anyway")):
            issue(f"{path}.basis", "basis_flag_requires_use_anyway", id=comp["record"]["listing_id"], flags=required)


def check_refused_price(price, basis, index, issue):
    """The price must have been asked for one of these homes, and none of them may have sold at it."""
    asked = set()
    for comp in basis:
        record = comp["record"]
        if comp["group"] == "failed" or "stale" in record["flags"] or record.get("price_cut"):
            tried = {record[field] for field in ("price_asked", "price_first_asked", "run_first_ask") if record.get(field)}
            asked |= tried | {ask + comp["shift"] for ask in tried}
    if asked and all(abs(ask - price) > price_step(price) for ask in asked):
        issue("refused.price", "refused_price_was_not_asked_for_these_homes", asked=sorted(asked))
    for comp in basis:
        record = comp["record"]
        for _, other in index.values():
            same = other is record or (record.get("home") and other.get("home") == record["home"])
            if (same and other.get("kind") == "closed" and (other.get("net_price") or 0) >= price
                    and not (record.get("listed") and other.get("priced_on") and other["priced_on"] < record["listed"])):
                issue("refused.basis", "a_buyer_paid_the_refused_price", id=other["listing_id"])


def check_basis_notes(basis, has_caveat, market_change, issue, warn):
    check_use_anyway("value", basis, issue)
    all_estimated = all("price_date_estimated" in comp["record"]["flags"] for comp in basis)
    for comp in basis:
        row = comp["record"]
        note = nonempty(comp["entry"].get("note"))
        optional = [flag for flag in EXPLAIN_FLAGS if flag in row["flags"]
                    and (flag != "price_date_estimated" or all_estimated)]
        if optional and not note and not comp["entry"].get("adjustments"):
            warn("unexplained_basis_flags", id=row["listing_id"], flags=optional)
    if len(basis) < 3 and not has_caveat:
        issue("value.basis", "fewer_than_three_sales_requires_caveat")
    if market_change is None and not has_caveat and any(comp["record"]["tier"] == "past_year" for comp in basis):
        warn("past_year_basis_without_market_change_or_caveat")


def compare_asking_prices(index, comps, prices, warn):
    for group, field, inclusive in (("failed", "high", True), ("active", "likely", False)):
        asks = [comp["adjusted"] for comp in comps.values() if comp["group"] == group and comp["adjusted"] is not None]
        price = prices.get(field)
        if asks and price is not None:
            smallest = min(asks)
            if price > smallest or (inclusive and price == smallest):
                code = ("high_at_or_above_lowest_failed_ask" if group == "failed"
                        else "likely_above_lowest_active_ask")
                warn(code)
    omitted = sorted(ref for ref, (group, row) in index.items() if ref not in comps and group in COMPARABLE
                     and ("same_building" in row["flags"] or (group == "closed" and row["tier"] == "recent")))
    if omitted:
        warn("same_building_or_recent_sales_omitted", count=len(omitted), ids=omitted)
    active = sorted((ref for ref, (group, _) in index.items() if group == "active" and ref not in comps),
                    key=lambda ref: index[ref][1]["price_asked"])
    if active:
        warn("active_records_omitted", count=len(active), ids=active)


def validate_decision(evidence, decision):
    index = evidence_index(evidence)
    problems, warnings = [], []

    def issue(path, code, **details):
        problems.append({"path": path, "code": code, **details})

    def warn(code, **details):
        warnings.append({"code": code, **details})

    if not isinstance(decision, dict):
        return {}, [{"path": "decision", "code": "expected_object"}], []
    if type(decision.get("broker_reviewed")) is not bool:
        issue("broker_reviewed", "expected_boolean")
    for field in ("caveats", "questions"):
        items = decision.get(field)
        if not isinstance(items, list) or any(not nonempty(item) for item in items):
            issue(field, "expected_list_of_text")
    has_caveat = isinstance(decision.get("caveats"), list) and any(map(nonempty, decision["caveats"]))
    if not any(group == "closed" for group, _ in index.values()):
        issue("evidence.groups", "no_closed_evidence")
    subject = evidence["subject"]
    change = decision.get("market_change")
    monthly = market_rate(change, issue, warn)
    comps = read_comps(decision.get("comps"), index, subject, monthly, issue, warn)
    value, prices = decision.get("value"), {}
    if not isinstance(value, dict):
        issue("value", "expected_object")
    else:
        for field in ("low", "likely", "high"):
            price = prices[field] = positive_price(value, field, "value", issue)
            if price is not None and price % price_step(price):
                issue(f"value.{field}", "false_precision", step=price_step(price))
        if not nonempty(value.get("why")):
            issue("value.why", "why_required")
        basis = read_basis(value, "value", comps, index, issue)
        check_basis_notes(basis, has_caveat, change, issue, warn)
        support = (support_for(basis) if basis and all(comp["adjusted"] and comp["adjusted"] > 0
                                                        for comp in basis) else None)
        check_value_numbers(prices, support, issue, warn)
    refused = decision.get("refused")
    if refused is not None:
        if not isinstance(refused, dict):
            issue("refused", "expected_object_or_null")
        else:
            price = positive_price(refused, "price", "refused", issue)
            if price is not None and prices.get("high") is not None and price <= prices["high"]:
                issue("refused.price", "refused_price_not_above_value_high")
            if not nonempty(refused.get("why")):
                issue("refused.why", "why_required")
            basis = read_basis(refused, "refused", comps, index, issue)
            check_use_anyway("refused", basis, issue)
            if price is not None:
                check_refused_price(price, basis, index, issue)
            if not any(comp["group"] == "failed" or "stale" in comp["record"]["flags"]
                       or comp["record"].get("price_cut") for comp in basis):
                issue("refused.basis", "failed_stale_or_price_cut_basis_required")
    check_scenarios(decision.get("what_if"), subject["seen_in_person"], prices.get("likely"), issue)
    compare_asking_prices(index, comps, prices, warn)
    if "fictional" not in subject["label"].casefold() and (dt.date.today() - day(subject, "as_of")).days > 14:
        warn("evidence_older_than_14_days")
    return {ref: comp for ref, comp in comps.items() if comp["group"] in COMPARABLE}, problems, warnings


COPY = {
    "en": {
        "title": "What is this home worth?", "prepared": "Prepared", "draft": "Draft for broker review",
        "value": "Estimated value", "likely": "Likely value", "good": "Well supported",
        "fair": "Fairly supported", "thin": "Thin evidence", "to": " to ", "missing": "Not provided",
        "support": "{count} {sales}. Agreement dates run from {start} to {end}. Adjusted prices range from {prices}.",
        "one_sale": "sale", "sales": "sales", "estimated_dates": "Close dates stand in for missing agreement dates.",
        "leave_out": "Leaving out any one sale moves the median to {prices}.",
        "ask_above": "The asking price of {ask} is {gap} above the range.",
        "ask_below": "The asking price of {ask} is {gap} below the range.",
        "ask_inside": "The asking price of {ask} is inside the range, {above} above its low end and {below} below its high end.",
        "refused": "The evidence does not support {price}.",
        "what_if": "What would change the number", "unseen": "The home's condition has not been checked in person.",
        "cases": "If an assumption is wrong", "case": "Scenario", "change": "Change in value", "result": "Resulting likely range", "why": "Why",
        "chart": "Prices compared", "chart_desc": "The shaded band is the value range. The vertical line marks likely value.",
        "chart_legend": "Dots show adjusted sales. Each short line starts at the recorded sale price. Diamonds show active asks, squares show asks under agreement, and crosses show failed asks.",
        "closed": "Closed", "active": "For sale", "pending": "Under agreement", "failed": "Did not sell",
        "basis_sales": "Sales behind the value", "other_sales": "Other sales looked at",
        "asking_table": "Homes for sale now and under agreement",
        "asking_note": "Asking prices are not used to set the value.",
        "failed_table": "Homes that did not sell at the asking price and homes with price cuts",
        "address": "Address", "layout": "Beds / baths", "sqft": "Sq ft", "agreed": "Agreement date",
        "estimated": "est.", "sold": "Sold price", "concessions": "Seller concessions",
        "adjustments": "Adjustments", "time": "Time adjustment", "adjusted": "Adjusted price",
        "condition": "Condition", "note": "Note", "status": "Status", "ask": "Ask", "first_ask": "First ask",
        "market_days": "Days on market across listings", "price_cut": "Price cut", "none": "None", "unlisted": "None listed",
        "review": "Caveats and questions", "caveats": "Caveats", "questions": "Questions",
        "thin_closed": "There are few comparable sales without sale restrictions in the available listing data.",
        "truncated": "The listing data reached the retrieval limit and may be incomplete.",
        "empty": "No homes to show.", "method": "Method",
        "method_intro": "The estimate uses comparable closed sales after subtracting reported seller concessions.",
        "method_adjust": "The analysis adjusts each sale for relevant differences from the subject home.",
        "method_time": "It also adjusts sale prices for market change since agreement, using this source",
        "method_end": "This is a comparative market analysis, not an appraisal.",
    },
    "zh": {
        "title": "这套房值多少？", "prepared": "报告日期", "draft": "草稿，待经纪人审核",
        "value": "估值", "likely": "最可能的价值", "good": "依据充分", "fair": "依据尚可", "thin": "依据有限",
        "to": "至", "missing": "未提供",
        "support": "参考了 {count} 笔成交。签约日期从 {start} 到 {end}。调整后价格为 {prices}。",
        "one_sale": "", "sales": "", "estimated_dates": "缺少签约日期时用过户日期估算。",
        "leave_out": "每次去掉一笔成交，中位数在 {prices} 之间。",
        "ask_above": "目前挂牌价为 {ask}，比估值上限高 {gap}。",
        "ask_below": "目前挂牌价为 {ask}，比估值下限低 {gap}。",
        "ask_inside": "目前挂牌价为 {ask}，在估值范围内，比下限高 {above}，比上限低 {below}。",
        "refused": "现有依据不支持 {price}。",
        "what_if": "哪些情况会改变估值", "unseen": "房屋状况还没有实地核实。",
        "cases": "如果假设不对", "case": "情况", "change": "估值变化", "result": "变化后的估值", "why": "原因",
        "chart": "价格对比", "chart_desc": "色带是估值区间，竖线是最可能的价值。",
        "chart_legend": "圆点是调整后的成交价，短线从原成交价起画。菱形是在售挂牌价，方块是已签约房源的挂牌价，叉号是未售房源的挂牌价。",
        "closed": "已成交", "active": "在售", "pending": "已签约", "failed": "未售",
        "basis_sales": "估值参考成交", "other_sales": "另行查看的成交",
        "asking_table": "在售和已签约房源", "asking_note": "估值不采用挂牌价。",
        "failed_table": "按挂牌价未售出的房源及降价房源",
        "address": "地址", "layout": "卧室／卫浴", "sqft": "平方英尺", "agreed": "签约日期",
        "estimated": "估算", "sold": "成交价", "concessions": "卖方补贴", "adjustments": "差异调整",
        "time": "市场变化调整", "adjusted": "调整后价格", "condition": "房况", "note": "备注",
        "status": "状态", "ask": "挂牌价", "first_ask": "首次挂牌价", "market_days": "历次挂牌累计天数",
        "price_cut": "降价金额", "none": "无", "unlisted": "无记录", "review": "限制与待核实问题", "caveats": "限制", "questions": "待核实问题",
        "thin_closed": "现有挂牌数据中，无交易限制的可比成交较少。",
        "truncated": "挂牌数据已达到获取上限，可能不完整。", "empty": "暂无房源。", "method": "估值方法",
        "method_intro": "估值参考已成交的可比房源，先从成交价中扣除已披露的卖方补贴。",
        "method_adjust": "再根据每套房与这套房的差异调整价格。",
        "method_time": "签约后的市场变化也计入调整，依据为",
        "method_end": "这是比较市场分析，不是正式评估。",
    },
}

STYLE = """
:root{color-scheme:light dark;--paper:#fbfaf7;--ink:#212a27;--muted:#495954;--line:#cad3ce;--accent:#176754;--wash:#dcebe2}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:1rem/1.55 system-ui,sans-serif;overflow-wrap:anywhere}
main{max-width:74rem;margin:auto;padding:clamp(1rem,4vw,3.5rem)}
header{border-bottom:1px solid var(--line);padding-bottom:1.5rem}
h1,h2,h3,p{margin:0 0 .6em}
h1{font-size:clamp(2rem,5vw,3.5rem);line-height:1.12;letter-spacing:-.025em}
h2{font-size:1.5rem;line-height:1.2}
h3{font-size:1.05rem}
section{margin-top:2.35rem}
.detail,.draft,figcaption{color:var(--muted)}
.draft{margin-top:.8rem;font-weight:650}
.value{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:1.25rem;
  border:2px solid var(--accent);background:var(--wash);border-radius:.55rem;padding:clamp(1rem,3vw,1.6rem)}
.value-number{color:var(--accent);font-size:clamp(2rem,5vw,3.25rem);font-weight:750;line-height:1.15}
.refused{border-inline-start:.2rem solid var(--accent);margin-top:1rem;padding-inline-start:.8rem}
.likely-line{stroke:var(--accent);stroke-width:1;stroke-dasharray:3 2;opacity:.75}
figure{margin:0}
svg{display:block;width:min(100%,35rem);height:auto;margin-top:.45rem}
svg text{fill:var(--ink);font-family:system-ui,sans-serif}
.guide{stroke:var(--line);stroke-width:1}
.band{fill:var(--wash)}
.mark{fill:var(--accent);stroke:var(--accent);stroke-width:1}
.mark.hollow{fill:var(--paper)}
.cut{fill:none;stroke:var(--muted);stroke-width:1.35}
.scroll{margin-top:1.4rem;max-width:100%;overflow:auto;border:1px solid var(--line);border-radius:.45rem}
.scroll:focus-visible{outline:2px solid var(--accent)}
table{width:100%;border-collapse:collapse;font-size:.9rem;overflow-wrap:normal}
caption{text-align:left;padding:.8rem;font-size:1.1rem;font-weight:700}
th,td{border-top:1px solid var(--line);text-align:left;vertical-align:top;padding:.6rem .72rem}
th:first-child,td:first-child{min-width:8.5rem}
th{word-break:keep-all}
td{overflow-wrap:break-word}
.figure{white-space:nowrap}
.wide{min-width:11rem}
td{font-variant-numeric:tabular-nums}
.empty{padding:.8rem;color:var(--muted)}
.adjustment+.adjustment{margin-top:.3rem}
ul{padding-inline-start:1.5rem}
@media(max-width:45rem){.value{grid-template-columns:minmax(0,1fr)}}
@media(prefers-color-scheme:dark){:root{--paper:#17221e;--ink:#edf3ef;--muted:#becfc7;--line:#546b60;--accent:#9addc2;--wash:#263e34}}
@media print{
  :root{color-scheme:light;--paper:#fff;--ink:#000;--muted:#222;--line:#888;--accent:#154f42;--wash:#e8f0ea}
  main{max-width:none;padding:0}
  .value,tr{break-inside:avoid} h2,h3,caption{break-after:avoid}
  svg{width:auto;max-width:100%;max-height:182mm;print-color-adjust:exact} figure{break-inside:avoid}
  .scroll{overflow:visible} th,td,th:first-child,td:first-child,.wide{min-width:0;padding:.28rem;font-size:.72rem}
  thead{display:table-header-group}
}
""".strip()


def place(record):
    unit = re.sub(rf"^\s*(?:{UNIT_PREFIX})?#?\s*", "", record.get("unit") or "", flags=re.I)
    return record["address"] + (f" #{unit}" if unit else "")


def chart_label(value, suffix=""):
    def columns(char):
        return 2 if unicodedata.east_asian_width(char) in ("F", "W") or char in "MW@%" else 1

    width = sum(map(columns, suffix))
    for index, char in enumerate(value):
        width += columns(char)
        if width > 44:
            return value[:index].rstrip() + "…" + suffix
    return value + suffix


def money(value):
    return "$" + (f"{value:,.0f}" if value == int(value) else f"{value:,.2f}")


def signed_money(value):
    if value == 0:
        return money(0)
    return ("+" if value > 0 else "−") + money(abs(value))


def display(value, words):
    return html.escape(str(value if value is not None else words["missing"]), quote=True)


def price_range(values, words, formatter=money):
    return words["to"].join(map(formatter, values))


def locate_comps(comps):
    places = defaultdict(set)
    for comp in comps.values():
        row = comp["record"]
        places[place(row)].add((key(row.get("city") or ""), zip_key(row.get("zip"))))
    result = {}
    for ref, comp in comps.items():
        row = comp["record"]
        address = place(row)
        locality = " ".join(part for part in (row.get("city"), row.get("zip")) if part)
        suffix = f", {locality}" if locality and len(places[address]) > 1 else ""
        result[ref] = comp | {"place": address, "locality": suffix}
    return result


def range_chart(comps, prices, words):
    low, likely, high = prices
    points = [low, likely, high]
    for comp in comps:
        if comp["group"] == "closed":
            points.extend((comp["adjusted"], comp["record"]["price_sold"]))
        else:
            points.append(comp["record"]["price_asked"])
    minimum, maximum = min(points), max(points)

    def x(price):
        return 16 + (price - minimum) / (maximum - minimum or 1) * 328

    height = len(comps) * 55
    svg = [f'<figure><figcaption>{words["chart_desc"]} {words["chart_legend"]}</figcaption>',
           f'<svg viewBox="0 0 360 {height}" role="img" aria-labelledby="chart-title chart-desc">',
           f'<title id="chart-title">{words["chart"]}</title><desc id="chart-desc">{words["chart_legend"]}</desc>',
           f'<rect class="band" x="{x(low):.2f}" y="0" width="{x(high) - x(low):.2f}" height="{height}"/>',
           f'<line class="likely-line" x1="{x(likely):.2f}" x2="{x(likely):.2f}" y1="0" y2="{height}"/>']
    for i, comp in enumerate(comps):
        group, row = comp["group"], comp["record"]
        converted = comp["adjusted"] if group == "closed" else row["price_asked"]
        y, mark = i * 55 + 42, x(converted)
        label = chart_label(comp["place"], comp["locality"])
        detail = f"{words[group]} · {money(converted)}"
        svg.append(f'<g><title>{display(comp["place"] + comp["locality"], words)} · {detail}</title>'
                   f'<text x="8" y="{y - 28}" font-size="12">{display(label, words)}</text>'
                   f'<text x="8" y="{y - 13}" font-size="12">{detail}</text>'
                   f'<line class="guide" x1="8" x2="352" y1="{y}" y2="{y}"/>')
        if group == "closed":
            svg.append(f'<line class="cut" x1="{x(row["price_sold"]):.2f}" x2="{mark:.2f}" y1="{y}" y2="{y}"/>'
                       f'<circle class="mark" cx="{mark:.2f}" cy="{y}" r="4"/>')
        elif group == "active":
            svg.append(f'<path class="mark hollow" d="M {mark:.2f} {y - 5} l 5 5 -5 5 -5 -5 z"/>')
        elif group == "pending":
            svg.append(f'<rect class="mark hollow" x="{mark - 4:.2f}" y="{y - 4}" width="8" height="8"/>')
        else:
            svg.append(f'<path class="cut" d="M {mark - 4:.2f} {y - 4} l 8 8 m 0 -8 l -8 8"/>')
        svg.append("</g>")
    return "\n".join([*svg, "</svg></figure>"])


NOWRAP = ("sqft", "agreed", "sold", "adjusted", "time", "ask", "first_ask", "price_cut", "change", "result")
WIDE = ("adjustments", "note", "why")


def table(title, headers, rows, words):
    classes = [' class="figure"' if name in NOWRAP else ' class="wide"' if name in WIDE else "" for name in headers]
    body = [f'<div class="scroll" role="region" aria-label="{display(title, words)}" tabindex="0">',
            f"<table><caption>{title}</caption><thead><tr>"]
    body.extend(f'<th scope="col">{words[field]}</th>' for field in headers)
    body.append("</tr></thead><tbody>")
    if not rows:
        body.append(f'<tr><td class="empty" colspan="{len(headers)}">{words["empty"]}</td></tr>')
    for values in rows:
        body.append("<tr>" + "".join(f"<td{style}>{value}</td>" for style, value in zip(classes, values)) + "</tr>")
    return "\n".join([*body, "</tbody></table></div>"])


def sale_table(title, comps, words):
    credits = any(comp["record"].get("concessions") for comp in comps)
    timed = any(comp["time_amount"] is not None for comp in comps)
    headers = ("address", "layout", "sqft", "agreed", "sold", *(("concessions",) if credits else ()), "adjustments",
               *(("time",) if timed else ()), "adjusted", "condition", "note")
    rows = []
    for comp in comps:
        row, entry = comp["record"], comp["entry"]
        agreed = row["priced_on"]
        if "price_date_estimated" in row["flags"]:
            agreed += f' ({words["estimated"]})'
        adjustments = [f'<div class="adjustment">{signed_money(item["amount"])} '
                       f'{display(item["reason"], words)}</div>' for item in entry["adjustments"]]
        values = (comp["place"] + comp["locality"],
                  f'{row.get("beds") if row.get("beds") is not None else words["missing"]} / '
                  f'{row.get("baths") if row.get("baths") is not None else words["missing"]}', row.get("sqft"), agreed,
                  money(row["price_sold"]))
        if credits:
            values += (money(row["concessions"]) if row.get("concessions") else words["unlisted"],)
        rows.append([*(display(value, words) for value in values), "".join(adjustments) or words["none"],
                     *((signed_money(comp["time_amount"] or 0),) if timed else ()), money(comp["adjusted"]), display(entry.get("condition"), words),
                     display(" ".join(filter(None, (entry.get("note"), entry.get("use_anyway")))) or None, words)])
    return table(title, headers, rows, words)


def asks_table(title, comps, words, cuts=False):
    headers = ("address", "status", "ask", "first_ask", "market_days")
    rows = []
    for comp in comps:
        row = comp["record"]
        values = (comp["place"] + comp["locality"], words[comp["group"]], money(row["price_asked"]),
                  money(row["run_first_ask"]), row["market_days"])
        if cuts:
            values += (money(row["price_cut"]) if row["price_cut"] else words["none"],)
        rows.append([display(value, words) for value in values])
    return table(title, headers + (("price_cut",) if cuts else ()), rows, words)


def asking_sentence(ask, low, high, words):
    if ask < low:
        return words["ask_below"].format(ask=money(ask), gap=money(low - ask))
    if ask > high:
        return words["ask_above"].format(ask=money(ask), gap=money(ask - high))
    return words["ask_inside"].format(ask=money(ask), above=money(ask - low), below=money(high - ask))


def value_card(subject, value, basis, prices, words):
    low, likely, high = prices
    stats = support_for(basis)
    dates = sorted(comp["record"]["priced_on"] for comp in basis)
    facts = words["support"].format(count=len(basis), sales=words["one_sale" if len(basis) == 1 else "sales"],
                                    start=dates[0], end=dates[-1], prices=price_range(stats["prices"], words))
    if any("price_date_estimated" in comp["record"]["flags"] for comp in basis):
        facts += " " + words["estimated_dates"]
    if stats["leave_one_out"]:
        facts += " " + words["leave_out"].format(prices=price_range(stats["leave_one_out"], words))
    ask = subject.get("current_ask")
    ask_html = f'<p>{asking_sentence(ask, low, high, words)}</p>' if ask is not None else ""
    return (f'<section><h2>{words["value"]}</h2><article class="value"><div>'
            f'<p class="detail">{words["likely"]}</p><p class="value-number">{money(likely)}</p>'
            f'<p><strong>{price_range((low, high), words)}</strong></p>'
            f'<p>{display(value["why"], words)}</p>{ask_html}</div>'
            f'<div><h3>{words[stats["level"]]}</h3><p>{facts}</p></div></article>')


def render(evidence, decision, comps, lang):
    words, subject = COPY[lang], evidence["subject"]
    comps = locate_comps(comps)
    language = "zh-Hans" if lang == "zh" else "en"
    label = display(subject["label"], words)
    output = [
        "<!doctype html>", f'<html lang="{language}"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
        f'<title>{label} · {words["title"]}</title><style>{STYLE}</style></head><body><main>',
        f'<header><h1>{label}</h1><p>{words["title"]}</p>'
        f'<p class="detail">{words["prepared"]} <time>{subject["as_of"]}</time></p>',
    ]
    if not decision["broker_reviewed"]:
        output.append(f'<p class="draft">{words["draft"]}</p>')
    value = decision["value"]
    prices = tuple(value[field] for field in ("low", "likely", "high"))
    basis = [comps[ref] for ref in value["basis"]]
    output.extend(("</header>", value_card(subject, value, basis, prices, words)))
    refused = decision.get("refused")
    if refused:
        output.append(f'<p class="refused"><strong>{words["refused"].format(price=money(refused["price"]))}</strong> '
                      f'{display(refused["why"], words)}</p>')
    output.append("</section>")
    if not subject["seen_in_person"] or decision["what_if"]:
        output.append(f'<section><h2>{words["what_if"]}</h2>')
        if not subject["seen_in_person"]:
            output.append(f'<p>{words["unseen"]}</p>')
        if decision["what_if"]:
            rows = [(display(item["case"], words), price_range(item["change"], words, signed_money),
                     price_range([Decimal(str(prices[1])) + Decimal(str(delta)) for delta in item["change"]], words), display(item["why"], words))
                    for item in decision["what_if"]]
            output.append(table(words["cases"], ("case", "change", "result", "why"), rows, words))
        output.append("</section>")
    chart_rows = [comp for group in COMPARABLE for comp in comps.values() if comp["group"] == group]
    output.extend((f'<section><h2>{words["chart"]}</h2>', range_chart(chart_rows, prices, words), "</section>"))
    output.append("<section>")
    output.append(sale_table(words["basis_sales"], basis, words))
    other_sales = [comp for ref, comp in comps.items() if comp["group"] == "closed" and ref not in value["basis"]]
    if other_sales:
        output.append(sale_table(words["other_sales"], other_sales, words))
    offered = [comp for comp in chart_rows if comp["group"] in ("active", "pending")]
    output.append(asks_table(words["asking_table"], offered, words))
    output.append(f'<p class="detail">{words["asking_note"]}</p>')
    failed = [comp for comp in chart_rows if comp["group"] == "failed" or comp["record"].get("price_cut")]
    output.append(asks_table(words["failed_table"], failed, words, cuts=True))
    output.append("</section>")
    if decision["caveats"] or decision["questions"] or evidence["thin"] or evidence.get("truncated"):
        output.append(f'<section><h2>{words["review"]}</h2>')
        for field in ("caveats", "questions"):
            if decision[field]:
                output.append(f'<h3>{words[field]}</h3><ul>')
                output.extend(f"<li>{display(item, words)}</li>" for item in decision[field])
                output.append("</ul>")
        if "closed" in evidence["thin"]:
            output.append(f'<p>{words["thin_closed"]}</p>')
        if evidence.get("truncated"):
            output.append(f'<p>{words["truncated"]}</p>')
        output.append("</section>")
    method = [words["method_intro"], words["method_adjust"]]
    if decision.get("market_change") is not None:
        source = display(decision["market_change"]["source"], words).rstrip("。. ")
        method.append(words["method_time"] + (" " if lang == "en" else "：") + source + ("." if lang == "en" else "。"))
    method.append(words["method_end"])
    output.append(f'<section><h2>{words["method"]}</h2><p>{" ".join(method)}</p></section>')
    return "\n".join([*output, "</main></body></html>", ""])


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise BadInput(message)


def parser():
    command = Parser(description=__doc__)
    commands = command.add_subparsers(dest="command", required=True)
    columns = commands.add_parser("columns", help="suggest a mapping from CSV headers")
    columns.add_argument("file")
    prep = commands.add_parser("prepare", help="classify listing evidence")
    prep.add_argument("--subject", required=True)
    prep.add_argument("--input", required=True, action="append")
    prep.add_argument("--mapping")
    retrieve = commands.add_parser("fetch", help="retrieve a RESO Web API listing collection")
    retrieve.add_argument("--subject", required=True)
    retrieve.add_argument("--base-url", required=True)
    retrieve.add_argument("--since")
    retrieve.add_argument("--max", type=int, default=1000)
    retrieve.add_argument("--fields")
    report = commands.add_parser("report", help="validate and render a broker decision")
    report.add_argument("--evidence", required=True)
    report.add_argument("--decision", required=True)
    report.add_argument("--lang", choices=("en", "zh"), default="en")
    for subcommand in (prep, retrieve, report):
        subcommand.add_argument("--out", required=True)
        subcommand.add_argument("--force", action="store_true")
    return command


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    token = os.environ.get("SALE_CMA_TOKEN") if argv and argv[0] == "fetch" else None
    try:
        args = parser().parse_args(argv)
        if args.command == "columns":
            headers, _ = csv_input(args.file, headers_only=True)
            print(json_text(suggest(headers)[0]), end="")
            return 0
        check_output(args.out, args.force)
        if args.command == "prepare":
            evidence = prepare(args.subject, args.input, args.mapping)
            write_output(args.out, json_text(evidence), args.force)
            print(shortlist(evidence), end="")
        elif args.command == "fetch":
            fetch(args)
        else:
            evidence, decision = read_json(args.evidence), read_json(args.decision)
            comps, problems, warnings = validate_decision(evidence, decision)
            if problems:
                print(json_text(problems), end="")
                return 1
            write_output(args.out, render(evidence, decision, comps, args.lang), args.force)
            print(json_text({"report": Path(args.out).name,
                             "status": "reviewed" if decision["broker_reviewed"] else "draft",
                             "warnings": warnings}), end="")
    except (ValueError, OSError, csv.Error, ArithmeticError, KeyError, TypeError) as error:
        if isinstance(error, OSError) and getattr(error, "filename", None):
            message = f"{Path(error.filename).name}: {error.strerror or 'file operation failed'}"
        elif isinstance(error, (KeyError, TypeError)):
            message = "invalid input structure; check the input files"
        else:
            message = str(error)
        print(" ".join(masked(message, token).split()) or "invalid input", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", newline="\n")
    sys.exit(main())
