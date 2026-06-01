mysql -u root -p ohsosvoterfiles < sql/voter_geo.sql
mysql -u root -p < sql/address_geocode_grants.sql   # now includes voter_geo grants
