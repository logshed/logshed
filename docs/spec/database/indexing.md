# Full-text indexing and database connections

## Asynchronous FTS5 Indexing Model & Worker Architecture
- **Supervised Background Task:** `FTSIndexWorker` ([`backend/app/services/fts_indexer.py`](../../../backend/app/services/fts_indexer.py)) runs as a supervised task under `_supervise_worker` in [`backend/app/main.py`](../../../backend/app/main.py). Worker failures are isolated, logged, and restarted with exponential backoff.
- **Decoupled Ingestion Pipeline:** Ingestion tasks (`QueueConsumer`) commit raw log rows to the day files ([Day Files](day-files.md)) without waiting for FTS indexing.
- **Sealing:** a pass that leaves nothing to index also seals finished days ([Sealing, Retention of Day Files and the Checks at Start-up](day-files.md#sealing-retention-of-day-files-and-the-checks-at-start-up)).
- **Per file:** each pass indexes one batch in each `open` day file with rows above its own `fts_index_state.last_indexed_id`, by `INSERT INTO logs_fts(rowid, app_name, source_alias, message) SELECT ... JOIN apps ... JOIN hosts ... WHERE logs.id > ? ORDER BY logs.id LIMIT ? RETURNING rowid`. `index_pending_logs` drains all of them.
- **Catch-Up Latency Target:** Catch-up latency target is <= 1000ms (empirically measured < 250ms).
- **Single-Statement Bulk Inserts with RETURNING rowid:**
  ```sql
  INSERT INTO logs_fts(rowid, app_name, source_alias, message)
  SELECT id, app_name, source_alias, message FROM logs
  WHERE id > ? ORDER BY id ASC LIMIT ?
  RETURNING rowid;
  ```
  Using `RETURNING rowid` allows the worker to atomically determine the highest rowid indexed in the batch and update `fts_index_state.last_indexed_id` within the same transaction.
- **Reactive Wake-Up & Fallback Polling:** `QueueConsumer` triggers `fts_indexer.notify_new_logs()` immediately upon committing a batch of logs to the database, waking up `FTSIndexWorker` via an internal `asyncio.Event` (`_wake_event`). A periodic polling interval (default 0.5s) serves as fallback in case of missed notifications, guaranteeing the <= 1000ms catch-up latency SLA.
- **Crash Resilience & State Tracking:** `fts_index_state.last_indexed_id` is committed atomically with each FTS insert batch. On worker crash or restart, indexing resumes from `last_indexed_id + 1`, eliminating duplicate or missing FTS rows.
- **Search Consistency Middleware:** When incoming search queries arrive at `/api/logs?query=...`, the middleware signals the supervised `FTSIndexWorker` via non-blocking event notification (`worker.notify_new_logs()`) to accelerate catch-up without stalling query execution threads. This ensures pending logs are indexed promptly while avoiding query latency bottlenecks under ingestion load.
- **Retention Coordination:** Retention pruning ([`backend/app/services/retention.py`](../../../backend/app/services/retention.py)) first indexes pending logs (`index_pending_logs`) unless the caller asks not to, then deletes whole expired day files, so no log is purged unsearchable-then-orphaned in an index that outlives it: a file's index goes with the file.
- **Graceful Shutdown Sequencing:** Lifespan shutdown stops log collectors (`SyslogServer`, `DockerTailer`), flushes the multiline assembler, stops `QueueConsumer` (drains queue to DB), then stops `FTSIndexWorker` (flushes pending unindexed logs to `logs_fts`), followed by `PruneWorker`, `StorageMetricsWorker`, `AlertEvaluator`, `DailyDigestWorker`, notification executor, and flushes drop filter counts.

## Thread-Local Connection Model & Concurrency
- **Thread-Local Connection Reuse:** In [`backend/app/api/deps.py`](../../../backend/app/api/deps.py), synchronous database reads and writes are dispatched to worker threads via `run_db_query(fn, custom_db_path)` using `asyncio.to_thread()`. `get_thread_connection(db_path: Path) -> sqlite3.Connection` maintains a thread-local dictionary `_thread_local.connections` keyed by resolved database path, reusing connections across sequential queries on worker threads. When a worker thread ends (its executor shuts down), the connections it cached, to `logs.db` and to day files, are closed in that thread (`backend/app/core/thread_end.py`), because only the opening thread may close an SQLite connection.
- **One-Time Pragma Execution:** Pragmas and row factory are configured only once per newly opened thread connection:
  `PRAGMA journal_mode=WAL;`
  `PRAGMA synchronous=NORMAL;`
  `PRAGMA busy_timeout=5000;`
  `PRAGMA foreign_keys=ON;`
  `PRAGMA secure_delete=ON;`
  `conn.row_factory = sqlite3.Row;`
- **Defensive Transaction Rollback Guard:** To prevent uncommitted transactions or dangling locks from leaking across thread pool invocations, `run_db_query` wraps query execution with defensive cleanup:
  ```python
  try:
      with conn:
          return fn(conn)
  finally:
      if conn.in_transaction:
          conn.rollback()
  ```
  This rollback guard prevents shared read locks on the WAL index (`-shm`) from blocking write checkpoints, allowing `PRAGMA wal_checkpoint(TRUNCATE)` to complete without contention.
- **Retiring Connections (`reset_all_db_connections`):** Connections are opened with `check_same_thread=True`, so only their own thread can close them. Each cached entry records the connection generation it was opened in; `reset_all_db_connections()` (called before `execute_vacuum` runs `VACUUM`) increments the generation and closes the calling thread's connections at once. Every other thread closes its stale connection and opens a fresh one the next time it calls `get_thread_connection`, so no query after a compact runs on a connection from before it. An idle thread keeps its old connection open until its next use.
- **Connection Teardown Hook:** `close_thread_local_connections()` closes all cached connections on the calling thread and clears the dictionary, ensuring clean test fixture teardown and process exit.
