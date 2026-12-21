# UniFi Network

UniFi Network controllers and gateways (UniFi Dream Machine, Dream Router, Cloud Gateway, or self-hosted UniFi Network Application) forward access point, switch, and security gateway events using standard syslog.

LogShed listens on port `1514` by default. To send to the standard syslog port `514`, map it first: see [Syslog over UDP or TCP](syslog.md).

## Configuration Steps

1. Log into your UniFi Network application interface.
2. Navigate to:
   **Settings > System > Advanced > Remote Logging**
3. Enable the **Syslog** toggle.
4. Fill in the connection settings:
   - **IP Address**: Enter the IP address of your LogShed server.
   - **Port**: Enter `514` (or `1514`).
5. Choose your desired logging level (e.g. **Normal** or **Debug**).
6. Click **Apply Changes**.

## UniFi Log Facility Note

UniFi gateways, switches, and access points typically dispatch syslog messages under the `local0` or `daemon` facilities. Events from UniFi include Wi-Fi client association handshakes, rogue access point detections, port link state transitions, and gateway threat detections.
