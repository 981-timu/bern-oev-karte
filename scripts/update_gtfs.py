import csv
import gzip
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

# The URL can be overridden in the GitHub Actions environment.
GTFS_URL = os.environ.get("GTFS_URL", "https://data.opentransportdata.swiss/dataset/3d2c18f9-9ef1-463f-a249-5c67604efd74/resource/f93acb8c-f088-4063-9320-58bd56c84179/download/gtfs_fp2026_20261202.zip")
OUT = Path("data")
OUT.mkdir(exist_ok=True)
MAX_BYTES = 15 * 1024 * 1024

def read_rows(z, filename):
    if filename not in z.namelist():
        return
    with z.open(filename) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
        yield from csv.DictReader(text)

def write_json(filename, obj):
    path = OUT / filename
    with path.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    if path.stat().st_size > MAX_BYTES:
        raise RuntimeError(f"Output too large: {path}")

class ChunkWriter:
    def __init__(self, prefix):
        self.prefix = prefix
        self.paths = []
        self.file = None
        self.bytes = 0
        self.count = 0
    def open_next(self):
        if self.file:
            self.file.close()
        name = f"{self.prefix}_{len(self.paths):03d}.jsonl.gz"
        self.paths.append(name)
        self.file = gzip.open(OUT / name, "wt", encoding="utf-8", compresslevel=6)
        self.bytes = 0
    def add(self, record):
        if self.file is None or self.bytes >= 6 * 1024 * 1024:
            self.open_next()
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        self.file.write(line)
        self.bytes += len(line.encode("utf-8"))
        self.count += 1
    def close(self):
        if self.file:
            self.file.close()
        for name in self.paths:
            if (OUT / name).stat().st_size > MAX_BYTES:
                raise RuntimeError(f"Chunk too large: {name}")
        return self.paths

print("Downloading GTFS feed...")
with tempfile.TemporaryDirectory() as tmp:
    archive = Path(tmp) / "gtfs.zip"
    with urlopen(Request(GTFS_URL, headers={"User-Agent": "Bern-OEV-Map/1.0"}), timeout=180) as src, archive.open("wb") as dst:
        while True:
            block = src.read(1024 * 1024)
            if not block:
                break
            dst.write(block)
    with zipfile.ZipFile(archive) as z:
        stops = {}
        for row in read_rows(z, "stops.txt"):
            try:
                lat, lon = float(row["stop_lat"]), float(row["stop_lon"])
            except (KeyError, ValueError):
                continue
            if 46.75 <= lat <= 47.15 and 7.05 <= lon <= 7.85:
                stops[row["stop_id"]] = [row.get("stop_name", ""), row.get("platform_code", ""), lat, lon, row.get("parent_station", "")]
        write_json("stops.json", stops)
        print("Stops:", len(stops))
        # Stream stop_times. Never construct a huge nested dictionary in memory.
        writer = ChunkWriter("stop_times")
        relevant_trips = set()
        for row in read_rows(z, "stop_times.txt"):
            sid = row.get("stop_id", "")
            if sid not in stops:
                continue
            tid = row.get("trip_id", "")
            relevant_trips.add(tid)
            writer.add([tid, sid, row.get("arrival_time", ""), row.get("departure_time", ""), row.get("stop_sequence", ""), row.get("pickup_type", ""), row.get("drop_off_type", "")])
        time_files = writer.close()
        print("Stop times:", writer.count)
        trip_writer = ChunkWriter("trips")
        relevant_routes, relevant_services = set(), set()
        for row in read_rows(z, "trips.txt"):
            if row.get("trip_id") not in relevant_trips:
                continue
            relevant_routes.add(row.get("route_id", ""))
            relevant_services.add(row.get("service_id", ""))
            trip_writer.add([row.get("trip_id", ""), row.get("route_id", ""), row.get("service_id", ""), row.get("direction_id", ""), row.get("trip_headsign", ""), row.get("shape_id", "")])
        trip_files = trip_writer.close()
        routes = {r["route_id"]: [r.get("route_short_name", ""), r.get("agency_id", ""), r.get("route_type", "")] for r in read_rows(z, "routes.txt") if r.get("route_id") in relevant_routes}
        write_json("routes.json", routes)
        calendar = {r["service_id"]: r for r in read_rows(z, "calendar.txt") if r.get("service_id") in relevant_services}
        write_json("calendar.json", calendar)
        exceptions_writer = ChunkWriter("calendar_dates")
        for row in read_rows(z, "calendar_dates.txt"):
            if row.get("service_id") in relevant_services:
                exceptions_writer.add([row.get("service_id", ""), row.get("date", ""), row.get("exception_type", "")])
        exception_files = exceptions_writer.close()
        # shapes.txt is optional. Do not pretend geometry exists if absent.
        manifest = {"schema": 1, "source_url": GTFS_URL, "stops": "stops.json", "routes": "routes.json", "calendar": "calendar.json", "calendar_dates": exception_files, "trips": trip_files, "stop_times": time_files, "shapes_available": "shapes.txt" in z.namelist(), "note": "Raw scheduled stops within Bern bounding box; not yet a verified regular-service or route geometry model."}
        write_json("manifest.json", manifest)
        print("Trip records:", trip_writer.count, "calendar exceptions:", exceptions_writer.count)
        print("Shape file present:", manifest["shapes_available"])

# Do not accidentally commit stale output files from older runs.
expected = {"stops.json", "routes.json", "calendar.json", "manifest.json", *time_files, *trip_files, *exception_files}
for path in OUT.iterdir():
    if path.is_file() and path.name not in expected:
        path.unlink()
print("Done. Files:", len(expected), "total MB:", round(sum(p.stat().st_size for p in OUT.iterdir()) / 1e6, 1))
