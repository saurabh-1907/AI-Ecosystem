---
title: Runbook - payment webhook backlog
kind: runbook
tags: [webhooks, on-call, queues]
created: 2025-08-19
---

Symptom: `webhook_queue_depth` > 10k. 1) Check provider status page. 2) Scale `webhook-worker` to 12 replicas.
3) If poison messages: move to DLQ with `make dlq-move ID=<id>`. Never purge the queue - events are not replayable.
