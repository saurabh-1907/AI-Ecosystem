"""Batch backfill template: idempotent, resumable, throttled."""
BATCH = 5_000

def backfill(conn, last_id: int = 0) -> None:
    while True:
        rows = conn.execute(
            "UPDATE payments SET amount_cents = amount * 100 "
            "WHERE id IN (SELECT id FROM payments WHERE id > %s AND amount_cents IS NULL ORDER BY id LIMIT %s) "
            "RETURNING id",
            (last_id, BATCH),
        ).fetchall()
        if not rows:
            return
        last_id = max(r[0] for r in rows)
        conn.commit()
