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

    def test_configured_port_name_stands_in_for_an_empty_port(self):
        poller=Inventory("https://controller.test/integration/v1","key")
        pages={
            "/sites?offset=0&limit=100":{"data":[{"id":"s","name":"Home","internalReference":"default"}]},
            "/sites/s/devices?offset=0&limit=100":{"data":[{"id":"sw","interfaces":["ports"]}]},
            "/sites/s/devices/sw":{"name":"Core","macAddress":"AA:BB","interfaces":{"ports":[
                {"idx":1,"state":"UP","poe":{"enabled":True}},{"idx":2,"state":"DOWN","poe":{"enabled":True}},
                {"idx":3,"state":"DOWN","poe":{"enabled":True}}]}}
        }
        legacy={
            "https://controller.test/api/s/default/stat/sta":{"data":[{"is_wired":True,"sw_mac":"aa:bb","sw_port":1,"name":"Repeater"}]},
            "https://controller.test/api/s/default/stat/device":{"data":[{"mac":"AA:BB","port_table":[
                {"port_idx":1,"name":"Garage AP"},{"port_idx":2,"name":"Porch camera"},{"port_idx":3,"name":"Port 3"}]}]},
        }
        def opener():
            def open_(request,timeout=None):
                reply=Mock()
                reply.__enter__=lambda self:self
                reply.__exit__=lambda *args:False
                reply.read.return_value=__import__("json").dumps(legacy[request.full_url]).encode()
                return reply
            return Mock(open=open_)
        poller.opener=opener
        with patch.object(poller,"get",side_effect=pages.__getitem__):
            poller.poll()
        ports=poller.snapshot["sites"][0]["switches"][0]["ports"]
        self.assertEqual([p["name"] for p in ports],["Garage AP","Porch camera","Port 3"])
        self.assertEqual([p["clients"] for p in ports],[["Repeater"],[],[]])
        # A connected port keeps showing what is attached; an empty one shows its configured name.
        self.assertEqual(poller.locations["s","sw",1],"Home / Core / Port 1 · Repeater")
        self.assertEqual(poller.locations["s","sw",2],"Home / Core / Port 2 · Porch camera")
        self.assertEqual(poller.locations["s","sw",3],"Home / Core / Port 3 · Attachment unreported")

    def test_binary_rdp_request(self):
        sock=Mock()
        send_request(sock,dict(wire="rdp-negotiate"))
        frame=sock.sendall.call_args.args[0]
        self.assertEqual(len(frame),int.from_bytes(frame[2:4],"big"))
