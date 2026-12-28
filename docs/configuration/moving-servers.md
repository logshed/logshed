# Moving the configuration to another server

There are two ways to move LogShed to another server:

- **Move the configuration only**, with an export file. The new server starts without your logs and history.
- **Move everything**, including logs, alert history and AI analyses, by copying the `/data` folder.

## Moving everything

1. [Copy the whole `/data` folder](backups.md#backing-up-data) with the container stopped, including the hidden `.secret_key`. Without that key, the stored passwords and API keys cannot be read.
2. Put the copy where the new server's `/data` will be.
3. Start LogShed there with the same environment variables, on the same version or a newer one. If you set `LOGSHED_SECRET_KEY`, use the same value.

## Moving the configuration only

The file holds your settings, notification targets, Docker hosts, host aliases, alert, drop and severity rules, saved views and maintenance schedules. Settings left at their defaults are left out, so the new server uses its own defaults for them. The admin password is not in the file.

### Export from the old server

1. Go to **Settings > Advanced** and find **Configuration Export & Import**.
2. To take passwords and keys along, tick **Include secrets and API tokens**. Enter your admin password, then choose a file password of at least 8 characters.
3. Select **Export Configuration**.

The secrets are AI keys, notification URLs, Docker TLS client keys, the OIDC client secret and your API tokens. In the file they are encrypted with the file password. LogShed keeps no copy of that password, and without it the secrets in the file cannot be read. With the tokens moved, Home Assistant and other clients do not need new ones.

### Import on the new server

1. Update the new server to the same LogShed version as the old one, or a newer one. A file from a newer version is refused.
2. In the same card, select **Import from File** and choose the file.
3. If the file holds secrets, enter the file password and select **Open Secrets**, or select **Import Without Secrets**.
4. Check the preview. It shows what each section would add, replace or leave as it is. An item that has the same name as one already on the server replaces it (severity rules are compared by the lines they match, not by name). If several items share a name, see [What to check afterwards](#what-to-check-afterwards). Nothing else on the server is removed.
5. Untick what you do not want, then select the **Import** button, which shows the number of sections.

Untick **Settings** if people reach the new server in a different way, for example without the HTTPS proxy. Otherwise it takes over the old server's Public Instance URL, trusted proxies and **Force Secure Session Cookies**. With that last one on, you cannot sign in over plain HTTP.

If an item cannot be imported, the result says why, and the rest are still imported.

### What to check afterwards

- **Notification targets that share a name:** a file from LogShed 1.5 or older holds the URL of only one of them. Add the others by hand, then choose the right target in the alert rules that use them and for the daily digest.
- **Several items with the same name:** each was compared with the one most like it, and the ones left over were added.
- **Without secrets:** new notification targets are skipped, because their URL is a secret. New Docker hosts that use a TLS client key are added turned off: enter the key, then turn them on.
- **Alert rules** whose notification target is not on the new server are imported turned off. Choose a target, then turn them on.
- **AI keys** already on the new server stay, unless the file changes that provider's base URL. Then the key is cleared, and you need to enter it again. The single sign-on client secret is cleared in the same way when the file changes the issuer URL and brings no secret.
- **Host aliases** match by address or certificate name. If another host on the new server already has that address or name, it moves to the host in the file.
- **The local Docker host** keeps the new server's own address.
- **Settings that an environment variable sets on the new server** keep the variable's value. The imported value is saved, and applies once you remove the variable. The preview names each one.
