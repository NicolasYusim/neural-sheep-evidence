# Resource-bound execution: network litmus tests

Real loopback HTTP, separate processes and separate database files. No cross-database atomicity is assumed.

| Scenario | Check passed | Committed effects |
|---|---|---:|
| normal | True | 1 |
| acknowledged_revocation | True | 0 |
| lost_fence_ack | True | 0 |
| pending_window | True | 1 |
| partition_expiry | True | 0 |
| fence_races_request | True | 0 |
| lost_execution_ack | True | 1 |
| resource_precondition | True | 0 |
| transaction_rollback | True | 1 |

The `pending_window` case intentionally allows one previously issued ticket before the resource acknowledges revocation. A pending authority record is not an effective resource-side revocation. New tickets and lease renewals stop while pending. An acknowledged fence prevents older-generation effects; a partition eventually stops old tickets when their bounded lease/deadline expires.

These nine deterministic protocol cases are nine test constructions, not nine independently sampled agent tasks. The barriers deliberately control arrival order. They do not estimate real-network failure rates or tail latency.

HTTP is unencrypted loopback with fresh bearer/HMAC credentials. A production service needs authenticated transport, resource-specific enforcement and operational clock/recovery assumptions. No arbitrary third-party API gains these guarantees automatically.
