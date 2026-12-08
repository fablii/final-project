"""Create tables and import CSV data on first startup."""

import csv
import logging
from datetime import date, time, timedelta

import psycopg
from psycopg import sql

from app.core import config
from app.core.database import get_connection

logger = logging.getLogger("db_init")

FIRST_SERVICE_DATE = date(2026, 12, 1)
LAST_SERVICE_DATE = date(2027, 1, 31)
SEAT_LETTERS = "ABCDE"


def is_initialized(conn: psycopg.Connection) -> bool:
    """Check whether the database has already been initialized."""
    row = conn.execute(
        "SELECT to_regclass('users') IS NOT NULL AS ok"
    ).fetchone()
    return row["ok"]


def import_csv(conn: psycopg.Connection, table: str) -> None:
    """Import a CSV whose columns match the destination table."""
    path = config.DATA_DIR / f"{table}.csv"

    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source)
        columns = [name.strip() for name in next(reader)]
        rows = [
            [value.strip() or None for value in row]
            for row in reader
            if any(value.strip() for value in row)
        ]

    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.SQL(", ").join(sql.Placeholder() * len(columns)),
    )

    with conn.cursor() as cur:
        cur.executemany(query, rows)

    logger.info("import %s: %d rows", path.name, len(rows))


def import_stations(conn: psycopg.Connection) -> dict[str, int]:
    """Import stations and return their north-to-south order."""
    path = config.DATA_DIR / "stations.csv"
    rows = []

    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            station_id = row["station_id"].strip()
            name = row["name"].strip()
            sequence = int(row["seq"])
            rows.append((station_id, name, sequence))

    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO stations (station_id, name, southbound_seq)
            VALUES (%s, %s, %s)
            """,
            rows,
        )

    logger.info("import %s: %d rows", path.name, len(rows))
    return {station_id: sequence for station_id, _, sequence in rows}


def import_timetable(
    conn: psycopg.Connection, station_order: dict[str, int]
) -> None:
    """Import trains and generate their stops, dated runs, and seats."""
    path = config.DATA_DIR / "timetable.csv"

    day_count = (LAST_SERVICE_DATE - FIRST_SERVICE_DATE).days + 1
    service_dates = [
        FIRST_SERVICE_DATE + timedelta(days=offset)
        for offset in range(day_count)
    ]

    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        metadata = {"train_no", "direction", "days", "cars"}
        headers = set(reader.fieldnames or [])

        if not metadata.issubset(headers):
            raise ValueError("timetable.csv is missing required columns")

        station_columns = headers - metadata
        unknown_stations = station_columns - station_order.keys()
        if unknown_stations:
            raise ValueError(
                f"Unknown timetable stations: {', '.join(sorted(unknown_stations))}"
            )

        with conn.cursor() as cur:
            for row in reader:
                train_no = row["train_no"].strip()
                direction = row["direction"].strip().upper()
                car_count = int(row["cars"])
                days = row["days"].strip()

                if direction not in ("S", "N"):
                    raise ValueError(f"Invalid direction for train {train_no}")
                if not days or any(day not in "1234567" for day in days):
                    raise ValueError(f"Invalid operating days for train {train_no}")

                weekdays = {int(day) for day in days}

                ordered_stations = sorted(
                    station_columns,
                    key=station_order.__getitem__,
                    reverse=(direction == "N"),
                )

                stops = []
                for station_id in ordered_stations:
                    stop_time = row[station_id].strip()
                    if stop_time:
                        stops.append((station_id, time.fromisoformat(stop_time)))

                if len(stops) < 2:
                    raise ValueError(f"Train {train_no} must have at least two stops")

                cur.execute(
                    """
                    INSERT INTO trains (train_no, direction, car_count)
                    VALUES (%s, %s, %s)
                    """,
                    (train_no, direction, car_count),
                )

                cur.executemany(
                    """
                    INSERT INTO operating_days (train_no, weekday)
                    VALUES (%s, %s)
                    """,
                    [(train_no, weekday) for weekday in sorted(weekdays)],
                )

                cur.executemany(
                    """
                    INSERT INTO train_stops
                        (train_no, stop_seq, station_id, stop_time)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [
                        (train_no, sequence, station_id, stop_time)
                        for sequence, (station_id, stop_time)
                        in enumerate(stops, start=1)
                    ],
                )

                cur.executemany(
                    """
                    INSERT INTO train_runs (train_no, service_date)
                    VALUES (%s, %s)
                    """,
                    [
                        (train_no, service_date)
                        for service_date in service_dates
                        if service_date.isoweekday() in weekdays
                    ],
                )

                cur.executemany(
                    """
                    INSERT INTO seats (train_no, car_no, row_no, seat_letter)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [
                        (train_no, car_no, row_no, letter)
                        for car_no in range(1, car_count + 1)
                        for row_no in range(1, 5)
                        for letter in SEAT_LETTERS
                    ],
                )

    logger.info("import %s: trains, operating days, stops, runs, and seats", path.name)


def main() -> None:
    logging.basicConfig(
        level=config.LOG_LEVEL,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    with get_connection() as conn:
        if is_initialized(conn):
            logger.info("database already initialized, skip")
            return

        # Roll back the schema and all imports if any step fails.
        with conn.transaction():
            logger.info("run %s", config.SCHEMA_FILE.name)
            conn.execute(config.SCHEMA_FILE.read_text(encoding="utf-8"))
            import_csv(conn, "users")
            station_order = import_stations(conn)
            import_timetable(conn, station_order)

    logger.info("database initialized")


if __name__ == "__main__":
    main()