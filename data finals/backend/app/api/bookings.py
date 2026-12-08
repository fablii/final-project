from collections import defaultdict
from datetime import date
from uuid import uuid4

from flask import Blueprint, jsonify, request

from app.api.common import (
    ApiError,
    available_seats,
    json_body,
    parse_date,
    required_query,
    route_for_train,
    seat_response,
    validate_station_pair,
)
from app.core.database import get_connection

bookings_bp = Blueprint("bookings", __name__)
LETTERS = "ABCDE"


def lock_train_run(conn, train_no: str, service_date: date) -> None:
    # Serialize all allocations and cancellations for one train on one date.
    # This prevents two transactions from choosing the same segment-compatible seat.
    lock_key = f"{train_no}:{service_date.isoformat()}"
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (lock_key,))


def booking_payload(conn, booking_id: str) -> dict:
    booking = conn.execute(
        """SELECT b.booking_id, b.user_id, b.train_no, b.service_date,
                  fs.station_id AS from_station_id, ts.station_id AS to_station_id,
                  fs.stop_time AS departure_time, ts.stop_time AS arrival_time,
                  b.from_seq, b.to_seq, b.status, b.preference, b.adjacent
           FROM bookings b
           JOIN train_stops fs ON fs.train_no = b.train_no AND fs.stop_seq = b.from_seq
           JOIN train_stops ts ON ts.train_no = b.train_no AND ts.stop_seq = b.to_seq
           WHERE b.booking_id = %s""",
        (booking_id,),
    ).fetchone()
    if not booking:
        raise ApiError(404, "NOT_FOUND", "Booking does not exist")
    tickets = conn.execute(
        """SELECT car_no, row_no, seat_letter FROM tickets
           WHERE booking_id = %s ORDER BY car_no, row_no, seat_letter""",
        (booking_id,),
    ).fetchall()
    seats = [seat_response(ticket) for ticket in tickets]
    preference = booking["preference"]
    adjacent = booking["adjacent"]
    return {
        "booking_id": booking["booking_id"],
        "user_id": booking["user_id"],
        "train_no": booking["train_no"],
        "date": booking["service_date"].isoformat(),
        "from_station_id": booking["from_station_id"],
        "to_station_id": booking["to_station_id"],
        "departure_time": booking["departure_time"].strftime("%H:%M"),
        "arrival_time": booking["arrival_time"].strftime("%H:%M"),
        "seat_count": len(seats),
        "seats": seats,
        "preference": preference,
        "preference_met": None if preference is None else True,
        "adjacent_met": True if adjacent else None,
        "status": booking["status"],
    }


def contiguous_group(rows: list[dict], count: int) -> list[dict] | None:
    by_row = defaultdict(set)
    by_seat = {}
    for row in rows:
        key = (row["car_no"], row["row_no"])
        by_row[key].add(row["seat_letter"])
        by_seat[(key, row["seat_letter"])] = row
    for key in sorted(by_row):
        letters = by_row[key]
        for start in range(len(LETTERS) - count + 1):
            group_letters = LETTERS[start : start + count]
            if all(letter in letters for letter in group_letters):
                return [by_seat[(key, letter)] for letter in group_letters]
    return None


@bookings_bp.route("/bookings", methods=["GET", "POST"])
def bookings_collection():
    if request.method == "GET":
        return list_bookings()
    return create_booking()


def list_bookings():
    params = required_query("user_id")
    booking_id = request.args.get("booking_id", "").strip()
    with get_connection() as conn:
        user = conn.execute(
            "SELECT 1 FROM users WHERE user_id = %s", (params["user_id"],)
        ).fetchone()
        if not user:
            raise ApiError(422, "INVALID_PARAMETER", "User does not exist")
        if booking_id:
            ids = conn.execute(
                "SELECT booking_id FROM bookings WHERE user_id = %s AND booking_id = %s",
                (params["user_id"], booking_id),
            ).fetchall()
        else:
            ids = conn.execute(
                "SELECT booking_id FROM bookings WHERE user_id = %s ORDER BY created_at DESC, booking_id",
                (params["user_id"],),
            ).fetchall()
        payload = [booking_payload(conn, row["booking_id"]) for row in ids]
    return jsonify(payload)


def create_booking():
    body = json_body()
    required = (
        "user_id",
        "train_no",
        "date",
        "from_station_id",
        "to_station_id",
        "seat_count",
    )
    values = {}
    for key in required:
        value = body.get(key)
        if key == "seat_count":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ApiError(422, "INVALID_PARAMETER", "seat_count must be an integer")
            values[key] = value
        elif not isinstance(value, str) or not value.strip():
            raise ApiError(422, "INVALID_PARAMETER", f"{key} is required")
        else:
            values[key] = value.strip()

    count = values["seat_count"]
    if count < 1 or count > 5:
        raise ApiError(422, "INVALID_PARAMETER", "seat_count must be from 1 to 5")
    preference = body.get("preference")
    if preference is not None and preference not in ("window", "aisle"):
        raise ApiError(422, "INVALID_PARAMETER", "preference must be window, aisle, or null")
    adjacent = body.get("adjacent", False)
    if not isinstance(adjacent, bool):
        raise ApiError(422, "INVALID_PARAMETER", "adjacent must be a boolean")
    if count > 1 and preference is not None:
        raise ApiError(422, "INVALID_PARAMETER", "preference applies only to a single ticket")
    if count == 1 and adjacent:
        raise ApiError(422, "INVALID_PARAMETER", "adjacent applies only to multiple tickets")
    service_date = parse_date(values["date"])

    with get_connection() as conn:
        with conn.transaction():
            user = conn.execute(
                "SELECT 1 FROM users WHERE user_id = %s", (values["user_id"],)
            ).fetchone()
            if not user:
                raise ApiError(422, "INVALID_PARAMETER", "User does not exist")
            run = conn.execute(
                "SELECT 1 FROM train_runs WHERE train_no = %s AND service_date = %s",
                (values["train_no"], service_date),
            ).fetchone()
            if not run:
                raise ApiError(404, "NOT_FOUND", "Train does not operate on this date")
            validate_station_pair(conn, values["from_station_id"], values["to_station_id"])
            route = route_for_train(
                conn,
                values["train_no"],
                values["from_station_id"],
                values["to_station_id"],
            )
            if not route:
                raise ApiError(422, "INVALID_PARAMETER", "Stations are not in travel order on this train")

            lock_train_run(conn, values["train_no"], service_date)
            free = available_seats(
                conn,
                values["train_no"],
                service_date,
                route["from_seq"],
                route["to_seq"],
            )
            if len(free) < count:
                raise ApiError(409, "NO_SEAT", "Not enough seats are available for this trip")

            selected = free
            if preference is not None:
                wanted = {"A", "E"} if preference == "window" else {"C", "D"}
                selected = [row for row in free if row["seat_letter"] in wanted]
                if not selected:
                    raise ApiError(409, "NO_PREFERENCE", "No available seat meets this preference")
                selected = selected[:1]
            elif adjacent:
                group = contiguous_group(free, count)
                if group is None:
                    raise ApiError(409, "NO_ADJACENT_SEATS", "No required adjacent seat group is available")
                selected = group
            else:
                selected = free[:count]

            booking_id = "B" + uuid4().hex
            conn.execute(
                """INSERT INTO bookings
                   (booking_id, user_id, train_no, service_date, from_seq, to_seq,
                    status, preference, adjacent)
                   VALUES (%s, %s, %s, %s, %s, %s, 'confirmed', %s, %s)""",
                (
                    booking_id,
                    values["user_id"],
                    values["train_no"],
                    service_date,
                    route["from_seq"],
                    route["to_seq"],
                    preference,
                    adjacent,
                ),
            )
            with conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO tickets
                       (booking_id, ticket_no, train_no, car_no, row_no, seat_letter)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    [
                        (
                            booking_id,
                            index,
                            values["train_no"],
                            seat["car_no"],
                            seat["row_no"],
                            seat["seat_letter"],
                        )
                        for index, seat in enumerate(selected, start=1)
                    ],
                )
            payload = booking_payload(conn, booking_id)
    return jsonify(payload), 200


@bookings_bp.post("/bookings/<booking_id>/cancel")
def cancel_booking(booking_id: str):
    body = json_body()
    user_id = body.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise ApiError(422, "INVALID_PARAMETER", "user_id is required")
    user_id = user_id.strip()
    with get_connection() as conn:
        with conn.transaction():
            owned = conn.execute(
                """SELECT train_no, service_date FROM bookings
                   WHERE booking_id = %s AND user_id = %s""",
                (booking_id, user_id),
            ).fetchone()
            if not owned:
                raise ApiError(404, "NOT_FOUND", "Booking does not exist for this user")
            lock_train_run(conn, owned["train_no"], owned["service_date"])
            booking = conn.execute(
                """SELECT status FROM bookings
                   WHERE booking_id = %s AND user_id = %s FOR UPDATE""",
                (booking_id, user_id),
            ).fetchone()
            if not booking:
                raise ApiError(404, "NOT_FOUND", "Booking does not exist for this user")
            if booking["status"] == "cancelled":
                raise ApiError(409, "ALREADY_CANCELLED", "Booking has already been cancelled")
            conn.execute(
                "UPDATE bookings SET status = 'cancelled' WHERE booking_id = %s",
                (booking_id,),
            )
            payload = booking_payload(conn, booking_id)
    return jsonify(payload)
