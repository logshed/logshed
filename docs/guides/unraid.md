# Unraid

Send an Unraid server's own system log to LogShed: array and disk messages, the kernel, Docker and plugins. This works whether LogShed runs on the same server or on another machine.

This page is about the server itself. To install LogShed on Unraid, see [Install LogShed](../install.md#unraid). The logs of your containers arrive another way: see [Docker containers](docker.md).

## What you need

- LogShed's IP address. If LogShed runs on this server, that is the server's own address, unless you gave the container its own.
- LogShed's syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514). A container with its own IP address always uses `1514`.

## If LogShed has its own IP address on this server

Unraid normally keeps the server from reaching a container that has its own address, for example on `br0`. If that is how your LogShed runs, allow it first:

1. Go to **Settings > Docker** and turn on **Advanced View**.
2. Look at **Host access to custom networks**. If it says **Enabled**, there is nothing to change.
3. If it says **Disabled**, set **Enable Docker** to **No** and select **Apply**. This stops all your containers.
4. Set **Host access to custom networks** to **Enabled**, set **Enable Docker** back to **Yes** and select **Apply**.

## Set up Unraid

1. Go to **Settings > Syslog Server**.
2. Fill in the three fields beside **Remote syslog server**:
   - **Address**: LogShed's IP address.
   - **Protocol**: **TCP**. [UDP or TCP](syslog.md#udp-or-tcp-syslog) explains the difference.
   - **Port**: `1514` (or `514` if you mapped it).
3. Select **Apply**.

You can leave **Local syslog server** set to **Disabled**. It is for receiving logs on Unraid, not for sending them.

## Check that logs arrive

Open a terminal on Unraid and run:

```bash
logger "Hello from Unraid"
```

Then open the **Console** in LogShed. The message and later logs appear under the name the server reports, or its IP address if it reports none. To choose the name yourself, [add a host alias](host-aliases.md).

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).

## Keep the last logs before a crash

If LogShed runs on the same server, it stops when the server does, so the last lines before a crash can be missing. To keep them, run LogShed on another machine, or also set **Mirror syslog to boot drive** to **Yes** while you look for the cause. Mirroring writes to the boot drive all the time, so turn it off afterwards.
