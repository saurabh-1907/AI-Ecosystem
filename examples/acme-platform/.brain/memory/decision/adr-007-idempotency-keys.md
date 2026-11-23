---
title: ADR-007 Idempotency keys on all write endpoints
kind: decision
tags: [api, payments, reliability]
created: 2025-06-02
pin: true
---

Every POST/PUT/PATCH endpoint requires an `Idempotency-Key` header. Keys are stored for 24h in `idempotency_keys`
(unique on `(merchant_id, key)`). Replays return the stored response. Reason: duplicate charges during retries in INC-2291.
