# Specification: Ingestion & In-Memory Pipeline

How logs arrive, are buffered, matched against rules and stored. Part of the [technical specification](../SPEC.md).

- [Syslog and HTTP ingest](pipeline/syslog.md)
- [Docker ingestion](pipeline/docker.md)
- [Queue, rules and storing logs](pipeline/queue.md)

The old headings, with where their text is now:

## 1. Syslog Ingestion (`SyslogServer`)

Now in [Syslog and HTTP ingest](pipeline/syslog.md#syslog-ingestion-syslogserver).

## 2. Docker Ingestion (`DockerTailer`)

Now in [Docker ingestion](pipeline/docker.md).

## 3. Keyed Multiline Assembler

Now in [Queue, rules and storing logs](pipeline/queue.md#keyed-multiline-assembler).

## 4. Raw Log Storage

Now in [Queue, rules and storing logs](pipeline/queue.md#raw-log-storage).

## 5. Bounded Buffer & In-Memory Pipeline (`QueueConsumer`)

Now in [Queue, rules and storing logs](pipeline/queue.md#bounded-buffer--in-memory-pipeline-queueconsumer), [Syslog and HTTP ingest](pipeline/syslog.md).

## 6. Internal Application Logs (`InternalLogHandler`)

Now in [Queue, rules and storing logs](pipeline/queue.md#internal-application-logs-internalloghandler).
