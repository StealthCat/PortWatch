import json
import tempfile
import unittest
from urllib.error import HTTPError
from pathlib import Path
from unittest.mock import patch, MagicMock

from integrations import Integrations
from watch import controller_address, controller_routes


class ControllerAddressTests(unittest.TestCase):
    def test_addresses_and_explicit_overrides(self):
        for address, origin in [("controller.lan","https://controller.lan"),("192.0.2.1","https://192.0.2.1"),
                                ("2001:db8::1","https://[2001:db8::1]"),("[2001:db8::1]:9443","https://[2001:db8::1]:9443")]:
            self.assertEqual(controller_address(address),origin)
            self.assertEqual(controller_routes(address)[0],origin+"/proxy/network/integration/v1")
        explicit="https://controller.lan:9443/custom/api"
        self.assertEqual(controller_routes(explicit),[explicit])
        self.assertEqual(len(controller_routes("controller.lan:9443")),2)
        for invalid in ("http://controller.lan","foo bar","https://user@controller.lan","https://controller.lan/?token=x"):
            with self.assertRaises(ValueError):
                controller_address(invalid)

    def test_discovers_and_reuses_standalone_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            integration=Integrations(Path(tmp)/"state","controller.lan","key")
            calls=[]
            def respond(request,timeout):
                calls.append(request.full_url)
                if ":8443/integration/v1/" not in request.full_url:
                    raise OSError("unavailable")
                response=MagicMock()
                response.__enter__.return_value.read.return_value=json.dumps({"data":[]}).encode()
                return response
            with patch("integrations.client") as client:
                client.return_value.open.side_effect=respond
                integration.heartbeat()
                self.assertEqual(integration.health["state"],"Up")
                self.assertEqual(integration.inventory.base,"https://controller.lan:8443/integration/v1")
                calls.clear()
                integration.heartbeat()
                self.assertEqual(calls,[integration.resolved+"/sites?limit=1"])

    def test_discovery_logs_route_and_status_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = Integrations(Path(tmp)/"db", "controller.lan:443", "sensitive-test-key")
            def reject(request, timeout):
                raise HTTPError(request.full_url, 401, "sensitive-server-body", {}, None)
            with patch("integrations.client") as opener, self.assertLogs(level="WARNING") as logs:
                opener.return_value.open.side_effect = reject
                service.heartbeat()
            report = " ".join(logs.output)
            self.assertIn("controller.lan:443/proxy/network/integration/v1", report)
            self.assertIn("controller.lan:443/integration/v1", report)
            self.assertIn("HTTP 401", report)
            self.assertNotIn("sensitive", report)
            self.assertIn("check the API key", service.health["detail"])


class MonitorRouteTests(unittest.TestCase):
    """The monitor loop with a hostname-only controller, whose API route is discovered later."""
    SUFFIX = "/sites/s/devices/w/interfaces/ports/1/actions"
    ROUTES = controller_routes("controller.lan")

    def run_monitor(self, path, resolved, rounds=6):
        """Fail every round; resolved gives the discovered route seen at each round."""
        import watch
        cfg = dict(dry_run=False, api_base="https://controller.lan")
        d = dict(name="radio", site_id="s", switch_id="w", port=1, interval_seconds=1,
                 failure_seconds=2, recovery_seconds=2, check=[{}])
        board = MagicMock(retired=False)
        seen = iter(resolved)

        def sample(check):
            board.integrations.resolved = next(seen)
            return "bad"

        with patch.object(watch, "sample", side_effect=sample), patch.object(watch.time, "sleep"), \
             patch.object(watch.time, "monotonic", side_effect=(n // 2 for n in range(4 * rounds))), \
             patch.object(watch, "cycle", return_value=204) as cycle, self.assertLogs("portwatch", "INFO") as logs:
            with self.assertRaises(StopIteration):
                watch.monitor(cfg, d, path, "key", board)
        actions = [call.args[4] for call in board.update.call_args_list if call.args[4]]
        return cycle, actions, logs.output, board

    def database(self, tmp):
        import sqlite3
        path = str(Path(tmp) / "db")
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")
        return path

    def held(self, path):
        import sqlite3
        with sqlite3.connect(path) as db:
            return [row[0] for row in db.execute("SELECT target FROM incidents")]

    def test_waits_visibly_until_the_route_is_discovered(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.database(tmp)
            cycle, actions, logs, _ = self.run_monitor(path, [""] * 6)
            self.assertEqual(cycle.call_count, 0)
            self.assertEqual(actions, ["PoE cycle waiting for controller discovery"])
            self.assertEqual(sum("cycle is waiting" in line for line in logs), 1)
            self.assertEqual(self.held(path), [])

    def test_cycles_once_on_the_discovered_route(self):
        standalone = self.ROUTES[-1]
        self.assertNotEqual(standalone, self.ROUTES[0])
        with tempfile.TemporaryDirectory() as tmp:
            path = self.database(tmp)
            cycle, actions, _, board = self.run_monitor(path, ["", "", "", standalone, standalone, standalone])
            self.assertEqual(cycle.call_count, 1)
            target, token, opener = cycle.call_args.args
            self.assertEqual((target, token), (standalone + self.SUFFIX, "key"))
            self.assertIs(opener, board.integrations.controller_client)
            self.assertEqual(actions, ["PoE cycle waiting for controller discovery", "Controller accepted PoE cycle (HTTP 204)"])
            self.assertEqual(self.held(path), [standalone + self.SUFFIX])
            # After a restart the first candidate route is assumed until discovery completes; the
            # reservation stored under the discovered route must still suppress a second cycle.
            cycle, actions, _, _ = self.run_monitor(path, [standalone] * 6)
            self.assertEqual(cycle.call_count, 0)
            self.assertEqual(actions, [])
            self.assertEqual(self.held(path), [standalone + self.SUFFIX])
