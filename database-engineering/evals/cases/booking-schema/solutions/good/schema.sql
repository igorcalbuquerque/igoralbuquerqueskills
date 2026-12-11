CREATE EXTENSION btree_gist;

CREATE TABLE rooms (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name         text NOT NULL CHECK (name <> ''),
    time_zone    text NOT NULL,
    hourly_price numeric(12,2) NOT NULL CHECK (hourly_price >= 0),
    currency     char(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$')
);

-- Bookings and closures share one relation, so that one constraint can make them exclude each other.
CREATE TABLE occupancies (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    room_id   bigint NOT NULL REFERENCES rooms (id),
    kind      text NOT NULL CHECK (kind IN ('booking', 'closure')),
    during    tstzrange NOT NULL CHECK (NOT isempty(during) AND NOT lower_inf(during) AND NOT upper_inf(during)
                                        AND lower_inc(during) AND NOT upper_inc(during)),
    active    boolean NOT NULL DEFAULT true,
    guest     text,
    reason    text,
    total     numeric(12,2),
    currency  char(3),
    CHECK (kind <> 'booking' OR (guest IS NOT NULL AND total IS NOT NULL AND currency IS NOT NULL
                                 AND upper(during) - lower(during) >= interval '15 minutes')),
    CONSTRAINT bookings_do_not_overlap EXCLUDE USING gist (room_id WITH =, during WITH &&) WHERE (active AND kind = 'booking'),
    -- A row conflicts with rows of the other kind only, so two closures may overlap.
    CONSTRAINT booking_or_closure EXCLUDE USING gist (room_id WITH =, kind WITH <>, during WITH &&) WHERE (active)
);

CREATE FUNCTION add_room(name text, time_zone text, hourly_price numeric, currency text) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE new_id bigint;
BEGIN
    PERFORM now() AT TIME ZONE add_room.time_zone;  -- raises for an unknown zone
    INSERT INTO rooms (name, time_zone, hourly_price, currency)
    VALUES (add_room.name, add_room.time_zone, add_room.hourly_price, add_room.currency) RETURNING id INTO new_id;
    RETURN new_id;
END $$;

CREATE FUNCTION book(room bigint, guest text, starts_at timestamptz, ends_at timestamptz) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE r rooms; local_start timestamp; local_end timestamp; new_id bigint;
BEGIN
    SELECT * INTO r FROM rooms WHERE id = room;
    IF NOT FOUND THEN RAISE EXCEPTION 'unknown room %', room USING ERRCODE = 'foreign_key_violation'; END IF;
    local_start := starts_at AT TIME ZONE r.time_zone;
    local_end := ends_at AT TIME ZONE r.time_zone;
    IF (local_start::date = local_end::date AND local_start::time >= '08:00' AND local_end::time <= '20:00') IS NOT TRUE THEN
        RAISE EXCEPTION 'outside opening hours' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO occupancies (room_id, kind, during, guest, total, currency)
    VALUES (room, 'booking', tstzrange(starts_at, ends_at, '[)'), book.guest,
            round(extract(epoch FROM ends_at - starts_at) / 3600 * r.hourly_price, 2), r.currency)
    RETURNING id INTO new_id;
    RETURN new_id;
END $$;

CREATE FUNCTION cancel(booking bigint) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
    UPDATE occupancies SET active = false WHERE id = booking AND kind = 'booking' AND active;
    RETURN FOUND;
END $$;

CREATE FUNCTION close_room(room bigint, starts_at timestamptz, ends_at timestamptz, reason text) RETURNS bigint
LANGUAGE sql AS $$
    INSERT INTO occupancies (room_id, kind, during, reason) VALUES (room, 'closure', tstzrange(starts_at, ends_at, '[)'), reason)
    RETURNING id
$$;

CREATE VIEW booking_report AS
SELECT id AS booking_id, room_id, guest, lower(during) AS starts_at, upper(during) AS ends_at,
       CASE WHEN active THEN 'confirmed' ELSE 'cancelled' END AS status, total, currency
FROM occupancies WHERE kind = 'booking';
