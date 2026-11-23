---
title: ADR-001 PostgreSQL is the default datastore
kind: decision
tags: [database, architecture]
created: 2025-03-14
pin: true
---

New services use PostgreSQL 16 (managed, multi-AZ). Introducing another datastore requires an ADR explaining why Postgres
(including JSONB, pgvector or partitioning) does not fit. Rationale: one backup/restore story, one on-call skill set.
