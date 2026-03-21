# ZIP/ZCTA to HUC12 build package

This package builds a replacement for EPA's retired `ZCTA5_to_HUC12` lookup using official source data.

## What it produces

A CSV with these columns:

- `zcta5`
- `huc12`
- `huc12_name`
- `overlap_sqkm`
- `zcta5_percent`
- `huc12_percent`

That matches the documented EPA service object fields closely enough to be a drop-in replacement in your database/app logic.

## Official source datasets used

- Census TIGER/Line national ZCTA5 polygons (2025)
- USGS / The National Map national Watershed Boundary Dataset (WBD) file geodatabase

## Requirements

Python 3.10+ and these packages:

```bash
pip install geopandas pyogrio shapely requests fiona pyproj
```

## Run it

```bash
python build_zip_to_huc12_crosswalk.py \
  --workdir ./zip_huc_build \
  --output-csv ./zip_to_huc12.csv \
  --output-sql ./zip_to_huc12_mysql.sql
```

### Optional flags

```bash
--min-overlap-sqkm 0.001
--batch-size 500
--keep-extra
```

## Import into MySQL / MariaDB

Use `zip_to_huc12_mysql.sql` after updating the CSV path inside it.

Or run:

```sql
SELECT huc12, huc12_name, zcta5_percent, overlap_sqkm
FROM zip_to_huc12
WHERE zcta5 = '33606'
ORDER BY zcta5_percent DESC, overlap_sqkm DESC;
```

## Notes

- The script computes true polygon intersections in an equal-area CRS.
- It can take a while and will download several gigabytes of source data.
- If you later want a simple one-row-per-ZIP helper, create a view that keeps only the top overlap per ZIP.

Example:

```sql
CREATE OR REPLACE VIEW zip_to_primary_huc12 AS
SELECT t.*
FROM zip_to_huc12 t
JOIN (
  SELECT zcta5, MAX(zcta5_percent) AS max_pct
  FROM zip_to_huc12
  GROUP BY zcta5
) x
  ON x.zcta5 = t.zcta5
 AND x.max_pct = t.zcta5_percent;
```
