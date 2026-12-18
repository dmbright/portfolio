#!/usr/bin/env python3
"""
Fetches the latest San Francisco public micro-amenity datasets directly from DataSF (data.sf.gov)
Socrata SODA JSON APIs and regenerates public/sf_amenities.js.

Only overwrites public/sf_amenities.js if the underlying amenities or intersections changed,
avoiding empty commits when scheduled via GitHub Actions.
"""

import json
import math
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_JS_PATH = os.path.join(REPO_ROOT, "public", "sf_amenities.js")

SUFFIX_EXPAND = {
    "ST": "Street",
    "AVE": "Avenue",
    "BLVD": "Boulevard",
    "DR": "Drive",
    "RD": "Road",
    "WAY": "Way",
    "CT": "Court",
    "PL": "Place",
    "TER": "Terrace",
    "LN": "Lane",
    "CIR": "Circle",
    "ALY": "Alley",
    "HWY": "Highway",
}


def fetch_json(url: str) -> list:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "SF-Public-Amenities-Updater/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8"))


def in_sf_bounds(lat: float, lon: float) -> bool:
    return 37.68 <= lat <= 37.84 and -122.53 <= lon <= -122.35


def dist_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return math.hypot((lat1 - lat2) * 111139.0, (lon1 - lon2) * 88000.0)


def is_truthy_flag(val) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val == 1
    return str(val or "").strip().lower() in ("1", "true", "yes")


def parse_library_hours(notes: str) -> dict:
    day_map = {
        "sunday": "0",
        "monday": "1",
        "tuesday": "2",
        "wednesday": "3",
        "thursday": "4",
        "friday": "5",
        "saturday": "6",
    }
    schedule = {}
    if not notes:
        return schedule
    matches = re.findall(r'"([A-Za-z]+):(\d{2}:\d{2})-(\d{2}:\d{2})"', notes)
    for day_name, open_t, close_t in matches:
        d_idx = day_map.get(day_name.lower())
        if d_idx is not None:
            schedule[d_idx] = [open_t, close_t]
    return schedule


def format_hhmm(hhmm: str) -> str:
    if not hhmm:
        return ""
    parts = hhmm.split(":")
    h = int(parts[0])
    m = int(parts[1]) if len(parts) > 1 else 0
    if h == 0 and m == 0:
        return "12:00 AM"
    if h == 24:
        return "11:59 PM"
    ampm = "AM" if h < 12 else "PM"
    h12 = h % 12
    if h12 == 0:
        h12 = 12
    return f"{h12}:{m:02d} {ampm}" if m else f"{h12} {ampm}"


def summarize_library_hours(schedule: dict) -> str:
    if not schedule:
        return "Check SFPL branch hours"
    mon = schedule.get("1", ["10:00", "18:00"])
    sun = schedule.get("0", ["13:00", "17:00"])
    return f"Daily (Mon {format_hhmm(mon[0])}–{format_hhmm(mon[1])}, Sun {format_hhmm(sun[0])}–{format_hhmm(sun[1])})"


def expand_street_name(raw: str) -> str:
    s = (raw or "").split("\\")[0].split("|")[0].strip()
    if not s:
        return ""
    s = re.sub(r"\b0+(\d+)", r"\1", s)
    parts = s.split()
    out = []
    for i, p in enumerate(parts):
        up = p.upper()
        if i == len(parts) - 1 and up in SUFFIX_EXPAND:
            out.append(SUFFIX_EXPAND[up])
        elif re.match(r"^\d+(ST|ND|RD|TH)$", up):
            out.append(up.lower())
        else:
            out.append(p.title())
    res = " ".join(out)
    return res[:1].upper() + res[1:] if res else ""


def build_payload() -> dict:
    print("Fetching wfq4-upmv (Bathrooms & Water Fountains + Libraries)...")
    bw_rows = fetch_json("https://data.sf.gov/resource/wfq4-upmv.json?$limit=5000")

    print("Fetching 5buk-jp7b (SF Public Works Trash Can Locations)...")
    trash_rows = fetch_json("https://data.sf.gov/resource/5buk-jp7b.json?$limit=10000")

    print("Fetching e3jj-mbb3 (SF Rec & Park Benches, Trash Cans & Fountains)...")
    rpd_where = urllib.parse.quote(
        "asset_type in('Bench','Trash Can','Picnic Table','Table','Drinking Fountain')"
    )
    rpd_rows = fetch_json(
        f"https://data.sf.gov/resource/e3jj-mbb3.json?$limit=25000&$where={rpd_where}"
    )

    print(
        f"Fetched rows -> wfq4-upmv: {len(bw_rows)}, 5buk-jp7b: {len(trash_rows)}, e3jj-mbb3: {len(rpd_rows)}"
    )

    rec_reference = []
    for r in bw_rows:
        try:
            lat = float(r.get("latitude"))
            lon = float(r.get("longitude"))
        except (ValueError, TypeError):
            continue
        if not in_sf_bounds(lat, lon):
            continue
        if r.get("source") == "rec" and r.get("park"):
            rec_reference.append(
                {
                    "lat": lat,
                    "lon": lon,
                    "park": str(r["park"]).strip(),
                    "neighborhood": str(r.get("analysis_neighborhood") or "").strip(),
                    "address": str(r.get("address") or "").strip(),
                    "hours_open": str(r.get("public_access_hours_open") or "")[:5] or "08:00",
                    "hours_close": str(r.get("public_access_hours_close") or "")[:5] or "20:00",
                }
            )

    prop_to_info = {}
    for r in rpd_rows:
        pid = str(r.get("property_id") or "").strip()
        if not pid or pid in prop_to_info:
            continue
        try:
            lat = float(r.get("latitude"))
            lon = float(r.get("longitude"))
        except (ValueError, TypeError):
            continue
        if not in_sf_bounds(lat, lon) or not rec_reference:
            continue
        best = min(rec_reference, key=lambda ref: dist_meters(lat, lon, ref["lat"], ref["lon"]))
        if dist_meters(lat, lon, best["lat"], best["lon"]) <= 240.0:
            prop_to_info[pid] = best

    street_ref = []
    for r in trash_rows:
        try:
            lat = float(r.get("latitude"))
            lon = float(r.get("longitude"))
        except (ValueError, TypeError):
            continue
        if in_sf_bounds(lat, lon) and r.get("analysis_neighborhood"):
            street_ref.append(
                {
                    "lat": lat,
                    "lon": lon,
                    "neighborhood": str(r["analysis_neighborhood"]).strip(),
                    "street": str(r.get("onstreet") or r.get("objectdescription") or "").strip(),
                }
            )

    rpd_fountain_by_coord = {}
    for r in rpd_rows:
        if r.get("asset_type") == "Drinking Fountain":
            try:
                lat = round(float(r.get("latitude")), 4)
                lon = round(float(r.get("longitude")), 4)
                rpd_fountain_by_coord[(lat, lon)] = r.get("asset_id") or r.get("objectid")
            except (ValueError, TypeError):
                pass

    amenities = []
    source_label_map = {
        "rec": "SF Recreation & Parks",
        "pit_stop": "SF Public Works (Pit Stop)",
        "port": "Port of San Francisco",
        "puc": "SFPUC (DrinkTap)",
        "library": "SF Public Library (SFPL)",
    }

    for r in bw_rows:
        try:
            lat = float(r.get("latitude"))
            lon = float(r.get("longitude"))
        except (ValueError, TypeError):
            continue
        if not in_sf_bounds(lat, lon):
            continue

        src = str(r.get("source") or "").strip()
        res_type = str(r.get("resource_type") or "").strip()
        uid = str(r.get("uid") or "").strip()
        name = str(r.get("name") or "").strip()
        address = str(r.get("address") or "").strip()
        park = str(r.get("park") or "").strip()
        neighborhood = str(r.get("analysis_neighborhood") or "").strip()
        access = str(r.get("access") or "publicly_accessible").strip()
        days = str(r.get("public_access_days") or "Daily").strip()
        h_open = str(r.get("public_access_hours_open") or "").strip()[:5]
        h_close = str(r.get("public_access_hours_close") or "").strip()[:5]
        notes = str(r.get("notes") or "").strip()

        if src == "library":
            lib_sched = parse_library_hours(notes)
            amenities.append(
                {
                    "id": f"sfpl-{uid}",
                    "uid": uid,
                    "name": name,
                    "categories": ["bathroom", "water_fountain", "garbage_can", "bench"],
                    "primaryType": "library_hub",
                    "isLibrary": True,
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "address": address.title() if address.isupper() else address,
                    "park": park,
                    "neighborhood": neighborhood or "San Francisco",
                    "sourceCode": "library",
                    "agency": "SF Public Library (SFPL)",
                    "datasetId": "wfq4-upmv",
                    "secondaryDatasetId": "nc68-ngbr",
                    "datasetName": "SF Public Bathrooms & Water Fountains / SFPL Facilities",
                    "access": "publicly_accessible",
                    "days": "Daily",
                    "hoursOpen": "",
                    "hoursClose": "",
                    "librarySchedule": lib_sched,
                    "hoursText": summarize_library_hours(lib_sched),
                    "features": [
                        "Indoor Public Restroom",
                        "Drinking Water Fountain",
                        "Public Seating & Study Tables",
                        "Indoor Trash & Recycling Bins",
                        "ADA Accessible",
                    ],
                    "subtypes": {
                        "waterFountain": True,
                        "bottleFiller": is_truthy_flag(r.get("bottle_filler")),
                        "dogFountain": False,
                        "jugFiller": False,
                    },
                    "notes": "Public library branch providing public restrooms, drinking water, indoor seating, and trash/recycling bins when open.",
                }
            )
            continue

        if res_type == "out_of_service":
            cat = "bathroom" if "restroom" in name.lower() or "toilet" in name.lower() else "water_fountain"
            out_of_service = True
        elif res_type == "restroom":
            cat = "bathroom"
            out_of_service = False
        else:
            cat = "water_fountain"
            out_of_service = False

        features = []
        if cat == "water_fountain":
            if is_truthy_flag(r.get("water_fountain")):
                features.append("Drinking Bubbler")
            if is_truthy_flag(r.get("bottle_filler")):
                features.append("Bottle Filler")
            if is_truthy_flag(r.get("dog_fountain")):
                features.append("Dog Bowl")
            if is_truthy_flag(r.get("jug_filler")):
                features.append("Jug Filler")
            if not features:
                features.append("Drinking Water")
        else:
            if src == "pit_stop":
                features.extend(["Staffed Pit Stop / APT Toilet", "Handwashing & Dog Waste Bags"])
            elif src == "rec":
                features.append("Park Public Restroom")
            elif src == "port":
                features.append("Waterfront Public Restroom")
            else:
                features.append("Public Restroom")

        if access == "limited_access":
            features.append("Facility Access Hours Apply")

        if out_of_service:
            hours_text = "Out of Service"
        elif h_open and h_close:
            if h_open == "00:00" and h_close == "24:00":
                hours_text = f"{days} · Open 24 Hours"
            else:
                hours_text = f"{days} · {format_hhmm(h_open)} – {format_hhmm(h_close)}"
        elif days == "Special Events":
            hours_text = "Special Events Only"
        else:
            hours_text = "Daily · 24/7 or Park Hours"

        rpd_asset_id = rpd_fountain_by_coord.get((round(lat, 4), round(lon, 4)))

        amenities.append(
            {
                "id": f"bw-{uid}",
                "uid": uid,
                "rpdAssetId": rpd_asset_id,
                "name": name,
                "categories": [cat],
                "primaryType": cat,
                "isLibrary": False,
                "outOfService": out_of_service,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "address": address,
                "park": park,
                "neighborhood": neighborhood or "San Francisco",
                "sourceCode": src,
                "agency": source_label_map.get(src, "City of San Francisco"),
                "datasetId": "wfq4-upmv",
                "datasetName": "SF Public Bathrooms and Water Fountains",
                "access": access,
                "days": days,
                "hoursOpen": h_open,
                "hoursClose": h_close,
                "hoursText": hours_text,
                "features": features,
                "subtypes": {
                    "waterFountain": is_truthy_flag(r.get("water_fountain")),
                    "bottleFiller": is_truthy_flag(r.get("bottle_filler")),
                    "dogFountain": is_truthy_flag(r.get("dog_fountain")),
                    "jugFiller": is_truthy_flag(r.get("jug_filler")),
                },
                "notes": notes if not notes.startswith("opening_hours") else "",
            }
        )

    for r in trash_rows:
        if str(r.get("removeddate") or "").strip():
            continue
        try:
            lat = float(r.get("latitude"))
            lon = float(r.get("longitude"))
        except (ValueError, TypeError):
            continue
        if not in_sf_bounds(lat, lon):
            continue

        obj_code = str(r.get("objectcode") or "").strip()
        recology_id = str(r.get("recologyid") or "").strip()
        desc = str(r.get("objectdescription") or "").strip()
        clean_desc = desc.replace("| CCAN", "").strip()
        can_type = str(r.get("cantype") or "Standard Sidewalk Receptacle").strip().title()
        can_color = str(r.get("cancolor") or "").strip()
        corner = str(r.get("streetcorner") or "").strip()
        neighborhood = str(r.get("analysis_neighborhood") or "San Francisco").strip()

        features = ["24/7 Sidewalk Access", can_type]
        if corner:
            features.append(f"{corner} Corner")
        if can_color:
            features.append(f"{can_color} Bin")

        amenities.append(
            {
                "id": f"dpw-{obj_code or r.get('objectid')}",
                "uid": obj_code,
                "recologyId": recology_id,
                "name": f"Street Trash Can ({clean_desc.title() if clean_desc.isupper() else clean_desc})",
                "categories": ["garbage_can"],
                "primaryType": "garbage_can",
                "isLibrary": False,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "address": clean_desc.title() if clean_desc.isupper() else clean_desc,
                "park": "",
                "neighborhood": neighborhood,
                "sourceCode": "dpw",
                "agency": "SF Public Works / Recology",
                "datasetId": "5buk-jp7b",
                "datasetName": "Trash Can Locations (SF Public Works)",
                "access": "publicly_accessible",
                "days": "Daily",
                "hoursOpen": "00:00",
                "hoursClose": "24:00",
                "hoursText": "Daily · Open 24 Hours",
                "features": features,
                "notes": f"Object Code: {obj_code} · Recology ID: {recology_id}" if recology_id else f"Object Code: {obj_code}",
            }
        )

    for r in rpd_rows:
        asset_type = str(r.get("asset_type") or "").strip()
        if asset_type not in ("Bench", "Trash Can", "Picnic Table", "Table"):
            continue
        try:
            lat = float(r.get("latitude"))
            lon = float(r.get("longitude"))
        except (ValueError, TypeError):
            continue
        if not in_sf_bounds(lat, lon):
            continue

        asset_id = str(r.get("asset_id") or r.get("objectid") or "").strip()
        facility_id = str(r.get("facility_id") or "").strip()
        prop_id = str(r.get("property_id") or "").strip()
        subtype = str(r.get("asset_subtype") or "").strip()

        park_info = prop_to_info.get(prop_id)
        if park_info:
            park_name = park_info["park"]
            neighborhood = park_info["neighborhood"]
            address = park_info["address"]
            h_open = park_info["hours_open"] or "05:00"
            h_close = park_info["hours_close"] or "24:00"
        else:
            nearest_st = (
                min(street_ref, key=lambda s: dist_meters(lat, lon, s["lat"], s["lon"]))
                if street_ref
                else {"neighborhood": "San Francisco", "street": ""}
            )
            park_name = "SF Rec & Park Grounds"
            neighborhood = nearest_st["neighborhood"]
            address = nearest_st["street"].title() if nearest_st["street"].isupper() else nearest_st["street"]
            h_open = "05:00"
            h_close = "24:00"

        if asset_type == "Trash Can":
            cat = "garbage_can"
            label = f"{park_name} Trash Can" if park_name != "SF Rec & Park Grounds" else f"Park Trash Can #{asset_id}"
            features = ["Park Receptacle"]
            if subtype:
                features.append(subtype)
            if park_name and park_name != "SF Rec & Park Grounds":
                features.append(park_name)
        else:
            cat = "bench"
            is_table = asset_type in ("Picnic Table", "Table") or subtype == "Picnic Table"
            seat_kind = "Picnic Table" if is_table else ("Memorial Bench" if subtype == "Memorial" else "Park Bench")
            label = f"{park_name} {seat_kind}" if park_name != "SF Rec & Park Grounds" else f"{seat_kind} #{asset_id}"
            features = [seat_kind]
            if park_name and park_name != "SF Rec & Park Grounds":
                features.append(park_name)

        amenities.append(
            {
                "id": f"rpd-{asset_id}",
                "uid": f"RPD-{asset_id}",
                "rpdAssetId": asset_id,
                "facilityId": facility_id,
                "propertyId": prop_id,
                "name": label,
                "categories": [cat],
                "primaryType": cat,
                "seatingKind": "picnic_table" if (cat == "bench" and ("Picnic" in label or asset_type == "Table")) else ("bench" if cat == "bench" else ""),
                "isLibrary": False,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "address": address,
                "park": park_name if park_name != "SF Rec & Park Grounds" else "",
                "neighborhood": neighborhood or "San Francisco",
                "sourceCode": "rpd",
                "agency": "SF Recreation & Parks",
                "datasetId": "e3jj-mbb3",
                "datasetName": "Assets Maintained by the Recreation and Parks Dept",
                "access": "publicly_accessible",
                "days": "Daily",
                "hoursOpen": h_open,
                "hoursClose": h_close,
                "hoursText": f"Daily · {format_hhmm(h_open)} – {format_hhmm(h_close)} (Park Hours)",
                "features": features,
                "notes": f"Rec & Park Asset #{asset_id}" + (f" ({subtype})" if subtype else ""),
            }
        )

    intersections_map = {}
    for r in trash_rows:
        if str(r.get("removeddate") or "").strip():
            continue
        try:
            lat = float(r.get("latitude"))
            lon = float(r.get("longitude"))
        except (ValueError, TypeError):
            continue
        if not in_sf_bounds(lat, lon):
            continue
        s1 = expand_street_name(r.get("onstreet") or "")
        s2 = expand_street_name(r.get("fromstreet") or "")
        if s1 and s2 and s1.lower() != s2.lower():
            key = tuple(sorted([s1.lower(), s2.lower()]))
            if key not in intersections_map:
                intersections_map[key] = {
                    "label": f"{s1} and {s2}",
                    "neighborhood": str(r.get("analysis_neighborhood") or "").strip(),
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                }

    seen_places = set()
    for a in amenities:
        place_name = a.get("name") if a.get("isLibrary") else a.get("park")
        if place_name and place_name not in seen_places:
            seen_places.add(place_name)
            intersections_map[("place", place_name.lower())] = {
                "label": place_name,
                "neighborhood": a.get("neighborhood") or "",
                "lat": a["lat"],
                "lon": a["lon"],
            }

    intersections_list = list(intersections_map.values())

    counts = {
        "totalRecords": len(amenities),
        "bathroom": sum(1 for a in amenities if "bathroom" in a["categories"]),
        "water_fountain": sum(1 for a in amenities if "water_fountain" in a["categories"]),
        "garbage_can": sum(1 for a in amenities if "garbage_can" in a["categories"]),
        "bench": sum(1 for a in amenities if "bench" in a["categories"]),
        "libraries": sum(1 for a in amenities if a.get("isLibrary")),
        "intersectionsIndexed": len(intersections_list),
    }

    return {
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "portalDomain": "https://data.sf.gov",
        "counts": counts,
        "intersections": intersections_list,
        "datasets": {
            "wfq4-upmv": {
                "id": "wfq4-upmv",
                "title": "San Francisco Public Bathrooms and Water Fountains",
                "portalUrl": "https://data.sf.gov/d/wfq4-upmv",
                "apiUrl": "https://data.sf.gov/resource/wfq4-upmv.json",
                "department": "DataSF / SF Rec & Park / Public Works / SFPUC / Port / SFPL",
                "feedbackNote": "Use SF 311 for physical maintenance/out-of-order reports, or 'Contact Dataset Owner' on DataSF (wfq4-upmv) / support@datasf.org for dataset coordinate or metadata errors.",
                "sf311Category": "Public Restroom / Drinking Fountain Issue",
                "sf311Url": "https://sf311.org/",
            },
            "5buk-jp7b": {
                "id": "5buk-jp7b",
                "title": "Trash Can Locations (SF Public Works)",
                "portalUrl": "https://data.sf.gov/d/5buk-jp7b",
                "apiUrl": "https://data.sf.gov/resource/5buk-jp7b.json",
                "department": "San Francisco Public Works (DPW) & Recology",
                "feedbackNote": "Report missing, damaged, or overflowing sidewalk trash cans via SF 311 (referencing the CAN- object code & Recology ID) or report dataset errors via DataSF's 'Contact Dataset Owner' on 5buk-jp7b.",
                "sf311Category": "Street and Sidewalk Cleaning / Public Trash Can",
                "sf311Url": "https://sf311.org/",
            },
            "e3jj-mbb3": {
                "id": "e3jj-mbb3",
                "title": "Assets Maintained by the Recreation and Parks Department",
                "portalUrl": "https://data.sf.gov/d/e3jj-mbb3",
                "apiUrl": "https://data.sf.gov/resource/e3jj-mbb3.json",
                "department": "SF Recreation and Parks Department (RPD)",
                "feedbackNote": "Report missing or broken park benches and park trash cans via SF 311 Park Maintenance (referencing RPD Asset ID) or via 'Contact Dataset Owner' on DataSF (e3jj-mbb3).",
                "sf311Category": "Park Maintenance / Rec and Park Asset Issue",
                "sf311Url": "https://sf311.org/",
            },
            "nc68-ngbr": {
                "id": "nc68-ngbr",
                "title": "City Facilities - Public Library Jurisdiction or Leased",
                "portalUrl": "https://data.sf.gov/d/nc68-ngbr",
                "apiUrl": "https://data.sf.gov/resource/nc68-ngbr.json",
                "department": "San Francisco Public Library (SFPL) / GSA",
                "feedbackNote": "Verify live holiday/branch closures on sfpl.org/locations or report facility dataset discrepancies on DataSF (nc68-ngbr).",
                "sf311Category": "Library Facility Feedback",
                "sf311Url": "https://sfpl.org/locations",
            },
        },
        "amenities": amenities,
    }


def load_existing_payload(path: str):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        text = f.read().strip()
    prefix = "window.SF_AMENITIES_DATA = "
    if text.startswith(prefix):
        text = text[len(prefix) :]
    if text.endswith(";"):
        text = text[:-1]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def compute_refresh_entry(existing, new_payload: dict) -> dict:
    """Compute human-readable category deltas (e.g., '+3 water fountains, -1 bench') between snapshots."""
    date_str = new_payload["generatedAt"]
    new_counts = new_payload["counts"]

    if not existing or not existing.get("counts"):
        return {
            "date": date_str,
            "totalRecords": new_counts["totalRecords"],
            "summary": f"Initial DataSF snapshot ({new_counts['totalRecords']:,} amenities)",
            "deltas": {},
        }

    old_counts = existing["counts"]
    cat_labels = [
        ("bathroom", "bathroom", "bathrooms"),
        ("water_fountain", "water fountain", "water fountains"),
        ("garbage_can", "trash can", "trash cans"),
        ("bench", "bench", "benches"),
        ("libraries", "library", "libraries"),
    ]

    deltas = {}
    parts = []
    for key, singular, plural in cat_labels:
        diff = new_counts.get(key, 0) - old_counts.get(key, 0)
        deltas[key] = diff
        if diff != 0:
            sign = "+" if diff > 0 else ""
            label = singular if abs(diff) == 1 else plural
            parts.append(f"{sign}{diff} {label}")

    if not parts:
        # Metadata/coordinates changed without net category count changes
        old_by_id = {a["id"]: a for a in existing.get("amenities", [])}
        new_by_id = {a["id"]: a for a in new_payload.get("amenities", [])}
        added = len(set(new_by_id) - set(old_by_id))
        removed = len(set(old_by_id) - set(new_by_id))
        updated = sum(1 for k in set(new_by_id) & set(old_by_id) if new_by_id[k] != old_by_id[k])
        summary_bits = []
        if added:
            summary_bits.append(f"+{added} added")
        if removed:
            summary_bits.append(f"-{removed} removed")
        if updated:
            summary_bits.append(f"{updated} updated")
        summary = ", ".join(summary_bits) if summary_bits else "Metadata refreshed"
    else:
        summary = ", ".join(parts)

    return {
        "date": date_str,
        "totalRecords": new_counts["totalRecords"],
        "summary": summary,
        "deltas": deltas,
    }


def main():
    new_payload = build_payload()
    existing = load_existing_payload(OUT_JS_PATH)

    if existing and (
        existing.get("amenities") == new_payload["amenities"]
        and existing.get("intersections") == new_payload["intersections"]
    ):
        print("No changes detected in DataSF amenities or intersections. Skipping write.")
        return

    prior_log = (existing or {}).get("refreshLog") or []
    entry = compute_refresh_entry(existing, new_payload)
    new_payload["refreshLog"] = [entry] + prior_log[:29]

    with open(OUT_JS_PATH, "w", encoding="utf-8") as f:
        f.write("window.SF_AMENITIES_DATA = ")
        json.dump(new_payload, f, separators=(",", ":"))
        f.write(";\n")

    print("Updated", OUT_JS_PATH, "with counts:", json.dumps(new_payload["counts"]), "diff:", entry["summary"])


if __name__ == "__main__":
    main()
