# Changelog

## 1.8.3

1. Prevent slow validation of malformed CA and certificate uploads and require TLS 1.2 or newer for the dashboard HTTPS readiness check. [PR #42](https://github.com/StealthCat/PortWatch/pull/42)

## 1.8.2

1. Add a DNS globe to the endpoint icon picker and select it automatically for DNS checks unless an NTP check takes priority. [PR #41](https://github.com/StealthCat/PortWatch/pull/41)

## 1.8.1

1. Show a clock automatically for endpoints with NTP checks and add NTP clock to the endpoint icon picker. [PR #40](https://github.com/StealthCat/PortWatch/pull/40)

## 1.8.0

1. Add NTP time checks with an optional maximum clock offset, available as protocol ntp or the NTP time (UDP) send preset. [PR #39](https://github.com/StealthCat/PortWatch/pull/39)

## 1.7.6

1. Polish health check status badges and make long errors easier to read. [PR #38](https://github.com/StealthCat/PortWatch/pull/38)

## 1.7.5

1. Name the failing checks and their results in Pushover failure alerts, and the checks that failed in restored alerts. [PR #37](https://github.com/StealthCat/PortWatch/pull/37)

## 1.7.4

1. Show the full console in all four README screenshots, including the failing camera filter and expanded MySQL check editor. [PR #36](https://github.com/StealthCat/PortWatch/pull/36)

## 1.7.3

1. Refresh the README and console screenshots with a dry-run walkthrough, failure diagnosis and endpoint settings. [PR #35](https://github.com/StealthCat/PortWatch/pull/35)

## 1.7.2

1. Update the Alpine container to Python 3.15 and refresh the pinned checkout, Python setup, artifact upload and zizmor tooling. [PR #34](https://github.com/StealthCat/PortWatch/pull/34)

## 1.7.1

1. Send a Pushover alert when an endpoint is restored, noting when the outage included a PoE restart. [PR #33](https://github.com/StealthCat/PortWatch/pull/33)

## 1.7.0

1. Refresh Network overview with interactive health filters, endpoint search and shared automatic or selectable icons. Test Pushover credentials without saving them or changing scheduled delivery. [PR #32](https://github.com/StealthCat/PortWatch/pull/32)

## 1.6.14

1. Show live settings summaries and certificate expiry, search endpoints by name or host, and review or discard changes per endpoint. [PR #31](https://github.com/StealthCat/PortWatch/pull/31)

## 1.6.13

1. Show the port name configured in UniFi in the switch port picker, and on the dashboard when nothing is attached to the port. [PR #30](https://github.com/StealthCat/PortWatch/pull/30)

## 1.6.12

1. Run code, workflow and secret scans in GitHub Actions and enable weekly dependency update checks. [PR #24](https://github.com/StealthCat/PortWatch/pull/24)

## 1.6.11

1. Move the service to app/ and the tests to tests/, copy one directory into the image, and add an image health check. [PR #23](https://github.com/StealthCat/PortWatch/pull/23)

## 1.6.10

1. Save endpoints individually, keep other edits in place, and show save confirmations and errors at the top across Settings. [PR #22](https://github.com/StealthCat/PortWatch/pull/22)

## 1.6.9

1. Add a screenshot walkthrough of endpoint monitoring and database checks and put the Docker setup instructions in first-run order. [PR #21](https://github.com/StealthCat/PortWatch/pull/21)

## 1.6.8

1. Add Microsoft SQL Server, MySQL, and PostgreSQL listener checks with protocol-aware results in Test grab and scheduled monitoring. [PR #20](https://github.com/StealthCat/PortWatch/pull/20)

## 1.6.7

1. Sort dashboard endpoints, the Settings endpoint list, and the PoE switch dropdown alphabetically, including natural ordering for numbered devices. [PR #19](https://github.com/StealthCat/PortWatch/pull/19)

## 1.6.6

1. Keep endpoint probes, live results, and failure notifications running when automatic PoE resets are disabled. [PR #18](https://github.com/StealthCat/PortWatch/pull/18)

## 1.6.5

1. Enable or disable monitoring for individual endpoints in Settings and see their disabled state on the dashboard. [PR #17](https://github.com/StealthCat/PortWatch/pull/17)

## 1.6.4

1. Show the resolved HTTP or HTTPS scheme in dashboard health check names and new activity entries. [PR #16](https://github.com/StealthCat/PortWatch/pull/16)

## 1.6.3

1. Move individual check pills to the selected endpoint’s summary card and show one overall status pill per endpoint in the dashboard menu. [PR #15](https://github.com/StealthCat/PortWatch/pull/15)

## 1.6.2

1. Add HTTPS GET and HEAD presets, header matching, and per-check certificate verification using system trust, a saved private CA, or an explicit override. Show TLS errors in scheduled results and Test grab. [PR #14](https://github.com/StealthCat/PortWatch/pull/14)

## 1.6.1

1. Show individual check results on dashboard endpoint buttons, make the detailed results readable on phones, and date older activity entries. [PR #13](https://github.com/StealthCat/PortWatch/pull/13)

## 1.6.0

1. Give each endpoint one host shared by its port checks, and keep countdowns and history for unchanged endpoints when settings are saved. [PR #12](https://github.com/StealthCat/PortWatch/pull/12)
2. List endpoints in a menu with a single editor, collapsed port checks and Duplicate endpoint.
3. Report a live cycle waiting for controller discovery, remove superseded certificate keys, and preserve request line endings.
4. Add a DNS query as an endpoint check, with a name, record type and optional response rule.

## 1.5.3

1. Trust a private UniFi controller CA by uploading a PEM or linking the saved ACME root CA. Apply the selection to discovery, inventory and PoE requests. [PR #11](https://github.com/StealthCat/PortWatch/pull/11)

## 1.5.2

1. Save controller credentials independently of unfinished endpoint drafts. Surface controller diagnostics, allow an immediate connection check, and show probe failures beside their check. [PR #10](https://github.com/StealthCat/PortWatch/pull/10)
2. Restore navigation contrast and alignment, streamline first-endpoint setup, and distinguish active certificate settings from unsaved edits.
3. Log failed UniFi discovery routes and inventory errors, and show the failure reason on the Endpoints tab.

## 1.5.1

1. Discover UniFi integration routes from a hostname or IP and refine the console with graphite surfaces and neutral controls. [PR #9](https://github.com/StealthCat/PortWatch/pull/9)

## 1.5.0

1. Discover UniFi sites, PoE switches, ports and reported wired attachments for endpoint setup. [PR #8](https://github.com/StealthCat/PortWatch/pull/8)
2. Load an ACME server root from a PEM file and select common protocol requests for TCP checks.

## 1.4.1

1. Honor **Keep existing** when changing the UniFi controller URL with a saved or environment-provided API key. [PR #7](https://github.com/StealthCat/PortWatch/pull/7)

## 1.4.0

1. Allow HTTP login and setup on LAN addresses while Caddy waits for a usable certificate. [PR #6](https://github.com/StealthCat/PortWatch/pull/6)
2. Upload and replace a PEM certificate chain and private key in Settings, or select ACME issuance.
3. Redesign the console, login and settings pages with a shared black-and-cyan theme, responsive layouts, switch graphics and live endpoint counts.

## 1.3.1

1. Show validation messages reliably, limit failed sign-ins per client address without locking accounts, and keep monitoring when alert bookkeeping fails. [PR #5](https://github.com/StealthCat/PortWatch/pull/5)
2. Pass pattern rules on streaming responses, drop alerts Pushover refuses, and validate addresses in the Compose override.

## 1.3.0

1. Require user login, manage administrator and viewer accounts in Settings, and start with an empty monitor list. [PR #4](https://github.com/StealthCat/PortWatch/pull/4)
2. Check UniFi connectivity periodically and deliver endpoint failure, accepted PoE restart and missed recovery alerts through Pushover.

## 1.2.0

1. Manage endpoints, HTTP and TCP port checks, UniFi credentials, timing, operating mode and management credentials from Settings. [PR #3](https://github.com/StealthCat/PortWatch/pull/3)
2. Preview real responses with Test grab and configure some, all or regular-expression matches. Configure Docker bindings as a Compose override, and reach the existing TLS and ACME settings from the same menu.

## 1.1.1

1. Keep monitoring when a probe cannot run, measure probe timeouts from probe start, and retry a PoE cycle the controller refused. [PR #2](https://github.com/StealthCat/PortWatch/pull/2)
2. Report configuration mistakes by device and setting, and add an IPv4-only Compose override.

## 1.1.0

1. Ship `.env.sample` and ignore deployment-specific `.env` files. [PR #1](https://github.com/StealthCat/PortWatch/pull/1)
2. Serve PortWatch through Caddy and manage the dashboard hostname, ACME directory and private CA trust in PortWatch.

## 1.0.0

1. Monitor HTTP and TCP responses and cycle a configured UniFi PoE port after sustained failure. Dry-run mode previews actions and persistent incident reservations suppress repeated resets.
2. View check results, the failure window, switch port and recent events in the read-only dashboard.
3. Add Docker Compose deployment, regression tests and integration version checks.
