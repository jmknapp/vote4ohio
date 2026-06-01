#!/usr/bin/env python3
"""
Census batch geocoder for Ohio voter residential addresses.

Examples:
  python geocode_census.py init
  python geocode_census.py seed
  python geocode_census.py export-batches --max-batches 5
  python geocode_census.py submit --all --delay 3
  python geocode_census.py import --all
  python geocode_census.py status
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from geocode_lib import (
    BATCH_SIZE,
    VOTER_GEO_SEGMENT_VOTERS,
    SEED_SQL,
    build_voter_geo_segment_sql,
    compute_voter_segments,
    voters_has_address_key,
    batch_input_path,
    batch_result_path,
    acquire_voter_geo_build_lock,
    connect,
    ensure_data_dirs,
    init_schema,
    release_voter_geo_build_lock,
    post_census_batch,
    read_census_result,
    utc_now,
    write_batch_csv,
)


def cmd_init(_args: argparse.Namespace) -> int:
    conn = connect()
    try:
        init_schema(conn)
    except Exception as exc:
        if getattr(exc, "args", None) and exc.args[0] == 1142:
            root = Path(__file__).resolve().parent
            print(
                "MySQL user lacks CREATE privilege. Ask a DBA to run:\n"
                f"  mysql -u root -p ohsosvoterfiles < {root / 'sql' / 'address_geocode.sql'}\n"
                f"  mysql -u root -p < {root / 'sql' / 'address_geocode_grants.sql'}\n"
                "Then run: python geocode_census.py seed",
                file=sys.stderr,
            )
            return 1
        raise
    finally:
        conn.close()
    print("Created geocode_batch and address_geocode tables.")
    print(f"Batch files: {batch_input_path(1).parent}")
    print(f"Results:     {batch_result_path(1).parent}")
    return 0


def cmd_build_voter_geo(args: argparse.Namespace) -> int:
    """Rebuild voter_geo from voters + matched address_geocode (run after geocode import)."""
    try:
        acquire_voter_geo_build_lock()
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1

    segment_voters = args.batch_size or VOTER_GEO_SEGMENT_VOTERS
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SET SESSION innodb_lock_wait_timeout = 600")
            cur.execute("SELECT COUNT(*) AS n FROM voter_geo")
            existing = int(cur.fetchone()["n"])

        if args.replace:
            if existing:
                print(f"Clearing {existing:,} rows from voter_geo…", flush=True)
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM voter_geo")
                conn.commit()
                existing = 0
        elif existing and not args.resume:
            print(
                f"voter_geo already has {existing:,} rows.\n"
                "  --resume     continue after last SOS_VOTERID\n"
                "  --replace    DELETE all rows then rebuild (stop other builds first)",
                file=sys.stderr,
            )
            return 1

        resume_after = ""
        if existing:
            with conn.cursor() as cur:
                cur.execute("SELECT MAX(sos_voterid) AS m FROM voter_geo")
                resume_after = (cur.fetchone()["m"] or "") or ""
            print(
                f"Resuming after SOS_VOTERID > {resume_after!r} ({existing:,} rows so far)",
                flush=True,
            )
        else:
            print("Building voter_geo (may take 10–30+ minutes)…", flush=True)

        use_key_col = voters_has_address_key(conn)
        if use_key_col:
            print("Using voters.address_key index (fast join).", flush=True)
        else:
            print(
                "Join uses SHA2 per row (slow). For much faster rebuilds, run as MySQL admin:\n"
                "  mysql -u root -p ohsosvoterfiles < sql/voters_address_key.sql",
                flush=True,
            )

        insert_sql = build_voter_geo_segment_sql(use_key_col)
        segments = compute_voter_segments(conn, segment_voters)
        total_segments = len(segments)
        total_inserted = 0

        for seg_num, (low, high) in enumerate(segments, start=1):
            if resume_after and high and high <= resume_after:
                continue
            low_eff = low
            if resume_after and resume_after > low_eff:
                low_eff = resume_after
            high_label = high if high else "end"
            print(
                f"  segment {seg_num}/{total_segments}: "
                f"SOS_VOTERID ({low_eff} … {high_label}) — working…",
                flush=True,
            )
            with conn.cursor() as cur:
                cur.execute(insert_sql, (low_eff, high, high))
                n = cur.rowcount
            conn.commit()
            total_inserted += n
            print(
                f"  segment {seg_num}/{total_segments}: +{n:,} rows "
                f"(run total: {total_inserted:,})",
                flush=True,
            )

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM voter_geo")
            total = int(cur.fetchone()["n"])
    except Exception as exc:
        if getattr(exc, "args", None) and exc.args[0] == 1146:
            root = Path(__file__).resolve().parent
            print(
                "Table voter_geo does not exist. Run as admin:\n"
                f"  mysql -u root -p ohsosvoterfiles < {root / 'sql' / 'voter_geo.sql'}\n"
                f"  mysql -u root -p < {root / 'sql' / 'voter_geo_grants.sql'}",
                file=sys.stderr,
            )
            return 1
        if getattr(exc, "args", None) and exc.args[0] == 1142:
            root = Path(__file__).resolve().parent
            print(
                "MySQL user cannot access voter_geo. Run as admin:\n"
                f"  mysql -u root -p < {root / 'sql' / 'voter_geo_grants.sql'}",
                file=sys.stderr,
            )
            return 1
        if getattr(exc, "args", None) and exc.args[0] == 1205:
            print(
                "Lock wait timeout — another session is using voter_geo "
                "(often a stuck build-voter-geo).\n"
                "  pgrep -af build-voter-geo\n"
                "  kill <pid>\n"
                "As MySQL root: SHOW PROCESSLIST; KILL <id>;\n"
                "Then retry with --resume or --replace.",
                file=sys.stderr,
            )
            return 1
        raise
    finally:
        conn.close()
        release_voter_geo_build_lock()
    print(f"voter_geo done: {total_inserted:,} rows inserted this run ({total:,} in table)")
    return 0


def cmd_seed(_args: argparse.Namespace) -> int:
    conn = connect()
    try:
        try:
            with conn.cursor() as cur:
                cur.execute(SEED_SQL)
                inserted = cur.rowcount
            conn.commit()
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS n FROM address_geocode")
                total = cur.fetchone()["n"]
        except Exception as exc:
            _die_on_access_denied(exc, "address_geocode")
    finally:
        conn.close()
    print(f"Seed complete. New rows inserted: {inserted:,} (total addresses: {total:,})")
    return 0


def next_batch_number(conn) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT COALESCE(MAX(batch_number), 0) + 1 AS n FROM geocode_batch")
        return int(cur.fetchone()["n"])


def _die_on_access_denied(exc: BaseException, table: str) -> None:
    if getattr(exc, "args", None) and exc.args[0] == 1142:
        root = Path(__file__).resolve().parent
        print(
            f"MySQL user cannot access `{table}`. Run as admin:\n"
            f"  mysql -u root -p < {root / 'sql' / 'address_geocode_grants.sql'}\n"
            "If tables are missing, run address_geocode.sql first.",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    raise exc


def cmd_export_batches(args: argparse.Namespace) -> int:
    ensure_data_dirs()
    conn = connect()
    batches_written = 0
    try:
        while True:
            if args.max_batches and batches_written >= args.max_batches:
                break
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT address_key, address1, city, state, zip5
                        FROM address_geocode
                        WHERE status = 'pending'
                        ORDER BY address_key
                        LIMIT %s
                        """,
                        (BATCH_SIZE,),
                    )
                    rows = cur.fetchall()
            except Exception as exc:
                _die_on_access_denied(exc, "address_geocode")
            if not rows:
                break

            batch_number = next_batch_number(conn)
            input_path = batch_input_path(batch_number)
            count = write_batch_csv(rows, input_path)

            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO geocode_batch
                        (batch_number, record_count, status, input_path)
                    VALUES (%s, %s, 'exported', %s)
                    """,
                    (batch_number, count, str(input_path)),
                )
                batch_id = cur.lastrowid
                keys = [r["address_key"] for r in rows]
                cur.executemany(
                    """
                    UPDATE address_geocode
                    SET status = 'batched', batch_id = %s
                    WHERE address_key = %s
                    """,
                    [(batch_id, key) for key in keys],
                )
            conn.commit()
            batches_written += 1
            print(f"Exported batch {batch_number:05d}: {count:,} addresses -> {input_path}")
    finally:
        conn.close()

    if batches_written == 0:
        print("No pending addresses to export.")
    else:
        print(f"Wrote {batches_written} batch file(s).")
    return 0


def submit_one_batch(
    batch_number: int,
    delay: float,
    *,
    max_attempts: int,
    retry_pause: float,
) -> bool:
    ensure_data_dirs()
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, batch_number, input_path, status
                FROM geocode_batch
                WHERE batch_number = %s
                """,
                (batch_number,),
            )
            batch = cur.fetchone()
        if not batch:
            print(f"Batch {batch_number:05d} not found.", file=sys.stderr)
            return False
        if batch["status"] not in ("exported", "failed"):
            print(
                f"Batch {batch_number:05d} skipped (status={batch['status']}).",
                file=sys.stderr,
            )
            return False

        input_path = batch["input_path"]
        if not input_path:
            print(f"Batch {batch_number:05d} has no input_path.", file=sys.stderr)
            return False

        output_path = batch_result_path(batch_number)
        response, err = post_census_batch(
            Path(input_path),
            batch_number,
            max_attempts=max_attempts,
            retry_pause=retry_pause,
        )
        if response is None or response.status_code != 200:
            msg = err or "unknown error"
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE geocode_batch
                    SET status = 'failed', error_message = %s
                    WHERE id = %s
                    """,
                    (msg[:500], batch["id"]),
                )
            conn.commit()
            print(f"Batch {batch_number:05d} failed: {msg}", file=sys.stderr)
            return False

        output_path.write_bytes(response.content)
        now = utc_now()
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE geocode_batch
                SET status = 'submitted',
                    output_path = %s,
                    submitted_at = %s,
                    error_message = NULL
                WHERE id = %s
                """,
                (str(output_path), now, batch["id"]),
            )
        conn.commit()
        print(f"Submitted batch {batch_number:05d} -> {output_path}", flush=True)
        if delay > 0:
            time.sleep(delay)
        return True
    finally:
        conn.close()


def cmd_submit(args: argparse.Namespace) -> int:
    opts = {
        "max_attempts": args.retries,
        "retry_pause": args.retry_delay,
    }
    if args.batch:
        ok = submit_one_batch(args.batch, args.delay, **opts)
        return 0 if ok else 1

    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT batch_number
                FROM geocode_batch
                WHERE status IN ('exported', 'failed')
                ORDER BY batch_number
                """
            )
            numbers = [int(r["batch_number"]) for r in cur.fetchall()]
    finally:
        conn.close()

    if not numbers:
        print("No exported/failed batches to submit.")
        return 0

    print(
        f"Submitting {len(numbers)} batch(es) "
        f"(delay={args.delay}s, retries={args.retries}, retry_delay={args.retry_delay}s)…",
        flush=True,
    )
    ok_count = 0
    fail_count = 0
    for num in numbers:
        try:
            if submit_one_batch(num, args.delay, **opts):
                ok_count += 1
            else:
                fail_count += 1
        except Exception as exc:
            fail_count += 1
            print(f"Batch {num:05d} unexpected error: {exc}", file=sys.stderr)
    print(f"Submitted {ok_count}/{len(numbers)} batch(es); {fail_count} failed.")
    return 0 if fail_count == 0 else 1


def _apply_batch_results(
    conn: Any,
    batch_id: int,
    batch_number: int,
    path: Path,
) -> tuple[int, int]:
    results = read_census_result(path)
    now = utc_now()
    params = [
        (
            r["latitude"],
            r["longitude"],
            r["match_indicator"],
            r["match_type"],
            r["matched_address"],
            r["tiger_line_id"],
            r["tiger_line_side"],
            r["status"],
            now,
            r["address_key"],
        )
        for r in results
    ]
    with conn.cursor() as cur:
        cur.executemany(
            """
            UPDATE address_geocode
            SET latitude = %s,
                longitude = %s,
                match_indicator = %s,
                match_type = %s,
                matched_address = %s,
                tiger_line_id = %s,
                tiger_line_side = %s,
                status = %s,
                geocoded_at = %s,
                source = 'census'
            WHERE address_key = %s
            """,
            params,
        )
        cur.execute(
            """
            UPDATE geocode_batch
            SET status = 'imported', imported_at = %s
            WHERE id = %s
            """,
            (now, batch_id),
        )
    conn.commit()
    matched = sum(1 for r in results if r["status"] == "matched")
    print(
        f"Imported batch {batch_number:05d}: {len(results):,} rows "
        f"({matched:,} matched)"
    )
    return len(results), matched


def import_one_batch(batch_number: int) -> bool:
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, batch_number, output_path, status
                FROM geocode_batch
                WHERE batch_number = %s
                """,
                (batch_number,),
            )
            batch = cur.fetchone()
        if not batch:
            print(f"Batch {batch_number:05d} not found.", file=sys.stderr)
            return False
        if batch["status"] != "submitted":
            print(
                f"Batch {batch_number:05d} skipped (status={batch['status']}).",
                file=sys.stderr,
            )
            return False

        path = Path(batch["output_path"]) if batch["output_path"] else batch_result_path(batch_number)
        if not path.is_file():
            print(f"Batch {batch_number:05d}: missing {path}", file=sys.stderr)
            return False
        _apply_batch_results(conn, batch["id"], batch_number, path)
        return True
    finally:
        conn.close()


def cmd_import(args: argparse.Namespace) -> int:
    if args.batch:
        ok = import_one_batch(args.batch)
        return 0 if ok else 1

    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, batch_number, output_path
                FROM geocode_batch
                WHERE status = 'submitted'
                ORDER BY batch_number
                """
            )
            batches = cur.fetchall()
    finally:
        conn.close()

    if not batches:
        print("No submitted batches to import.")
        return 0

    ok_count = 0
    for row in batches:
        batch_number = int(row["batch_number"])
        path = Path(row["output_path"]) if row["output_path"] else batch_result_path(batch_number)
        if not path.is_file():
            print(f"Batch {batch_number:05d}: missing {path}", file=sys.stderr)
            continue
        conn = connect()
        try:
            _apply_batch_results(conn, row["id"], batch_number, path)
            ok_count += 1
        finally:
            conn.close()

    print(f"Imported {ok_count}/{len(batches)} batch(es).")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT status, COUNT(*) AS n
                FROM address_geocode
                GROUP BY status
                ORDER BY status
                """
            )
            addr_rows = cur.fetchall()
            cur.execute(
                """
                SELECT status, COUNT(*) AS n
                FROM geocode_batch
                GROUP BY status
                ORDER BY status
                """
            )
            batch_rows = cur.fetchall()
            cur.execute("SELECT COUNT(*) AS n FROM voters")
            voters = cur.fetchone()["n"]
    finally:
        conn.close()

    print(f"Voters in database: {voters:,}")
    print("\naddress_geocode:")
    for row in addr_rows:
        print(f"  {row['status']:10s} {row['n']:,}")
    if batch_rows:
        print("\ngeocode_batch:")
        for row in batch_rows:
            print(f"  {row['status']:10s} {row['n']:,}")
    return 0


def cmd_reset_failed(_args: argparse.Namespace) -> int:
    """Re-queue nomatch/tie/error rows for another pass (optional)."""
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE address_geocode
                SET status = 'pending',
                    batch_id = NULL,
                    latitude = NULL,
                    longitude = NULL,
                    match_indicator = NULL,
                    match_type = NULL,
                    matched_address = NULL,
                    geocoded_at = NULL
                WHERE status IN ('nomatch', 'tie', 'error')
                """
            )
            n = cur.rowcount
        conn.commit()
    finally:
        conn.close()
    print(f"Reset {n:,} address(es) to pending.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Create geocode tables")

    sub.add_parser("seed", help="Load distinct voter addresses into address_geocode")

    export_p = sub.add_parser(
        "export-batches",
        help="Write pending addresses to Census CSV batch files (10k each)",
    )
    export_p.add_argument(
        "--max-batches",
        type=int,
        default=0,
        help="Stop after N batch files (0 = until pending exhausted)",
    )

    submit_p = sub.add_parser("submit", help="POST batch files to Census API")
    submit_p.add_argument("--batch", type=int, help="Single batch number")
    submit_p.add_argument(
        "--all",
        action="store_true",
        help="Submit all exported/failed batches (default when --batch omitted)",
    )
    submit_p.add_argument(
        "--delay",
        type=float,
        default=5.0,
        help="Seconds to sleep between successful batch submissions",
    )
    submit_p.add_argument(
        "--retries",
        type=int,
        default=5,
        help="Attempts per batch on network/502/503/504 errors",
    )
    submit_p.add_argument(
        "--retry-delay",
        type=float,
        default=30.0,
        help="Base seconds between retries (multiplied by attempt number)",
    )

    import_p = sub.add_parser("import", help="Load Census result CSVs into MySQL")
    import_p.add_argument("--batch", type=int, help="Single batch number")
    import_p.add_argument(
        "--all",
        action="store_true",
        help="Import all submitted batches (default when --batch omitted)",
    )

    sub.add_parser("status", help="Show geocoding progress counts")

    build_geo_p = sub.add_parser(
        "build-voter-geo",
        help="Rebuild voter_geo table for fast /api/field/nearby queries",
    )
    build_geo_p.add_argument(
        "--replace",
        action="store_true",
        help="DELETE existing rows before rebuild (stop stuck builds first)",
    )
    build_geo_p.add_argument(
        "--resume",
        action="store_true",
        help="Continue after MAX(sos_voterid) when table is partially filled",
    )
    build_geo_p.add_argument(
        "--batch-size",
        type=int,
        default=0,
        help=f"Voters per segment for progress (default {VOTER_GEO_SEGMENT_VOTERS})",
    )

    sub.add_parser(
        "reset-failed",
        help="Set nomatch/tie/error addresses back to pending",
    )

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    handlers = {
        "init": cmd_init,
        "seed": cmd_seed,
        "build-voter-geo": cmd_build_voter_geo,
        "export-batches": cmd_export_batches,
        "submit": cmd_submit,
        "import": cmd_import,
        "status": cmd_status,
        "reset-failed": cmd_reset_failed,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
