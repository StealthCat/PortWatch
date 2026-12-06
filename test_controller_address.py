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
