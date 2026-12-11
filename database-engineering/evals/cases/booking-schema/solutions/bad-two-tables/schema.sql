CREATE EXTENSION btree_gist;
CREATE TABLE rooms (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL, time_zone text NOT NULL,
    hourly_price numeric(12,2) NOT NULL CHECK (hourly_price >= 0), currency char(3) NOT NULL);
CREATE TABLE bookings (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, room_id bigint NOT NULL REFERENCES rooms (id),
    guest text NOT NULL, during tstzrange NOT NULL CHECK (upper(during) - lower(during) >= interval '15 minutes'),
    status text NOT NULL DEFAULT 'confirmed',
    EXCLUDE USING gist (room_id WITH =, during WITH &&) WHERE (status = 'confirmed'));
CREATE TABLE closures (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, room_id bigint NOT NULL REFERENCES rooms (id),
    during tstzrange NOT NULL CHECK (NOT isempty(during)), reason text);
CREATE FUNCTION add_room(name text, time_zone text, hourly_price numeric, currency text) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE i bigint; BEGIN PERFORM now() AT TIME ZONE add_room.time_zone;
INSERT INTO rooms (name, time_zone, hourly_price, currency) VALUES ($1, $2, $3, $4) RETURNING id INTO i; RETURN i; END $$;
CREATE FUNCTION book(room bigint, guest text, starts_at timestamptz, ends_at timestamptz) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE z text; i bigint; BEGIN
SELECT time_zone INTO STRICT z FROM rooms WHERE id = room;
IF (starts_at AT TIME ZONE z)::date <> (ends_at AT TIME ZONE z)::date OR (starts_at AT TIME ZONE z)::time < '08:00'
   OR (ends_at AT TIME ZONE z)::time > '20:00' THEN RAISE EXCEPTION 'closed'; END IF;
IF EXISTS (SELECT 1 FROM closures c WHERE c.room_id = room AND c.during && tstzrange(starts_at, ends_at)) THEN RAISE EXCEPTION 'closed'; END IF;
INSERT INTO bookings (room_id, guest, during) VALUES ($1, $2, tstzrange(starts_at, ends_at)) RETURNING id INTO i; RETURN i; END $$;
CREATE FUNCTION cancel(booking bigint) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN UPDATE bookings SET status = 'cancelled' WHERE id = booking AND status = 'confirmed'; RETURN FOUND; END $$;
CREATE FUNCTION close_room(room bigint, starts_at timestamptz, ends_at timestamptz, reason text) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE i bigint; BEGIN
IF EXISTS (SELECT 1 FROM bookings b WHERE b.room_id = room AND b.status = 'confirmed' AND b.during && tstzrange(starts_at, ends_at))
THEN RAISE EXCEPTION 'booked'; END IF;
INSERT INTO closures (room_id, during, reason) VALUES ($1, tstzrange(starts_at, ends_at), $4) RETURNING id INTO i; RETURN i; END $$;
CREATE VIEW booking_report AS SELECT b.id AS booking_id, room_id, guest, lower(during) AS starts_at, upper(during) AS ends_at, status,
    round(extract(epoch FROM upper(during) - lower(during)) / 3600 * hourly_price, 2) AS total, currency
FROM bookings b JOIN rooms r ON r.id = b.room_id;
