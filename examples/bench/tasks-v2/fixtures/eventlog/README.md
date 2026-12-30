# evlog

An account's balance is rebuilt by replaying its event log (`evlog.replay.balance`).

Required behaviour, which the current code does not have:

1. Events are applied in time order, whatever order the log lists them in. Timestamps are
   written like `2024-3-9 7:05` (month, day and hour are not zero-padded).
2. The log may hold retried writes: an event id seen more than once is applied once.
3. A `withdraw` that would take the balance below zero is skipped, not applied.
