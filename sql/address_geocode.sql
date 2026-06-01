-- Free Census batch geocoding lookup table (run: python geocode_census.py init)
-- Join voters on address_key (see docs/geocoding.md).

CREATE TABLE IF NOT EXISTS geocode_batch (
    id INT UNSIGNED NOT NULL AUTO_INCREMENT,
    batch_number INT UNSIGNED NOT NULL,
    record_count INT UNSIGNED NOT NULL DEFAULT 0,
    status ENUM('exported', 'submitted', 'imported', 'failed') NOT NULL DEFAULT 'exported',
    input_path VARCHAR(512) NULL,
    output_path VARCHAR(512) NULL,
    submitted_at TIMESTAMP NULL,
    imported_at TIMESTAMP NULL,
    error_message VARCHAR(512) NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_geocode_batch_number (batch_number),
    KEY idx_geocode_batch_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS address_geocode (
    address_key CHAR(64) NOT NULL,
    address1 VARCHAR(80) NOT NULL,
    city VARCHAR(40) NOT NULL DEFAULT '',
    state CHAR(2) NOT NULL DEFAULT 'OH',
    zip5 CHAR(5) NOT NULL DEFAULT '',
    latitude DECIMAL(10, 7) NULL,
    longitude DECIMAL(10, 7) NULL,
    match_indicator VARCHAR(16) NULL,
    match_type VARCHAR(32) NULL,
    matched_address VARCHAR(255) NULL,
    tiger_line_id VARCHAR(32) NULL,
    tiger_line_side CHAR(1) NULL,
    source VARCHAR(32) NOT NULL DEFAULT 'census',
    batch_id INT UNSIGNED NULL,
    status ENUM('pending', 'batched', 'matched', 'nomatch', 'tie', 'error') NOT NULL DEFAULT 'pending',
    geocoded_at TIMESTAMP NULL,
    error_message VARCHAR(255) NULL,
    PRIMARY KEY (address_key),
    KEY idx_address_geocode_status (status),
    KEY idx_address_geocode_batch (batch_id),
    CONSTRAINT fk_address_geocode_batch
        FOREIGN KEY (batch_id) REFERENCES geocode_batch (id)
        ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
