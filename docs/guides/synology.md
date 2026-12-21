# Synology DSM

Synology DiskStation Manager (DSM) provides a built-in Log Center application that forwards system events, connection audits, and file transfer logs to remote syslog collectors.

LogShed listens on port `1514` by default. To send to the standard syslog port `514`, map it first: see [Syslog over UDP or TCP](syslog.md).

## Configuration Steps

1. Open Synology DSM and open **Control Panel**.
2. Select **Log Center** (under the Applications group).
3. In the left navigation sidebar, select **Log Sending**.
4. Check the box marked **Send logs to a syslog server**.
5. Enter the following parameters:
   - **Server**: Enter the IP address of your LogShed server.
   - **Port**: Enter `514` (or `1514` depending on your port mapping).
   - **Transfer protocol**: Select **UDP**.
   - **Log format**: Select **BSD (RFC 3164)** or **IETF (RFC 5424)**. LogShed automatically parses both standards.
6. Under the **Filter** section, select which categories to forward (System, Connection, File Transfer).
7. Click **Apply**.
8. Optional: Click **Send test log** to verify that LogShed receives the test message immediately in the live stream.
