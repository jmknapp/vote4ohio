-- Run as MySQL admin after address_geocode.sql (adjust user/host if needed).
-- Required for: python geocode_census.py seed | export-batches | submit | import

GRANT SELECT, INSERT, UPDATE ON ohsosvoterfiles.address_geocode TO 'bluewave'@'localhost';
GRANT SELECT, INSERT, UPDATE ON ohsosvoterfiles.geocode_batch TO 'bluewave'@'localhost';
GRANT SELECT, INSERT, DELETE ON ohsosvoterfiles.voter_geo TO 'bluewave'@'localhost';
FLUSH PRIVILEGES;
