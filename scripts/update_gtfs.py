import csv
import io
import json
import os
import zipfile
from collections import defaultdict
from pathlib import Path

import requests

# Offizieller GTFS-Datensatz
GTFS_URL = os.environ.get(
    "GTFS_URL",
    "https://data.opentransportdata.swiss/dataset/"
    "3d2c18f9-9ef1-463f-a249-5c67604efd74/"
    "resource/f93acb8c-f088-4063-9320-58bd56c84179/"
    "download/gtfs_fp2026_20261202.zip"
)

OUTPUT = Path("data")
OUTPUT.mkdir(exist_ok=True)

ZIP_PATH = Path("/tmp/schweiz_gtfs.zip")

print("Lade Schweizer Fahrplandaten ...")

with requests.get(GTFS_URL, stream=True, timeout=600) as response:
    response.raise_for_status()

    with ZIP_PATH.open("wb") as file:
        for chunk in response.iter_content(1024 * 1024):
            if chunk:
                file.write(chunk)

print("Download abgeschlossen.")

z = zipfile.ZipFile(ZIP_PATH)


def rows(filename):
    with z.open(filename) as raw:
        with io.TextIOWrapper(
            raw, encoding="utf-8-sig", newline=""
        ) as text:
            yield from csv.DictReader(text)


# Region Bern
def in_bern(stop):
    try:
        lat = float(stop["stop_lat"])
        lon = float(stop["stop_lon"])
        return 46.75 <= lat <= 47.15 and 7.05 <= lon <= 7.85
    except (ValueError, KeyError):
        return False


# Haltestellen und Haltekanten
stops = {}

for stop in rows("stops.txt"):
    if in_bern(stop):
        stops[stop["stop_id"]] = {
            "name": stop["stop_name"],
            "platform": stop.get("platform_code", ""),
            "lat": float(stop["stop_lat"]),
            "lon": float(stop["stop_lon"])
        }

print("Haltestellen/Haltekanten:", len(stops))


# Linien
routes = {}

for route in rows("routes.txt"):
    routes[route["route_id"]] = {
        "line": route.get("route_short_name", ""),
        "agency": route.get("agency_id", "")
    }


# Fahrten
trips = {}

for trip in rows("trips.txt"):
    trips[trip["trip_id"]] = {
        "route": trip["route_id"],
        "service": trip["service_id"],
        "direction": trip.get("direction_id", ""),
        "headsign": trip.get("trip_headsign", ""),
        "shape": trip.get("shape_id", "")
    }

print("Fahrten eingelesen:", len(trips))


# Kalender
calendar = {}

if "calendar.txt" in z.namelist():
    for row in rows("calendar.txt"):
        calendar[row["service_id"]] = row


# Kalenderausnahmen
exceptions = defaultdict(list)

if "calendar_dates.txt" in z.namelist():
    for row in rows("calendar_dates.txt"):
        exceptions[row["service_id"]].append({
            "date": row["date"],
            "type": row["exception_type"]
        })


# Haltezeiten
print("Verarbeite Haltezeiten ...")

services = defaultdict(dict)
count = 0

for row in rows("stop_times.txt"):
    stop_id = row["stop_id"]

    if stop_id not in stops:
        continue

    trip_id = row["trip_id"]
    trip = trips.get(trip_id)

    if not trip:
        continue

    route = routes.get(trip["route"], {})
    line = route.get("line", "")

    if not line:
        continue

    services[stop_id][trip_id] = {
        "line": line,
        "agency": route.get("agency", ""),
        "service": trip["service"],
        "direction": trip["direction"],
        "headsign": trip["headsign"],
        "shape": trip["shape"],
        "arrival": row.get("arrival_time", ""),
        "departure": row.get("departure_time", ""),
        "sequence": row.get("stop_sequence", "")
    }

    count += 1

print("Relevante Haltezeiteneinträge:", count)


# Kompakten Datensatz erstellen
result = {
    "source": "Schweizer GTFS",
    "stops": stops,
    "services": services,
    "calendar": calendar,
    "exceptions": exceptions
}

output_file = OUTPUT / "bern_fahrplan.json"

with output_file.open("w", encoding="utf-8") as file:
    json.dump(result, file, ensure_ascii=False, separators=(",", ":"))

print("Fertig!")
print("Datei:", output_file)
print("Grösse:", round(output_file.stat().st_size / 1024 / 1024, 2), "MB")
