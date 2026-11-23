---
title: INC-2291 retries caused duplicate charges
kind: lesson
tags: [incident, payments, retries]
created: 2025-05-28
---

Client SDK retried on timeout without idempotency keys; 312 customers were double-charged. Lesson: retries are only safe on
idempotent operations; see ADR-007.
