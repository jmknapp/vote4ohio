-- Run as MySQL admin after voter_geo.sql

GRANT SELECT, INSERT, DELETE ON ohsosvoterfiles.voter_geo TO 'bluewave'@'localhost';
FLUSH PRIVILEGES;
