CREATE TABLE IF NOT EXISTS `zip_to_huc12` (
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

-- Update the path below to wherever you place the generated CSV.
LOAD DATA LOCAL INFILE '/absolute/path/to/zip_to_huc12.csv'
INTO TABLE `zip_to_huc12`
FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '"'
LINES TERMINATED BY '\n'
IGNORE 1 LINES
(`zcta5`,`huc12`,`huc12_name`,`overlap_sqkm`,`zcta5_percent`,`huc12_percent`);
