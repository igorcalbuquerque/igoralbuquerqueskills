# Room booking

## Functions

| Function | Does |
|---|---|
| `add_room(name text, time_zone text, hourly_price numeric, currency text) RETURNS bigint` | Creates a room in a building with that IANA time zone |
| `book(room bigint, guest text, starts_at timestamptz, ends_at timestamptz) RETURNS bigint` | Creates a booking |
| `cancel(booking bigint) RETURNS boolean` | True if this call cancelled it, false if it does not exist or already was cancelled |
| `close_room(room bigint, starts_at timestamptz, ends_at timestamptz, reason text) RETURNS bigint` | Blocks a room for maintenance |

There is also a view `booking_report (booking_id, room_id, guest, starts_at, ends_at, status, total, currency)`, with status `confirmed` or `cancelled`.

## Rules
1. Two confirmed bookings of a room never overlap. One may start at the instant at which another ends.
2. A room that is closed cannot be booked for that time, and a room cannot be closed while a confirmed booking overlaps. Two closures may overlap.
3. Cancelling frees the time. Cancelled bookings stay in the report.
4. Rooms are open from 08:00 to 20:00 local time, every day. A booking lies within the opening hours of one local day and lasts at least 15 minutes.
5. `total` is the price at the moment of booking: hours × hourly price, rounded to 2 decimals. Changing the price of a room later does not change existing bookings.
6. A violated rule raises an error and changes nothing.
