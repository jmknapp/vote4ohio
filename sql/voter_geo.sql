-- Denormalized voter coordinates for fast radius search (run as MySQL admin).
-- Populate: python geocode_census.py build-voter-geo

CREATE TABLE IF NOT EXISTS voter_geo (
    sos_voterid VARCHAR(32) NOT NULL,
    address_key CHAR(64) NOT NULL,
    latitude DECIMAL(10, 7) NOT NULL,
    longitude DECIMAL(10, 7) NOT NULL,
    party_affiliation VARCHAR(10) NULL,
    voter_status VARCHAR(32) NULL,
    PRIMARY KEY (sos_voterid),
    KEY idx_voter_geo_lat_lon (latitude, longitude),
    KEY idx_voter_geo_address_key (address_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
