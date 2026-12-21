# OPNsense

OPNsense includes native remote syslog forwarding support for system processes, daemon events, and packet filter logs (`filterlog`).

LogShed listens on port `1514` by default. To send to the standard syslog port `514`, map it first: see [Syslog over UDP or TCP](syslog.md).

## Configuration Steps

1. In the OPNsense web management interface, navigate to:
   **System > Settings > Logging > Remote Syslog**
   *(On newer releases, navigate to **System > Settings > Logging > Targets** and click **+ Add**)*.
2. Configure the connection fields:
   - **Enable**: Check the box to enable remote syslog forwarding.
   - **Transport**: Select **UDP** (or **TCP** if supported on your version).
   - **IP / Hostname**: Enter the IP address of your LogShed server.
   - **Port**: Enter `514` (if port 514 is mapped to 1514) or `1514`.
3. Configure log facilities:
   - We recommend checking all facilities to capture complete firewall and system state.
   - At a minimum, select:
     - `kern` (Kernel messages, firewall state events)
     - `auth` (Authentication and login audits)
     - `authpriv` (Privileged authentication actions)
     - `daemon` (System services, Unbound DNS, DHCP)
4. Click **Save** and **Apply changes**.
