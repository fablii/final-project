from flask import Blueprint, jsonify, request

from app.api.common import (
    ApiError,
    available_seats,
    parse_date,
    parse_time,
    required_query,
    route_for_train,
    validate_station_pair,
)
from app.core.database import get_connection

trains_bp = Blueprint("trains", __name__)


@trains_bp.get("/stations")
def list_stations():
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT station_id, name FROM stations ORDER BY southbound_seq"
        ).fetchall()
    return jsonify(rows)


@trains_bp.get("/schedules")
def list_schedules():
    params = required_query("date", "from_station_id", "to_station_id")
    service_date = parse_date(params["date"])
    earliest = request.args.get("departure_time_from", "").strip()
    latest = request.args.get("departure_time_to", "").strip()
    earliest_time = parse_time(earliest, "departure_time_from") if earliest else None
    latest_time = parse_time(latest, "departure_time_to") if latest else None
    if earliest_time and latest_time and earliest_time > latest_time:
        raise ApiError(422, "INVALID_PARAMETER", "Departure time range is invalid")

    with get_connection() as conn:
        validate_station_pair(conn, params["from_station_id"], params["to_station_id"])
        query = """SELECT r.train_no, f.stop_seq AS from_seq, f.stop_time AS departure_time,
                          t.stop_seq AS to_seq, t.stop_time AS arrival_time
                   FROM train_runs r
                   JOIN train_stops f ON f.train_no = r.train_no
                   JOIN train_stops t ON t.train_no = r.train_no
                   WHERE r.service_date = %s
                     AND f.station_id = %s AND t.station_id = %s
                     AND f.stop_seq < t.stop_seq"""
        values = [service_date, params["from_station_id"], params["to_station_id"]]
        if earliest_time:
            query += " AND f.stop_time >= %s"
            values.append(earliest_time)
        if latest_time:
            query += " AND f.stop_time <= %s"
            values.append(latest_time)
        query += " ORDER BY f.stop_time, r.train_no"
        rows = conn.execute(query, values).fetchall()
        result = []
        for row in rows:
            free = available_seats(
                conn, row["train_no"], service_date, row["from_seq"], row["to_seq"]
            )
            result.append(
                {
                    "train_no": row["train_no"],
                    "date": service_date.isoformat(),
                    "departure_time": row["departure_time"].strftime("%H:%M"),
                    "arrival_time": row["arrival_time"].strftime("%H:%M"),
                    "remain_seats": len(free),
                }
            )
    return jsonify(result)


@trains_bp.get("/seats")
def list_available_seats():
    params = required_query("train_no", "date", "from_station_id", "to_station_id")
    service_date = parse_date(params["date"])
    with get_connection() as conn:
        run = conn.execute(
            "SELECT 1 FROM train_runs WHERE train_no = %s AND service_date = %s",
            (params["train_no"], service_date),
        ).fetchone()
        if not run:
            raise ApiError(404, "NOT_FOUND", "Train does not operate on this date")
        validate_station_pair(conn, params["from_station_id"], params["to_station_id"])
        route = route_for_train(
            conn,
            params["train_no"],
            params["from_station_id"],
            params["to_station_id"],
        )
        if not route:
            raise ApiError(422, "INVALID_PARAMETER", "Stations are not in travel order on this train")
        rows = available_seats(
            conn, params["train_no"], service_date, route["from_seq"], route["to_seq"]
        )
    seats = [
        {
            "seat_id": f"{row['car_no']}-{row['row_no']}{row['seat_letter']}",
            "car_no": row["car_no"],
            "row_no": row["row_no"],
            "seat_letter": row["seat_letter"],
        }
        for row in rows
    ]
    return jsonify({"available_seat_count": len(seats), "seats": seats})
