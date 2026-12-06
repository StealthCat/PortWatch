# Changelog

## 1.1.0

1. Ship `.env.sample` and ignore deployment-specific `.env` files. [PR #1](https://github.com/StealthCat/PortWatch/pull/1)
2. Serve PortWatch through Caddy and manage the dashboard hostname, ACME directory and private CA trust in PortWatch.

## 1.0.0

1. Monitor HTTP and TCP responses and cycle a configured UniFi PoE port after sustained failure. Dry-run mode previews actions and persistent incident reservations suppress repeated resets.
2. View check results, the failure window, switch port and recent events in the read-only dashboard.
3. Add Docker Compose deployment, regression tests and integration version checks.
