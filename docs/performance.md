# Performance

How many logs LogShed can receive, how fast it searches them, and how much disk and memory it needs. The speeds were measured on 2.0.0 beta builds on Unraid, with LogShed limited to one core (two threads) of an Intel Core i3-12100.

| Measure | Result |
|---|---|
| **Receiving logs** (UDP or TCP) | 10,000 logs per second for 5 minutes with none lost, while the web interface usually returned the newest logs in 16 to 24 ms, and 95% of the time within 72 ms |
| **50 million logs over 30 days** | 21.7 GiB on disk; full-text searches across all of them in about 30 to 40 ms; a count of every log in under 30 ms |
| **Retention** | A day of 1.7 million logs usually deleted in about half a second, with its disk space back within about a second |
| **Disk** | About 52 MB per 100,000 real homelab logs, full-text search index included |
| **Memory** | About 325 MB, as Unraid shows it for LogShed 2.0.0 on a homelab's real logs (file cache included) |

## How it was measured

- **Receiving:** the logs came from another machine on the same network, with 20 alert rules and 20 drop rules in place. LogShed used up to 1.2 of its two threads for UDP and 1.4 for TCP. 10,000 logs per second is the rate that was tested, not a measured limit. The web interface's 16 to 24 ms are medians.
- **Searching:** the 50 million logs were generated. Search times are the median of three warm runs. The first search after a quiet time takes longer, in one case 0.65 seconds.
- **Retention:** four of six runs took half a second or less. The other two took 2.6 and 3.4 seconds. No logs were lost in any of them.
- **Disk:** the figure comes from a copy of a real homelab's logs, stored by LogShed 1.4.0. The 50 million generated logs take the same space on 2.0.0 as on 1.4.0.
- **Memory:** measured after 20 hours of normal use, with about 525,000 logs stored.

If you send logs faster than LogShed can store them, see [Lose fewer UDP messages](guides/syslog.md#lose-fewer-udp-messages).
