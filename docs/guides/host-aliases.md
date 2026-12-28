# Name your devices (host aliases)

A host alias is the name you choose for a device, such as `opnsense` for `192.168.1.1`. The Console and new alerts then show that name instead of an address, and you can use it in rules and saved views.

You do not need one for every device. Without an alias, LogShed shows the name the device reports for itself, or its IP address if it reports none. Give a device an alias when:

- it shows up as an IP address, or under a name that does not tell you which device it is
- it sends logs from more than one address, such as an IPv4 and an IPv6 address
- you want a rule to watch that device and no other
- you want an alert when it [stops sending logs](../rules/quiet-and-rate-rules.md#quiet-sources)

## Add an alias

1. Open **Settings > Sources** and select **Add Host Alias**.
2. Enter the name in **Friendly Host Alias**.
3. Enter the device's address in **Source IP Addresses**. Select **Add Address** for each other address it sends from.
4. Select **Add Mapping**.

New logs get the name at once. Logs LogShed already has from those addresses get it too, which can take a while if there are many.

A device that sends [syslog over TLS](syslog-tls.md) with its own certificate can be named by that certificate instead, whatever its address. Select **Add Certificate Name** and enter the certificate's name. This names new logs only.

## Names marked "self-reported"

A name with a small `?` badge in the Console is one the device sent itself. The alert rule dialog marks it "self-reported"; the dialogs for drop and severity rules do not. Another device could send the same name, so do not rely on it to tell devices apart.

To keep the name and tie it to the device's address, select **Make it the alias**. The button is in **Settings > Sources**, beside the device, and in the details of each of its logs in the Console.

If a device reports a name that another host in **Settings > Sources** already has, LogShed shows the device under its IP address. The logs of the two then do not mix.

## Docker hosts

Container logs are listed under their Docker host's alias. To change it, edit the Docker host in **Settings > Sources** and fill in **Host Alias**. The local Docker host starts as `docker`.

A device and a Docker host cannot have the same alias. A name that a Docker host had before you renamed or deleted it can be refused too, while LogShed still has old logs under it. If one machine sends both syslog and container logs, use two names, such as `nas` and `nas-docker`.

## Renaming a host

When you rename a syslog host alias or a Docker host alias under **Settings > Sources**, LogShed updates everything that names the host by its old alias:

- drop rules, severity rules and alert rules
- running maintenance windows and maintenance schedules
- saved views

If you delete a syslog host alias, the same places are changed to the host's IP address. If it had several, they get only the first one you added, so add the others yourself. If it had only a certificate name, nothing is changed.

LogShed does not change these, so check them yourself:

- **Patterns** such as `nas*`: make sure they still fit the new name.
- **A name that another host still uses:** rules and views keep it, because it still matches that host.
- **The first alias you give a host:** before that, its logs carry the name it sends, or its IP address. A rule written for the name it sends stops matching once the host has an alias with another name. Use the IP address in the rule, which keeps matching, or edit the rule after you add the alias.
- **Saved views with the name in the search text,** such as `host:nas`.
- **Links and bookmarks** that contain the old name.
