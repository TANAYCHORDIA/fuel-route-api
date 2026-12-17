#!/usr/bin/env python3
"""Enrich the supplied fuel-price CSV with coordinates.

The assessment CSV has no latitude/longitude, only a highway-style address,
city and state. Bulk-geocoding ~7,500 addresses against the public Nominatim
server would breach its usage policy (max 1 req/s, no bulk geocoding), so
station coordinates are approximated offline by the centroid of their city
from the GeoNames US populated-places dump (CC-BY 4.0, geonames.org).

This is a one-off preprocessing step. The output (data/stations.csv) is
committed to the repo, so the running API never geocodes stations.

Usage:
    python scripts/enrich_stations.py [--geonames US.zip] [--input data/fuel-prices-for-be-assessment.csv]
"""
import argparse
import csv
import io
import re
import sys
import unicodedata
import urllib.request
import zipfile
from pathlib import Path

GEONAMES_URL = "https://download.geonames.org/export/dump/US.zip"
US_STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
)
# City/state pairs present in the CSV but absent from GeoNames populated places.
MANUAL_OVERRIDES = {
    ("willow beach", "AZ"): (35.874, -114.644),
    ("willington", "CT"): (41.891, -72.252),
    ("sault sainte marie", "MI"): (46.495, -84.345),
    ("dundee", "IL"): (42.104, -88.281),
    ("pueblo of acoma", "NM"): (35.039, -107.578),
    ("crescent", "PA"): (40.563, -80.230),
    ("alburgh", "VT"): (44.979, -73.303),
    ("baileyville", "ME"): (45.147, -67.422),
    ("s coffeyville", "OK"): (36.988, -95.622),
    ("hot springs national park", "AR"): (34.513, -93.052),
    ("derby", "VT"): (44.954, -72.131),
    ("corinth", "ME"): (44.938, -68.990),
    ("bronx", "NY"): (40.844, -73.864),
    ("jacumba", "CA"): (32.617, -116.188),
    ("east lyme", "CT"): (41.326, -72.227),
}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"[^a-z0-9 ]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\b(saint|st)\b", "st", text)
    text = re.sub(r"\b(fort|ft)\b", "ft", text)
    text = re.sub(r"\b(mount|mt)\b", "mt", text)
    return text


def load_geonames_cities(zip_bytes: bytes) -> dict:
    cities: dict = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        with zf.open("US.txt") as fh:
            for raw in fh:
                parts = raw.decode("utf-8").rstrip("\n").split("\t")
                if len(parts) < 15 or parts[6] != "P":  # populated places only
                    continue
                lat, lon, state = float(parts[4]), float(parts[5]), parts[10]
                pop = int(parts[14] or 0)
                for name in {parts[1], parts[2]}:
                    for key in {(norm(name), state), (norm(name).replace(" ", ""), state)}:
                        if key not in cities or pop > cities[key][2]:
                            cities[key] = (lat, lon, pop)
    return cities


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--geonames", help="Path to a local GeoNames US.zip (downloaded if omitted)")
    parser.add_argument("--input", default="data/fuel-prices-for-be-assessment.csv")
    parser.add_argument("--output", default="data/stations.csv")
    args = parser.parse_args()

    if args.geonames:
        zip_bytes = Path(args.geonames).read_bytes()
    else:
        print(f"Downloading {GEONAMES_URL} ...", file=sys.stderr)
        req = urllib.request.Request(GEONAMES_URL, headers={"User-Agent": "fuel-route-api-enrich/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            zip_bytes = resp.read()
    cities = load_geonames_cities(zip_bytes)

    with open(args.input, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))

    # Keep US rows only (the file also contains Canadian provinces), then
    # dedupe physical locations, keeping the cheapest price seen for each.
    best: dict = {}
    skipped_non_us = skipped_no_coords = 0
    for row in rows:
        state = row["State"].strip()
        if state not in US_STATES:
            skipped_non_us += 1
            continue
        city = row["City"].strip()
        hit = (
            cities.get((norm(city), state))
            or cities.get((norm(city).replace(" ", ""), state))
        )
        if hit:
            lat, lon, source = hit[0], hit[1], "geonames_city_centroid"
        elif (city.lower(), state) in MANUAL_OVERRIDES:
            lat, lon = MANUAL_OVERRIDES[(city.lower(), state)]
            source = "manual_override"
        else:
            skipped_no_coords += 1
            continue
        price = float(row["Retail Price"])
        key = (norm(row["Address"]), norm(city), state)
        record = {
            "opis_id": row["OPIS Truckstop ID"].strip(),
            "name": row["Truckstop Name"].strip(),
            "address": row["Address"].strip(),
            "city": city,
            "state": state,
            "price_per_gallon": f"{price:.4f}",
            "latitude": f"{lat:.6f}",
            "longitude": f"{lon:.6f}",
            "coordinate_source": source,
        }
        if key not in best or price < float(best[key]["price_per_gallon"]):
            best[key] = record

    records = sorted(best.values(), key=lambda r: (r["state"], r["city"], r["name"]))
    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(records[0].keys()))
        writer.writeheader()
        writer.writerows(records)

    print(
        f"input rows={len(rows)} non-US skipped={skipped_non_us} "
        f"no-coords skipped={skipped_no_coords} stations written={len(records)} -> {args.output}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
