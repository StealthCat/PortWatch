import unittest
from unittest.mock import Mock, patch
from inventory import Inventory
from watch import send_request


class InventoryTests(unittest.TestCase):
    def test_discovery_and_stale_snapshot(self):
        poller=Inventory("https://controller.test/integration/v1","key")
        pages={
            "/sites?offset=0&limit=100":{"data":[{"id":"s","name":"Home"}]},
            "/sites/s/devices?offset=0&limit=100":{"data":[{"id":"sw","interfaces":["ports"]}]},
            "/sites/s/devices/sw":{"name":"Core","macAddress":"AA:BB","interfaces":{"ports":[
                {"idx":1,"state":"UP","poe":{"enabled":True}},{"idx":2,"state":"DOWN"}]}}
        }
        with patch.object(poller,"get",side_effect=pages.__getitem__), patch.object(poller,"attachments",return_value={("aa:bb","1"):["Repeater"]}):
            poller.poll()
        sites=poller.snapshot["sites"]
        self.assertEqual(sites[0]["switches"][0]["ports"][0]["clients"],["Repeater"])
        self.assertFalse(sites[0]["switches"][0]["ports"][1]["poe"])
        with patch.object(poller,"get",side_effect=OSError):
            poller.poll()
        self.assertEqual(poller.snapshot["sites"],sites)

    def test_binary_rdp_request(self):
        sock=Mock()
        send_request(sock,dict(wire="rdp-negotiate"))
        frame=sock.sendall.call_args.args[0]
        self.assertEqual(len(frame),int.from_bytes(frame[2:4],"big"))
