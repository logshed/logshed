# Performance

How many logs LogShed can receive, how fast it searches them, and how much disk and memory it needs. The speeds were measured on 1.4.0 development builds, using one core (two threads) of an Intel Core i3-12100 on Unraid.

| Measure | Result |
|---|---|
| **Receiving logs** (UDP or TCP) | 10,000 logs per second for 5 minutes with none lost, while the web interface returned the newest logs in a median of 10 to 11 ms (95% within 35 ms) |
| **50 million logs over 30 days** | 21.7 GiB on disk; full-text searches across all of them in about 40 to 50 ms; a count of every log in under 30 ms |
| **Retention** | A day of 1.7 million logs deleted in 0.35 s, with its disk space back at once |
| **Upgrade to 1.4.0** | A 50-million-log database upgraded in about 8 s |
| **Disk** | About 52 MB per 100,000 real homelab logs, full-text search index included |
| **Memory** | About 300 MB, as Unraid shows it for LogShed 1.5.0 on a homelab's real logs (file cache included) |

## How it was measured

- **Receiving:** the logs came from another machine on the same network. 10,000 logs per second is close to the most one core stores, so it is the rate that was tested, not a limit with room to spare.
- **Searching:** the 50 million logs were generated. Search times are the median of three warm runs.
- **Disk:** the figure comes from a copy of a real homelab's logs.

If you send logs faster than LogShed can store them, see [Lose fewer UDP messages](guides/syslog.md#lose-fewer-udp-messages).
