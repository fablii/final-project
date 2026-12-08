CREATE TABLE users (
    user_id VARCHAR(20) PRIMARY KEY,
    name    VARCHAR(50) NOT NULL CHECK (btrim(name) <> ''),
    phone   VARCHAR(20)
);
CREATE TABLE stations (
    station_id VARCHAR(20) PRIMARY KEY,
    name VARCHAR(100) NOT NULL CHECK (btrim(name) <> ''),
    southbound_seq INTEGER NOT NULL UNIQUE CHECK (southbound_seq > 0)
);

CREATE TABLE trains (
    train_no VARCHAR(20) PRIMARY KEY,
    direction CHAR(1) NOT NULL CHECK (direction IN ('S', 'N')),
    car_count INTEGER NOT NULL CHECK (car_count > 0)
);

CREATE TABLE operating_days (
    train_no VARCHAR(20) NOT NULL REFERENCES trains(train_no) ON DELETE CASCADE,
    weekday SMALLINT NOT NULL CHECK (weekday BETWEEN 1 AND 7),
    PRIMARY KEY (train_no, weekday)
);

CREATE TABLE train_runs (
    train_no VARCHAR(20) NOT NULL REFERENCES trains(train_no) ON DELETE CASCADE,
    service_date DATE NOT NULL,
    PRIMARY KEY (train_no, service_date)
);

CREATE TABLE train_stops (
    train_no VARCHAR(20) NOT NULL REFERENCES trains(train_no) ON DELETE CASCADE,
    stop_seq INTEGER NOT NULL CHECK (stop_seq > 0),
    station_id VARCHAR(20) NOT NULL REFERENCES stations(station_id),
    stop_time TIME NOT NULL,
    PRIMARY KEY (train_no, stop_seq),
    UNIQUE (train_no, station_id)
);

CREATE TABLE seats (
    train_no VARCHAR(20) NOT NULL REFERENCES trains(train_no) ON DELETE CASCADE,
    car_no INTEGER NOT NULL CHECK (car_no > 0),
    row_no INTEGER NOT NULL CHECK (row_no BETWEEN 1 AND 4),
    seat_letter CHAR(1) NOT NULL CHECK (seat_letter IN ('A', 'B', 'C', 'D', 'E')),
    PRIMARY KEY (train_no, car_no, row_no, seat_letter)
);

CREATE TABLE bookings (
    booking_id VARCHAR(40) PRIMARY KEY,
    user_id VARCHAR(20) NOT NULL REFERENCES users(user_id),
    train_no VARCHAR(20) NOT NULL,
    service_date DATE NOT NULL,
    from_seq INTEGER NOT NULL,
    to_seq INTEGER NOT NULL,
    status VARCHAR(12) NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'cancelled')),
    preference VARCHAR(10) CHECK (preference IN ('window', 'aisle')),
    adjacent BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (from_seq < to_seq),
    UNIQUE (booking_id, train_no),
    FOREIGN KEY (train_no, service_date) REFERENCES train_runs(train_no, service_date),
    FOREIGN KEY (train_no, from_seq) REFERENCES train_stops(train_no, stop_seq),
    FOREIGN KEY (train_no, to_seq) REFERENCES train_stops(train_no, stop_seq)
);

CREATE TABLE tickets (
    booking_id VARCHAR(40) NOT NULL,
    ticket_no SMALLINT NOT NULL CHECK (ticket_no BETWEEN 1 AND 5),
    train_no VARCHAR(20) NOT NULL,
    car_no INTEGER NOT NULL,
    row_no INTEGER NOT NULL,
    seat_letter CHAR(1) NOT NULL,
    PRIMARY KEY (booking_id, ticket_no),
    FOREIGN KEY (booking_id, train_no) REFERENCES bookings(booking_id, train_no) ON DELETE CASCADE,
    FOREIGN KEY (train_no, car_no, row_no, seat_letter)
        REFERENCES seats(train_no, car_no, row_no, seat_letter)
);

CREATE INDEX idx_train_stops_station ON train_stops(station_id, train_no, stop_seq);
CREATE INDEX idx_runs_date ON train_runs(service_date, train_no);
CREATE INDEX idx_bookings_run_status ON bookings(train_no, service_date, status, from_seq, to_seq);
CREATE INDEX idx_bookings_user ON bookings(user_id, created_at DESC);
CREATE INDEX idx_tickets_seat ON tickets(train_no, car_no, row_no, seat_letter);
