# PortWatch

PortWatch checks the services running on devices powered by UniFi switches. If a service keeps failing, PortWatch can restart the device by cycling its switch port. **Dry run** shows when PortWatch would intervene while leaving power on.

[Quick start](#start-in-dry-run-mode) · [Investigate a failure](#investigate-a-failure) · [Configure checks](#configure-checks) · [Notifications](#pushover-notifications) · [HTTPS](#caddy-and-certificates) · [Recovery](#recovery-and-restart-behavior)

![Network overview in dry run with eight healthy endpoints, one failing camera and two passing database checks](docs/screenshots/overview-v1.7.4.png)

The screenshots use sample devices. The database passes both its SSH and MySQL checks. To find the one device that needs attention, select **Failing**.

## Start in dry-run mode

Run Docker Compose on a host that will stay powered during recovery. From a terminal, clone the repository and create the local configuration once.

```sh
git clone https://github.com/StealthCat/PortWatch.git
cd PortWatch
cp -n .env.sample .env
chmod 600 .env
```

The dashboard defaults to [http://127.0.0.1:8080](http://127.0.0.1:8080) and `[::1]:8080`. For LAN access, edit `PORTWATCH_BIND_IPV4`, `PORTWATCH_BIND_IPV6` and `PORTWATCH_PORT` in `.env`. Use trusted host interfaces and omit brackets around IPv6 addresses in the file. Recreate containers after changing bindings.

On IPv4-only hosts, replace `docker compose` in each command with `docker compose -f compose.yaml -f compose.ipv4.yaml`.

Keep credentials in the shell or an ignored .env.local. With a local override, use `docker compose --env-file .env --env-file .env.local up -d --force-recreate`. The ignored .env can also hold deployment credentials. Set permissions with `chmod 600 .env`.

Build and start the stack, then create the first administrator. Replace `admin` with your preferred username.

```sh
docker compose build
docker compose run --rm portwatch validate
docker compose up -d
docker compose exec portwatch python accounts.py admin
```

Enter a password of at least 12 characters at the prompt. Sign in over HTTP during initial setup, or over HTTPS once configured. Existing installations also need this step when upgrading from management tokens. **Settings → Users & notifications** lets administrators add and remove users, change roles and reset passwords. Viewers can monitor the dashboard. Password and role changes revoke that user's sessions. Sessions expire after 12 hours. Ten failed sign-ins for a username from one client address pause further attempts from that address for up to five minutes. Other addresses are unaffected. Preserve the state volume containing your users and sessions.

New deployments start with zero endpoints. **Settings → UniFi & monitoring** configures the API URL and key. The dashboard checks authenticated site listing every minute, including in dry run. An absent URL or key shows Unconfigured. Up means the controller answered with a valid site listing. PoE action permission is tested only when an actual cycle is requested.

1. In **Settings → UniFi & monitoring**, enter the controller hostname or IP and API key. Keep **Dry run**, select **Save controller settings**, then **Test connection**. PortWatch discovers the API path.
2. In **Endpoints**, choose **Add endpoint**. Enter a name and hostname. Select the site if prompted, then the switch and physical PoE port. Verify that this port powers the intended device.
3. Configure the first check. Use **+ Add check** for additional services. Run **Test grab** to inspect each response, then **Save changes**.
4. On a test device, return an unexpected response for the full failure window. Watch `docker compose logs -f portwatch` for the simulated reset. Restore the response and confirm recovery before considering [live operation](#enable-live-operation).

## Investigate a failure

On **Network overview**, choose **Failing** and select the device. Search filters the current list by endpoint name. Clear the search and select **Endpoints** to see every status.

![Network overview filtered to the failing Front camera returning HTTP 503 instead of 200 with 112 seconds left in the failure window](docs/screenshots/failure-v1.7.4.png)

The camera on port 4 returned **503**. Its check expects **200**. The countdown shows how long remains before a failed round can trigger a reset. A passing round clears the timer. In dry run the camera stays powered.

## Manage endpoints

In **Settings → Endpoints**, search by name or host. Select a device to review its switch port, checks and timing. **Automatic icon** shows a clock for NTP checks, then a globe for DNS checks. If neither check is present, PortWatch uses the endpoint name. Choose an icon such as **NTP clock** to override the automatic choice on both pages.

![Endpoint settings showing the Database host, switch port, automatic reset control and two health checks](docs/screenshots/endpoints-v1.7.4.png)

| Goal | Action |
| --- | --- |
| Monitor without restarting | Clear **Allow automatic PoE resets** and select **Save changes**. Checks and failure notifications continue. |
| Reuse checks and timing | Choose **Duplicate endpoint**. Give the copy a distinct name, verify its host and select its port. |
| Apply one endpoint’s edits | Select **Save changes** in the unsaved changes bar. Other drafts remain until you save them or leave the page. |
| Undo edits | Choose **Discard** for a saved endpoint or **Discard draft** for a new one. |

In TOML, `enabled = false` under `[[device]]` selects monitor-only behavior. Previously disabled endpoints adopt this behavior on upgrade. Re-enabling resets starts a new failure window. Existing reservations still require healthy recovery before another reset.

## Pushover notifications

Under **Settings → Users & notifications**, **Send test notification** sends a single real Pushover message, even if automatic notifications are off. Enter draft credentials or leave either field blank to reuse its saved value. Testing does not save edits or retry failed tests. Acceptance by Pushover does not confirm receipt on a device.

**Pushover** accepts an application token and user/group key. Enable notifications and choose a post-restart recovery deadline. PortWatch queues one failure alert per outage, naming each failing check and its result, one restart alert when UniFi accepts a live cycle, one overdue alert on the first failing round after that deadline, and one restored alert on the first passing round that ends the outage, which names the checks that failed during the outage and says when it included a PoE restart. A passing round clears the deadline. Dry-run simulations do not generate restart alerts. Pending messages survive restarts and retry with backoff for about a day. An alert Pushover refuses, for example because of an invalid token or user key, is dropped and reported on the notifications page. While delivery is failing the queue keeps the newest 200 alerts.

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

After verifying each mapping in dry run, open **Settings → UniFi & monitoring**, choose **Live PoE cycling**, select **Save controller settings** and confirm. Review which endpoints allow automatic resets before switching modes. Run one instance and preserve its state volume.

For TOML deployments without saved web preferences, supply `UNIFI_API_KEY` through the environment and recreate the container after changing the operating mode. TLS verification is enabled. For a private CA, use the controller trust settings below or mount a read-only PEM bundle and set `SSL_CERT_FILE` to its container path. The latter applies to all HTTPS calls.

The controller must support the Network Integration API's Execute Port Action operation. PortWatch sends POST /sites/{siteId}/devices/{deviceId}/interfaces/ports/{portIdx}/actions with {"action":"POWER_CYCLE"}. An accepted response means the controller accepted the command. Endpoint recovery is determined independently by the probes.

## Web settings

Administrators can edit checks under **Settings → Endpoints**. Expand a check to edit its protocol, timeout and expected response.

Use **Test grab** before saving to see the actual status and response. Select response text to build the rule or enter it directly, then grab again to check the result. The test uses the draft check, including its optional TCP request, and never submits a PoE action. HTTP status is checked alongside the response rule.

| Mode | Success condition |
| --- | --- |
| None | Base check alone (HTTP status, TCP connection or preset handshake, DNS answer or NTP time) |
| Some | Any listed literal occurs |
| All | Every listed literal occurs, in any order |
| Regex | One Python regular expression matches anywhere in the UTF-8 response |

Literal matching is case-sensitive. Enter one pattern per line. Regex supports inline flags such as `(?i)`. Checks evaluate up to one MiB. The preview displays the first 16,384 characters. While monitoring, a pattern rule passes as soon as the response received so far satisfies it, so endless or streaming responses are supported. A regex is therefore evaluated against the text received up to that point. Otherwise a TCP response ends at EOF, the size cap or a 250 ms idle gap after the first bytes. Test grab always reads the full preview. The probe runs in a deadline-limited worker.

**Remove endpoint** deletes a saved endpoint after confirmation.

### Saving and reloading settings

**Save controller settings** applies only the controller form. Save confirmations and errors appear at the top of Settings. In **UniFi & monitoring**, **Test connection** checks the saved host and key and refreshes inventory on success. The panel shows the last check time and any connection error.

Existing TOML configuration seeds the editor until the first save. Subsequent starts load the saved configuration from preferences.json in the state volume. Incident reservations survive reloads. A reload continues the failure and recovery countdowns, check results and recent activity of every endpoint whose own settings did not change, including when only the controller settings change. An endpoint you edit, add or rename starts from zero. Countdowns still restart when the container itself restarts. An empty endpoint list pauses all monitoring.

Back up the state volume as sensitive data. To revert to TOML and environment credentials, stop PortWatch, move preferences.json out of the state volume, and start PortWatch.

**Network** configures Docker's published IPv4/IPv6 addresses and HTTP/HTTPS ports. Download the generated compose.override.yaml into the deployment directory and run `docker compose up -d` on the host. Docker applies published-port changes when it recreates containers. Back up an existing custom override before combining settings. The generated override contains only networking values.

## Inventory and request presets

The MySQL preset fills in port 3306 and reads the server greeting. For a nonstandard instance, edit **Service port**. Use **Test grab** to inspect the reply before choosing a response pattern.

![Database endpoint settings with the expanded MySQL port check editor with a five-second timeout, a response pattern, and the Test grab button](docs/screenshots/mysql-v1.7.4.png)

Save the controller address and key first. Under **UniFi & monitoring → Controller certificate trust**, choose **Use saved ACME root CA** when both services use the same issuer. This follows CA replacements under **Certificates**. For a separate issuer, select **Upload a CA certificate**, choose its PEM certificate or CA bundle, then save. Choose **System trust store** to remove custom trust. The controller address must match a DNS name or IP address on its certificate. For discovery diagnostics, run `docker compose logs --since=10m -f portwatch` and click **Test connection**. Each failed discovery lists the attempted routes and their DNS, TCP, TLS, HTTP, or response-format errors. Inventory errors are logged separately when discovery succeeds. PortWatch polls UniFi inventory at startup and every minute after a poll completes. In Settings → Endpoints select a site, switch and physical PoE port by name. The port menu includes link state and any wired clients reported by the controller. Non-PoE ports are visible but disabled. Missing client information is marked unreported. Client mapping uses the site statistics API where the controller and key permit it.

For an HTTPS endpoint, select **HTTPS GET** or **HTTPS HEAD** from **Send preset**, or choose **https** under **Protocol**. Both presets use TLS on port 443 by default. GET can match the body alone or headers and body. HEAD matches the status line and headers. Set the expected HTTP status to the response the service actually returns, including a redirect when appropriate.

Under **Certificate verification**, private HTTPS services can use the saved ACME root or UniFi controller CA. Use a hostname or IP covered by the certificate. **Skip certificate verification** accepts any certificate for this check, including a mismatched hostname. Existing checks default to system trust. **Test grab** and scheduled checks use the same settings.

TCP checks offer HTTP GET, HTTP HEAD, SSH identification, RDP negotiation, SMTP EHLO, Redis PING, FTP banner and IMAP capability presets. Selecting a preset sets the default service port. Adjust it for nonstandard deployments. Test grab previews the response.

For database listeners, choose **Settings → Endpoints → + Add check → Send preset**. Select **Microsoft SQL Server** (1433) for TDS 7.x PRELOGIN, **MySQL** (3306) for its classic protocol greeting, or **PostgreSQL** (5432) for SSL negotiation. Adjust the port for your instance. These checks run without credentials or SQL queries. **Test grab** shows the database version for SQL Server and MySQL, or TLS availability for PostgreSQL. The same response text is available to some, all, and regex matching. SQL Server listeners that require TLS-first TDS 8.0 need a different probe.

## Configure checks

Enter the **Hostname** once for the endpoint. Each check uses that address unless it has its own override.

| Check | Enter | Typical pass condition |
| --- | --- | --- |
| HTTP or HTTPS | Protocol, path, optional port and expected status | The status matches and any response rule passes. |
| TCP | Service port and optional request or preset | The service accepts the connection and satisfies any handshake and response rules. |
| DNS | Query name and record type | The monitored DNS server returns an answer without an error. |
| NTP | Optional port and maximum clock offset | The monitored time server answers and reports that it is synchronised. |

In TOML, set `host` on `[[device]]`. Add a nested `[[device.check]]` for each service on that device. A check can supply its own `host` or `url`. The editor preserves overrides that differ from the endpoint address.

By default, each HTTP check issues a GET and expects an exact status, plus an optional case-sensitive UTF-8 substring in the first MiB of the body. Redirects are evaluated as returned.

Each TCP check opens a connection, optionally sends a UTF-8 string (for example send = "PING\u005cr\u005cn" in TOML), and optionally waits for literal text in the first MiB of the response.

Each DNS check (type = "dns") sends one query for `name` to the endpoint host, which must be the DNS server, on `port` (default 53) for `record` (A by default, also AAAA, CNAME, MX, NS, PTR, SOA, SRV or TXT). It passes when the server replies without an error code and with at least one answer record, so choose a name that server can resolve. The query goes over UDP, is resent each second until the timeout, and switches to TCP if the reply is truncated. A response rule matches against the answers written one per line, for example `example.com A 192.0.2.7`. Omit contains for status-only, connect-only or any-answer monitoring. Each probe has its own timeout_seconds, measured from the moment the probe starts work. A probe that cannot run, for example because of a malformed hostname, counts as a failed check. No proxy is used.

Each NTP check (type = "ntp") sends one SNTP client request over UDP to the endpoint host, which must be the time server, on `port` (default 123), and resends it each second until the timeout. It passes when the server answers with stratum 1 to 15 and a set clock. A kiss-of-death reply, an unsynchronised leap indicator or stratum 16 fails. Set `max_offset_seconds` to also fail when the served time differs from the PortWatch host's clock by more than that many seconds; leave it unset if that clock is not itself kept in sync. A response rule matches against the reported `stratum`, `reference`, `time`, `offset_seconds`, `leap` and `version` lines. In the editor, choose protocol **ntp** or the **NTP time (UDP)** send preset.

### Failure timing

Checks run in configuration order. Each device sleeps interval_seconds after completing a round. A round fails if any required check fails. The first failed round starts failure_seconds. A passing round clears that timer. A cycle is eligible on the first subsequent failed round at or beyond the threshold. Checks are sampled, so timing depends on poll interval and probe duration. A different check can fail on each round and still keep the device unhealthy.

## Recovery and restart behavior

PortWatch reserves one attempt per outage in SQLite before contacting UniFi. Continuous failures, a controller timeout, or a restart after an uncertain command cannot issue another attempt for that incident. A controller refusal (HTTP 4xx, for example an invalid API key or port mapping) sent no command, so PortWatch releases the reservation, logs the status and tries again after another full failure_seconds. The service rearms after all checks pass for recovery_seconds across observed rounds. Pending failure and recovery timers restart from zero when monitoring restarts. Dry-run and live reservations are separate. Inspect the controller and logs if a live attempt fails. Restore the device manually if necessary. Preserve the state volume. Deleting it discards incident history and reset suppression.

## Development

Python 3.11+ with the standard library. Run `python -m unittest -v` from the repository root. The tests exercise local HTTP and TCP fixtures, the controller request, controller failures, configuration validation and incident behavior without touching hardware.

The repository is laid out so the image build copies one directory:

- `app/` holds the service modules and, under `app/static/`, the console pages and stylesheet. The Dockerfile copies it with `VERSION` to `/app`. Nothing else enters the image.
- `tests/` holds the unit tests and their fixtures. `tools/` holds the version check and the CI scripts that drive a running Compose stack.
- `Dockerfile`, `compose.yaml`, `compose.ipv4.yaml`, `.env.sample` and `watch.toml` stay at the root, where `docker compose` expects them.

The image reports its own health by requesting the sign-in page. `docker compose ps` shows the result.

[UniFi Network API reference](https://developer.ui.com/network/v10.0.162)
