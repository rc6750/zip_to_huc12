#!/usr/bin/env python3
"""
Build a ZIP/ZCTA -> HUC12 overlap table from official Census and USGS datasets.

Outputs a CSV with columns compatible with the old EPA WATERS ZCTA5_to_HUC12
service object:
    zcta5,huc12,huc12_name,overlap_sqkm,zcta5_percent,huc12_percent

Optional extra columns can be kept with --keep-extra.

Notes
-----
- Uses 2025 TIGER/Line national ZCTA5 polygons from the Census Bureau.
- Uses the national WBD file geodatabase from USGS / The National Map.
- Reprojects both layers to EPSG:5070 for area calculations.
- Computes pairwise intersections only for spatial-index candidates.
- Filters out zero-area slivers.

This script is designed to be run locally because the execution environment
that produced it could not download multi-GB source archives.
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Iterable, Optional

import geopandas as gpd
import pandas as pd
import requests
from pyogrio import list_layers

ZCTA_URL = "https://www2.census.gov/geo/tiger/TIGER2025/ZCTA520/tl_2025_us_zcta520.zip"
WBD_URL = "https://prd-tnm.s3.amazonaws.com/StagedProducts/Hydrography/WBD/National/GDB/WBD_National_GDB.zip"
EQUAL_AREA_EPSG = 5070  # NAD83 / Conus Albers, suitable for sqkm area calcs


def eprint(*args, **kwargs):
    print(*args, file=sys.stderr, **kwargs)


def download(url: str, dest: Path, chunk_size: int = 1024 * 1024) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        eprint(f"Using existing file: {dest}")
        return dest
    eprint(f"Downloading {url}\n  -> {dest}")
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", 0))
        so_far = 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=chunk_size):
                if not chunk:
                    continue
                f.write(chunk)
                so_far += len(chunk)
                if total:
                    pct = so_far / total * 100
                    eprint(f"  {pct:5.1f}% ({so_far/1e9:.2f} / {total/1e9:.2f} GB)", end="\r")
    eprint("")
    return dest


def extract_zip(zip_path: Path, outdir: Path) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    marker = outdir / ".extracted"
    if marker.exists():
        eprint(f"Using existing extracted directory: {outdir}")
        return outdir
    eprint(f"Extracting {zip_path} -> {outdir}")
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(outdir)
    marker.write_text("ok\n")
    return outdir


def find_one(root: Path, pattern: str) -> Path:
    matches = list(root.rglob(pattern))
    if not matches:
        raise FileNotFoundError(f"Could not find {pattern} under {root}")
    return matches[0]


def detect_zcta_field(columns: Iterable[str]) -> str:
    candidates = [c for c in columns if c.upper().startswith("ZCTA5CE") or c.upper() == "GEOID20"]
    if candidates:
        return candidates[0]
    raise KeyError(f"Could not find ZCTA code field in {list(columns)}")


def detect_huc_field(columns: Iterable[str]) -> str:
    for c in columns:
        if c.lower() == "huc12":
            return c
    for c in columns:
        if re.fullmatch(r"hu_?12", c.lower()):
            return c
    raise KeyError(f"Could not find HUC12 field in {list(columns)}")


def detect_huc_name_field(columns: Iterable[str]) -> Optional[str]:
    prefs = ["name", "hu_12_name", "huc12_name"]
    lower = {c.lower(): c for c in columns}
    for p in prefs:
        if p in lower:
            return lower[p]
    return None


def detect_wbd_layer(gdb_path: Path) -> str:
    layers = list_layers(gdb_path)
    names = [row[0] for row in layers]
    for n in names:
        if n.lower() == "wbdhu12":
            return n
    for n in names:
        if "hu12" in n.lower():
            return n
    raise KeyError(f"Could not identify WBD HU12 layer in {names}")


def normalize_geometries(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    gdf = gdf[gdf.geometry.notnull()].copy()
    gdf = gdf[~gdf.geometry.is_empty].copy()
    try:
        gdf["geometry"] = gdf.geometry.make_valid()
    except Exception:
        gdf["geometry"] = gdf.buffer(0)
    gdf = gdf[gdf.geometry.notnull()].copy()
    gdf = gdf[~gdf.geometry.is_empty].copy()
    return gdf


def load_zcta(shp_path: Path) -> gpd.GeoDataFrame:
    eprint(f"Reading ZCTA shapefile: {shp_path}")
    zcta = gpd.read_file(shp_path)
    code_field = detect_zcta_field(zcta.columns)
    zcta = zcta[[code_field, "geometry"]].rename(columns={code_field: "zcta5"})
    zcta["zcta5"] = zcta["zcta5"].astype(str).str.zfill(5)
    zcta = normalize_geometries(zcta)
    if zcta.crs is None:
        raise ValueError("ZCTA layer has no CRS")
    zcta = zcta.to_crs(EQUAL_AREA_EPSG)
    zcta["zcta_area_sqkm"] = zcta.geometry.area / 1_000_000.0
    return zcta


def load_wbd(gdb_path: Path) -> gpd.GeoDataFrame:
    layer = detect_wbd_layer(gdb_path)
    eprint(f"Reading WBD layer: {layer} from {gdb_path}")
    wbd = gpd.read_file(gdb_path, layer=layer)
    huc_field = detect_huc_field(wbd.columns)
    name_field = detect_huc_name_field(wbd.columns)
    keep = [huc_field, "geometry"]
    rename = {huc_field: "huc12"}
    if name_field:
        keep.insert(1, name_field)
        rename[name_field] = "huc12_name"
    wbd = wbd[keep].rename(columns=rename)
    if "huc12_name" not in wbd.columns:
        wbd["huc12_name"] = ""
    wbd["huc12"] = wbd["huc12"].astype(str).str.zfill(12)
    wbd = normalize_geometries(wbd)
    if wbd.crs is None:
        raise ValueError("WBD layer has no CRS")
    wbd = wbd.to_crs(EQUAL_AREA_EPSG)
    wbd["huc12_area_sqkm"] = wbd.geometry.area / 1_000_000.0
    return wbd


def compute_crosswalk(
    zcta: gpd.GeoDataFrame,
    wbd: gpd.GeoDataFrame,
    output_csv: Path,
    keep_extra: bool = False,
    min_overlap_sqkm: float = 0.0,
    batch_size: int = 750,
) -> None:
    eprint("Building spatial index and computing candidate overlaps...")
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    cols = [
        "zcta5",
        "huc12",
        "huc12_name",
        "overlap_sqkm",
        "zcta5_percent",
        "huc12_percent",
    ]
    if keep_extra:
        cols.extend(["zcta_area_sqkm", "huc12_area_sqkm"])

    total_written = 0
    with open(output_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()

        n = len(zcta)
        for start in range(0, n, batch_size):
            stop = min(start + batch_size, n)
            batch = zcta.iloc[start:stop].copy()
            eprint(f"Processing ZCTAs {start + 1:,}-{stop:,} of {n:,}...")

            # Bounding-box spatial join to get candidate pairs.
            right_for_join = wbd[["huc12", "huc12_name", "huc12_area_sqkm", "geometry"]].copy()

            candidates = gpd.sjoin(
                batch,
                right_for_join,
                how="inner",
                predicate="intersects",
                lsuffix="z",
                rsuffix="h",
            )
            if candidates.empty:
                continue

            # Keep the right-side geometry separately and merge by huc12.
            right_geom = right_for_join.rename(columns={"geometry": "wbd_geometry"})[
                ["huc12", "wbd_geometry"]
            ]

            candidates = candidates.reset_index(drop=True).merge(
                right_geom,
                on="huc12",
                how="left",
            )

            rows = []
            for rec in candidates.itertuples(index=False):
                inter = rec.geometry.intersection(rec.wbd_geometry)
                if inter.is_empty:
                    continue
                overlap_sqkm = inter.area / 1_000_000.0
                if overlap_sqkm <= min_overlap_sqkm:
                    continue
                z_pct = 100.0 * overlap_sqkm / rec.zcta_area_sqkm if rec.zcta_area_sqkm else 0.0
                h_pct = 100.0 * overlap_sqkm / rec.huc12_area_sqkm if rec.huc12_area_sqkm else 0.0
                row = {
                    "zcta5": rec.zcta5,
                    "huc12": rec.huc12,
                    "huc12_name": rec.huc12_name or "",
                    "overlap_sqkm": round(overlap_sqkm, 6),
                    "zcta5_percent": round(z_pct, 6),
                    "huc12_percent": round(h_pct, 6),
                }
                if keep_extra:
                    row["zcta_area_sqkm"] = round(rec.zcta_area_sqkm, 6)
                    row["huc12_area_sqkm"] = round(rec.huc12_area_sqkm, 6)
                rows.append(row)

            # Deduplicate rare duplicates caused by multipart edge cases.
            if rows:
                batch_df = pd.DataFrame(rows)
                group_cols = ["zcta5", "huc12", "huc12_name"]
                agg = {
                    "overlap_sqkm": "sum",
                    "zcta5_percent": "sum",
                    "huc12_percent": "sum",
                }
                if keep_extra:
                    agg["zcta_area_sqkm"] = "first"
                    agg["huc12_area_sqkm"] = "first"
                batch_df = batch_df.groupby(group_cols, as_index=False).agg(agg)
                batch_df = batch_df.sort_values(["zcta5", "zcta5_percent", "huc12"], ascending=[True, False, True])
                for row in batch_df.to_dict(orient="records"):
                    writer.writerow(row)
                total_written += len(batch_df)
                eprint(f"  wrote {len(batch_df):,} rows this batch; total {total_written:,}")

    eprint(f"Finished: {output_csv} ({total_written:,} rows)")


def write_mysql_loader(sql_path: Path, csv_name: str, table_name: str = "zip_to_huc12") -> None:
    sql = f"""CREATE TABLE IF NOT EXISTS `{table_name}` (
  `zcta5` CHAR(5) NOT NULL,
  `huc12` CHAR(12) NOT NULL,
  `huc12_name` VARCHAR(255) NULL,
  `overlap_sqkm` DECIMAL(14,6) NOT NULL,
  `zcta5_percent` DECIMAL(9,6) NOT NULL,
  `huc12_percent` DECIMAL(9,6) NOT NULL,
  PRIMARY KEY (`zcta5`,`huc12`),
  KEY `idx_huc12` (`huc12`),
  KEY `idx_zcta5_pct` (`zcta5`,`zcta5_percent`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

LOAD DATA LOCAL INFILE '{csv_name_sql}'
INTO TABLE `{table_name}`
FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '"'
LINES TERMINATED BY '\n'
IGNORE 1 LINES
(`zcta5`,`huc12`,`huc12_name`,`overlap_sqkm`,`zcta5_percent`,`huc12_percent`);
"""
    sql_path.write_text(sql, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build ZIP/ZCTA -> HUC12 overlap CSV")
    ap.add_argument("--workdir", default="./zip_huc_build", help="Working directory for downloads and extracted data")
    ap.add_argument("--output-csv", default="./zip_to_huc12.csv", help="Output CSV path")
    ap.add_argument("--output-sql", default="./zip_to_huc12_mysql.sql", help="Output MySQL DDL/loader SQL path")
    ap.add_argument("--keep-extra", action="store_true", help="Keep extra area columns in output CSV")
    ap.add_argument("--min-overlap-sqkm", type=float, default=0.0, help="Drop overlaps <= this area in sqkm")
    ap.add_argument("--batch-size", type=int, default=750, help="Number of ZCTAs to process per batch")
    ap.add_argument("--skip-download", action="store_true", help="Assume archives already exist in workdir")
    args = ap.parse_args()

    workdir = Path(args.workdir).resolve()
    downloads = workdir / "downloads"
    extracted = workdir / "extracted"
    output_csv = Path(args.output_csv).resolve()
    output_sql = Path(args.output_sql).resolve()

    zcta_zip = downloads / Path(ZCTA_URL).name
    wbd_zip = downloads / Path(WBD_URL).name

    if not args.skip_download:
        download(ZCTA_URL, zcta_zip)
        download(WBD_URL, wbd_zip)
    else:
        if not zcta_zip.exists() or not wbd_zip.exists():
            raise FileNotFoundError("--skip-download was used but required archives were not found in workdir/downloads")

    zcta_dir = extract_zip(zcta_zip, extracted / "zcta")
    wbd_dir = extract_zip(wbd_zip, extracted / "wbd")

    zcta_shp = find_one(zcta_dir, "*.shp")
    wbd_gdb = find_one(wbd_dir, "*.gdb")

    zcta = load_zcta(zcta_shp)
    wbd = load_wbd(wbd_gdb)

    compute_crosswalk(
        zcta=zcta,
        wbd=wbd,
        output_csv=output_csv,
        keep_extra=args.keep_extra,
        min_overlap_sqkm=args.min_overlap_sqkm,
        batch_size=args.batch_size,
    )

    write_mysql_loader(output_sql, csv_name=str(output_csv), table_name="zip_to_huc12")
    eprint(f"Wrote loader SQL: {output_sql}")


if __name__ == "__main__":
    main()
