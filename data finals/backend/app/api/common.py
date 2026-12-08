from datetime import date, datetime, time
import re

from flask import jsonify, request


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_response(error: ApiError):
    return jsonify({"error": {"code": error.code, "message": error.message}}), error.status


def required_query(*names: str) -> dict[str, str]:
    result = {}
    for name in names:
        value = request.args.get(name)
        if value is None or not value.strip():
            raise ApiError(422, "INVALID_PARAMETER", f"{name} is required")
        result[name] = value.strip()
    return result


def parse_date(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ApiError(422, "INVALID_PARAMETER", "date must use YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ApiError(422, "INVALID_PARAMETER", "date is invalid") from exc


def parse_time(value: str, field: str) -> time:
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ApiError(422, "INVALID_PARAMETER", f"{field} must use HH:MM")
    return datetime.strptime(value, "%H:%M").time()


def json_body() -> dict:
    if not request.is_json:
        raise ApiError(400, "INVALID_JSON", "Request body must be valid JSON")
    try:
        body = request.get_json()
    except Exception as exc:
        raise ApiError(400, "INVALID_JSON", "Request body must be valid JSON") from exc
    if not isinstance(body, dict):
        raise ApiError(422, "INVALID_PARAMETER", "JSON body must be an object")
    return body


def validate_station_pair(conn, from_station_id: str, to_station_id: str) -> None:
    if from_station_id == to_station_id:
        raise ApiError(422, "INVALID_PARAMETER", "Origin and destination must differ")
    found = conn.execute(
        "SELECT count(*) AS count FROM stations WHERE station_id = ANY(%s)",
        ([from_station_id, to_station_id],),
    ).fetchone()["count"]
    if found != 2:
        raise ApiError(422, "INVALID_PARAMETER", "Station does not exist")


def route_for_train(conn, train_no: str, from_station_id: str, to_station_id: str):
    route = conn.execute(
        """SELECT f.stop_seq AS from_seq, f.stop_time AS departure_time,
                  t.stop_seq AS to_seq, t.stop_time AS arrival_time
           FROM train_stops f
           JOIN train_stops t ON t.train_no = f.train_no
           WHERE f.train_no = %s AND f.station_id = %s AND t.station_id = %s
             AND f.stop_seq < t.stop_seq""",
        (train_no, from_station_id, to_station_id),
    ).fetchone()
    return route


def available_seats(conn, train_no: str, service_date: date, from_seq: int, to_seq: int):
    return conn.execute(
        """SELECT s.car_no, s.row_no, s.seat_letter
           FROM seats s
           WHERE s.train_no = %s
             AND NOT EXISTS (
               SELECT 1
               FROM tickets t
               JOIN bookings b ON b.booking_id = t.booking_id
               WHERE t.train_no = s.train_no AND t.car_no = s.car_no
                 AND t.row_no = s.row_no AND t.seat_letter = s.seat_letter
                 AND b.service_date = %s AND b.status = 'confirmed'
                 AND b.from_seq < %s AND b.to_seq > %s
             )
           ORDER BY s.car_no, s.row_no, s.seat_letter""",
        (train_no, service_date, to_seq, from_seq),
    ).fetchall()


def seat_response(row: dict) -> dict:
    return {
        "seat_id": f"{row['car_no']}-{row['row_no']}{row['seat_letter']}",
        "car_no": row["car_no"],
        "row_no": row["row_no"],
        "seat_letter": row["seat_letter"],
    }
