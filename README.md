# PortWatch

PortWatch requires a login. After starting the stack, create the first administrator once on the Docker host:

```sh
docker compose exec portwatch python accounts.py bob
```

Enter a password of at least 12 characters at the prompt. Sign in over HTTP during initial setup, or over HTTPS once configured. Existing installations also need this step when upgrading from management tokens. **Settings → Users & notifications** lets administrators add and remove users, change roles and reset passwords. Viewers can monitor the dashboard. Password and role changes revoke that user's sessions. Sessions expire after 12 hours. Ten failed sign-ins for a username from one client address pause further attempts from that address for up to five minutes; other addresses are unaffected. Preserve the state volume containing your users and sessions.

The dashboard menu shows one overall Pass, Fail, or Pending pill per endpoint. Select an endpoint to see one pill per check in configuration order below its name in the summary card. A green check mark means passed, a red cross means failed, and a gray ellipsis means pending. Select an endpoint to see its expected responses and any failure reason.

To monitor an endpoint without automatically rebooting it, select it in **Settings → Endpoints**, clear **Allow automatic PoE resets**, and click **Save endpoints**. Checks, dashboard results, and configured failure notifications continue. The endpoint summary shows **Automatic PoE resets off**. Re-enabling resets starts a fresh failure window. Existing PoE incident reservations still require healthy recovery before another reset. In TOML, `enabled = false` under `[[device]]` selects monitor-only behavior. Previously disabled endpoints adopt this behavior on upgrade.

New deployments start with zero endpoints. **Settings → UniFi & monitoring** configures the API URL and key. The dashboard checks authenticated site listing every minute, including in dry run. An absent URL or key shows Unconfigured. Up means the controller answered with a valid site listing; PoE action permission is tested only when an actual cycle is requested.

**Pushover** accepts an application token and user/group key. Enable notifications and choose a post-restart recovery deadline. PortWatch queues one failure alert per outage, one restart alert when UniFi accepts a live cycle, and one overdue alert on the first failing round after that deadline. A passing round clears the deadline. Dry-run simulations do not generate restart alerts. Pending messages survive restarts and retry with backoff for about a day. An alert Pushover refuses, for example because of an invalid token or user key, is dropped and reported on the notifications page. While delivery is failing the queue keeps the newest 200 alerts.

Run a Docker Compose watchdog on a host that stays powered when a monitored device's PoE port cycles. Configure one or more devices, each mapped to one physical UniFi switch port. Each device has an independent monitoring loop.

## Start in dry-run mode

On a fresh clone, copy the template once with `cp -n .env.sample .env`. Git ignores your .env. Set PORTWATCH_BIND_IPV4, PORTWATCH_BIND_IPV6 and PORTWATCH_PORT in your local .env. Defaults publish the dashboard on 127.0.0.1 and ::1, port 8080. Use addresses assigned to the Docker host for LAN access. Enter IPv6 without brackets in .env and use brackets in the browser URL, for example http://[::1]:8080. All dashboard access requires login. Publish to trusted interfaces only. Recreate the container after changing a binding. On a Docker host without IPv6, add the IPv4-only override to every Compose command: `docker compose -f compose.yaml -f compose.ipv4.yaml up -d`.

Keep credentials in the shell or an ignored .env.local. With a local override, use `docker compose --env-file .env --env-file .env.local up -d --force-recreate`. The ignored .env can also hold deployment credentials. Set permissions with `chmod 600 .env`.

1. Start with the empty watch.toml or keep an existing deployment configuration. Add endpoints from Settings after signing in.
2. Enter the controller hostname or IP in **Settings → UniFi & monitoring**. PortWatch uses HTTPS and checks the UniFi OS and standalone Network integration paths. Without an explicit port it also checks the standalone service on port 8443. Existing full API URLs remain valid. The controller certificate must be trusted and match the address you enter.
3. In Settings, save the controller URL and key, then select the discovered site, switch and PoE port for each endpoint.
4. Run the commands below. Validation checks file syntax and settings and names the device and setting to correct. Dry run probes the endpoints and logs the exact port action URL upon sustained failure. It requires no controller credential and sends no controller requests.

```sh
docker compose build
docker compose run --rm portwatch validate
docker compose up -d
docker compose logs -f portwatch
```

For commissioning, point a check at a test endpoint and deliberately return an unexpected response long enough to see the dry-run decision. Restore the expected response and confirm recovery in the logs.

## Upgrading from the tracked .env in 1.0.0

Before the first pull of this release, run the following commands from the deployment checkout. The temporary copy preserves even an unchanged original, which Git removes during this migration. If the pull fails, the saved copy remains in the printed path.

```sh
(
  set -eu
  backup=$(mktemp)
  echo "Saved deployment settings at $backup"
  cp .env "$backup"
  git restore --source=HEAD --staged --worktree -- .env
  git pull --ff-only
  install -m 600 "$backup" .env
  rm "$backup"
)
```

Subsequent pulls leave .env alone. Compare .env.sample when adopting new settings.

## Caddy and certificates

HTTP works on the LAN bind address and published HTTP port during setup, including login and settings. HTTP sends credentials and uploaded key material without transport encryption. Use a trusted network or an SSH tunnel for initial setup.

In **Settings → Certificates**, choose **HTTP only**, **Automatic · ACME**, or **Upload certificate**. For uploads select a PEM chain (leaf first) and matching unencrypted PEM private key. The server checks the key pair, validity dates and hostname before applying the update. Replace both files to rotate a certificate. Private keys are stored in the managed volume with mode 0600 and never returned to the browser. Protect backups of that volume.

PortWatch checks Caddy's local TLS listener roughly every five seconds. HTTP remains available during issuance or failed setup. Once the configured hostname serves a valid certificate, Caddy redirects HTTP to the configured HTTPS port. Localhost remains available for recovery. Clients must trust the certificate's issuer.

### Automatic ACME issuance

Compose publishes Caddy on the configured IPv4 and IPv6 addresses. PortWatch listens inside the Compose network. PORTWATCH_PORT controls HTTP (default 8080) and PORTWATCH_HTTPS_PORT controls HTTPS (default 443). Clean installations start in HTTP mode.

1. Start the stack and sign in as an administrator.
2. Open **Settings → Certificates** in PortWatch.
3. Enter the DNS hostname, the full HTTPS ACME directory URL, and optionally paste the PEM root certificate for a private ACME server. Enable HTTPS and save. The default directory is Let's Encrypt production. A private issuer can use its own directory, for example `https://ca.example.net/acme/acme/directory`.
4. Point the hostname at Caddy. The CA must reach the requested hostname on TCP 80 for HTTP-01 or TCP 443 for TLS-ALPN-01. Set PORTWATCH_PORT=80 or forward 80 to the published HTTP port to use HTTP-01. With loopback-only binds, provide forwarding or change the bindings for CA reachability.
5. Follow `docker compose logs -f caddy` for issuance and open the configured HTTPS hostname. Saving settings requests a reload. Issuance and client trust are separate: devices browsing a private-CA site must trust its issuing chain.

PortWatch writes the managed Caddyfile atomically. Caddy watches it and retains certificates and ACME accounts in its data volume. Keep the named volumes across upgrades. To recover from an unusable TLS configuration, access the original HTTP endpoint using localhost (or an SSH tunnel to it), open TLS settings and correct or disable HTTPS. Caddy's administration endpoint stays inside its container.

## Enable live operation

Set UNIFI_API_KEY in your shell or use the local override described above. Set dry_run = false and recreate the container. Keep the named state volume across upgrades and run a single service instance. Recreate after editing configuration. TLS verification is enabled. For a private CA, mount your PEM trust bundle read-only and set SSL_CERT_FILE to its in-container path. The bundle applies to all HTTPS calls.

The controller must support the Network Integration API's Execute Port Action operation. PortWatch sends POST /sites/{siteId}/devices/{deviceId}/interfaces/ports/{portIdx}/actions with {"action":"POWER_CYCLE"}. An accepted response means the controller accepted the command. Endpoint recovery is determined independently by the probes.

## Web settings

Open **Settings** and sign in as an administrator. **Endpoints** lists your devices in a menu and edits one at a time; port checks collapse to a one-line summary, timing sits in its own collapsed section, and **Duplicate endpoint** copies a device's checks and timing for a new port. It adds or removes monitored devices, sets the UniFi site/switch/physical PoE port and timers, and adds multiple HTTP, TCP or DNS checks to the same device. **UniFi & monitoring** manages the controller address, write-only API key and dry-run/live mode. **TLS & ACME** opens certificate settings.

For a port check, enter an HTTP URL (including its port), a TCP host and port, or a DNS name to look up. Use **Test grab** before saving to see the actual status and response. Select response text to build the rule or enter it directly, then grab again to check the result. The test uses the draft check, including its optional TCP request, and never submits a PoE action. HTTP status is checked alongside the response rule.

| Mode | Success condition |
| --- | --- |
| None | Expected HTTP status or successful TCP connection |
| Some | Any listed literal occurs |
| All | Every listed literal occurs, in any order |
| Regex | One Python regular expression matches anywhere in the UTF-8 response |

Literal matching is case-sensitive. Enter one pattern per line. Regex supports inline flags such as `(?i)`. Checks evaluate up to one MiB; the preview displays the first 16,384 characters. While monitoring, a pattern rule passes as soon as the response received so far satisfies it, so endless or streaming responses are supported; a regex is therefore evaluated against the text received up to that point. Otherwise a TCP response ends at EOF, the size cap or a 250 ms idle gap after the first bytes. Test grab always reads the full preview. The probe runs in a deadline-limited worker.

**Save endpoints** and **Save controller settings** apply their respective sections and reload monitoring. Unsaved edits on the other tab stay in the browser until you leave the page. In **UniFi & monitoring**, **Test connection** checks the saved host and key and refreshes inventory on success. The panel shows the last check time and any connection error. Existing TOML configuration seeds the editor until the first save. Subsequent starts load the saved configuration from preferences.json in the state volume. Incident reservations survive reloads. A reload continues the failure and recovery countdowns, check results and recent activity of every endpoint whose own settings did not change, including when only the controller settings change. An endpoint you edit, add or rename starts from zero. Countdowns still restart when the container itself restarts. An empty endpoint list pauses all monitoring. Back up the state volume as sensitive data. To revert to TOML and environment credentials, stop PortWatch, move preferences.json out of the state volume, and start PortWatch.

**Network** configures Docker's published IPv4/IPv6 addresses and HTTP/HTTPS ports. Download the generated compose.override.yaml into the deployment directory and run `docker compose up -d` on the host. Docker applies published-port changes when it recreates containers. Back up an existing custom override before combining settings. The generated override contains only networking values.

## Inventory and request presets

Save the controller address and key first. Under **UniFi & monitoring → Controller certificate trust**, choose **Use saved ACME root CA** when both services use the same issuer. This follows CA replacements under **Certificates**. For a separate issuer, select **Upload a CA certificate**, choose its PEM certificate or CA bundle, then save. Choose **System trust store** to remove custom trust. The controller address must match a DNS name or IP address on its certificate. For discovery diagnostics, run `docker compose logs --since=10m -f portwatch` and click **Test connection**. Each failed discovery lists the attempted routes and their DNS, TCP, TLS, HTTP, or response-format errors. Inventory errors are logged separately when discovery succeeds. PortWatch polls UniFi inventory at startup and every minute after a poll completes. In Settings → Endpoints select a site, switch and physical PoE port by name. The port menu includes link state and any wired clients reported by the controller. Non-PoE ports are visible but disabled. Missing client information is marked unreported. Client mapping uses the site statistics API where the controller and key permit it.

For an HTTPS endpoint, select **HTTPS GET** or **HTTPS HEAD** from **Send preset**, or choose **https** under **Protocol**. Both presets use TLS on port 443 by default. GET can match the body alone or headers and body. HEAD matches the status line and headers. Set the expected HTTP status to the response the service actually returns, including a redirect when appropriate.

Under **Certificate verification**, private HTTPS services can use the saved ACME root or UniFi controller CA. Use a hostname or IP covered by the certificate. **Skip certificate verification** accepts any certificate for this check, including a mismatched hostname. Existing checks default to system trust. **Test grab** and scheduled checks use the same settings.

TCP checks offer HTTP GET, HTTP HEAD, SSH identification, RDP negotiation, SMTP EHLO, Redis PING, FTP banner and IMAP capability presets. Selecting a preset sets the default service port; adjust it for nonstandard deployments. Test grab previews the response. Under Certificates → Automatic · ACME, select a PEM file to populate the root CA field and save to apply.

For database listeners, choose **Settings → Endpoints → Add port check → Send preset**. Select **Microsoft SQL Server** (1433) for TDS 7.x PRELOGIN, **MySQL** (3306) for its classic protocol greeting, or **PostgreSQL** (5432) for SSL negotiation. Adjust the port for your instance. These checks run without credentials or SQL queries. **Test grab** shows the database version for SQL Server and MySQL, or TLS availability for PostgreSQL. The same response text is available to some, all, and regex matching. SQL Server listeners that require TLS-first TDS 8.0 need a different probe.

## Configure checks

Each endpoint has one **Host**, entered once and shared by all of its port checks. A TCP check then needs only its port; an HTTP or HTTPS check needs its protocol, an optional port and a path; a DNS check needs the name to look up. Settings moves checks saved with their own address onto the endpoint host when they agree; a check that names a different address keeps it as a host override. In TOML, set `host` on the [[device]] and give checks `port`, or `scheme`, `port` and `path`; a check may still carry its own `host` or `url`. Copy a [[device]] section with its nested [[device.check]] entries for each additional port. Each HTTP check issues a GET and expects an exact status, plus an optional case-sensitive UTF-8 substring in the first MiB of the body. Redirects are evaluated as returned. Each TCP check opens a connection, optionally sends a UTF-8 string (for example send = "PING\u005cr\u005cn" in TOML), and optionally waits for literal text in the first MiB of the response. Each DNS check (type = "dns") sends one query for `name` to the endpoint host, which must be the DNS server, on `port` (default 53) for `record` (A by default; also AAAA, CNAME, MX, NS, PTR, SOA, SRV or TXT). It passes when the server replies without an error code and with at least one answer record, so choose a name that server can resolve. The query goes over UDP, is resent each second until the timeout, and switches to TCP if the reply is truncated. A response rule matches against the answers written one per line, for example `example.com A 192.0.2.7`. Omit contains for status-only, connect-only or any-answer monitoring. Each probe has its own timeout_seconds, measured from the moment the probe starts work. A probe that cannot run, for example because of a malformed hostname, counts as a failed check. No proxy is used.

Checks run in configuration order. Each device sleeps interval_seconds after completing a round. A round fails if any required check fails. The first failed round starts failure_seconds. A passing round clears that timer. A cycle is eligible on the first subsequent failed round at or beyond the threshold. Checks are sampled, so timing depends on poll interval and probe duration. A different check can fail on each round and still keep the device unhealthy.

## Recovery and restart behavior

PortWatch reserves one attempt per outage in SQLite before contacting UniFi. Continuous failures, a controller timeout, or a restart after an uncertain command cannot issue another attempt for that incident. A controller refusal (HTTP 4xx, for example an invalid API key or port mapping) sent no command, so PortWatch releases the reservation, logs the status and tries again after another full failure_seconds. The service rearms after all checks pass for recovery_seconds across observed rounds. Pending failure and recovery timers restart from zero when monitoring restarts. Dry-run and live reservations are separate. Inspect the controller and logs if a live attempt fails. Restore the device manually if necessary. Preserve the state volume; deleting it discards incident history and reset suppression.

## Development

Python 3.11+ with the standard library. Run `python -m unittest -v` from this directory. The tests exercise local HTTP and TCP fixtures, the controller request, controller failures, configuration validation and incident behavior without touching hardware.

[UniFi Network API reference](https://developer.ui.com/network/v10.0.162)
