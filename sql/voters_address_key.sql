-- Optional but strongly recommended: indexed join for build-voter-geo (run as MySQL admin).
-- One-time; may take 10–20+ minutes. After this, build-voter-geo is much faster.

ALTER TABLE voters
    ADD COLUMN address_key CHAR(64) NULL AFTER RESIDENTIAL_ZIP,
    ADD KEY idx_voters_address_key (address_key);

UPDATE voters v
SET v.address_key = SHA2(
    CONCAT_WS(
        '|',
        UPPER(TRIM(IFNULL(v.RESIDENTIAL_ADDRESS1, ''))),
        UPPER(TRIM(IFNULL(v.RESIDENTIAL_CITY, ''))),
        UPPER(
            IF(
                IFNULL(TRIM(v.RESIDENTIAL_STATE), '') = '',
                'OH',
                LEFT(TRIM(v.RESIDENTIAL_STATE), 2)
            )
        ),
        LEFT(
            REPLACE(
                REPLACE(IFNULL(TRIM(v.RESIDENTIAL_ZIP), ''), '-', ''),
                ' ',
                ''
            ),
            5
        )
    ),
    256
);
