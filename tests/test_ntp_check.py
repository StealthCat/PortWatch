import socket
import struct
import threading
import time
import unittest

import watch


def stamp(seconds):
    return struct.pack("!II", (int(seconds) + watch.NTP_EPOCH) % 2**32, int(seconds % 1 * 2**32))


def reply(query, stratum=2, leap=0, reference=bytes([192, 0, 2, 1]), skew=0.0, mode=4):
    now = time.time() + skew
    return (bytes([leap << 6 | 4 << 3 | mode, stratum, 6, 0xEC]) + bytes(8) + reference
            + stamp(now) + query[40:48] + stamp(now) + stamp(now))


class Server:
    """A simulated NTP server on localhost that answers every request from a canned function."""

    def __init__(self, answer):
        self.answer, self.seen = answer, []
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.port = self.udp.getsockname()[1]
        threading.Thread(target=self.datagrams, daemon=True).start()

    def datagrams(self):
        while True:
            try:
                query, peer = self.udp.recvfrom(1024)
            except OSError:
                return
            self.seen.append(query)
            answer = self.answer(query, len(self.seen))
            if answer:
                self.udp.sendto(answer, peer)


class NtpCheckTests(unittest.TestCase):
    def check(self, answer, timeout=2, **extra):
        server = Server(answer)
        self.addCleanup(server.udp.close)
        self.server = server
        return dict(type="ntp", host="127.0.0.1", port=server.port, timeout_seconds=timeout, **extra)

    def test_synchronised_server_passes_and_reports_its_time(self):
        c = self.check(lambda q, n: reply(q))
        grabbed = watch.capture(c, early=True)
        self.assertEqual(grabbed["result"], "ok")
        self.assertIn("stratum: 2\nreference: 192.0.2.1\ntime: 20", grabbed["text"])
        self.assertIn("leap: none\nversion: 4", grabbed["text"])
        self.assertEqual(watch.probe(c), "ok")
        request = self.server.seen[0]
        self.assertEqual((len(request), request[0]), (48, 0x23))

    def test_stratum_one_reference_is_text(self):
        text = watch.capture(self.check(lambda q, n: reply(q, stratum=1, reference=b"GPS\0")), early=True)["text"]
        self.assertIn("stratum: 1\nreference: GPS\n", text)

    def test_unsynchronised_server_fails(self):
        for kwargs in (dict(leap=3), dict(stratum=16)):
            self.assertEqual(watch.probe(self.check(lambda q, n: reply(q, **kwargs))), "NTP server not synchronised")
        unset = lambda q, n: reply(q)[:40] + bytes(8)
        self.assertEqual(watch.probe(self.check(unset)), "NTP server not synchronised")

    def test_kiss_of_death_fails_with_its_code(self):
        c = self.check(lambda q, n: reply(q, stratum=0, reference=b"RATE"))
        self.assertEqual(watch.probe(c), "NTP kiss-of-death RATE")

    def test_offset_limit(self):
        self.assertEqual(watch.probe(self.check(lambda q, n: reply(q, skew=0.2), max_offset_seconds=5)), "ok")
        result = watch.probe(self.check(lambda q, n: reply(q, skew=-90), max_offset_seconds=5))
        self.assertRegex(result, r"^NTP offset -(89|90)\.\d{3}s over 5s$")
        self.assertEqual(watch.probe(self.check(lambda q, n: reply(q, skew=-90))), "ok")

    def test_lost_request_is_resent(self):
        c = self.check(lambda q, n: reply(q) if n > 1 else None, timeout=4)
        self.assertEqual(watch.probe(c), "ok")
        self.assertEqual(len(self.server.seen), 2)

    def test_replies_to_other_requests_are_ignored(self):
        def answer(query, n):
            forged = reply(query)
            return forged[:24] + bytes(8) + forged[32:]
        with self.assertRaises(TimeoutError):
            watch.probe(self.check(answer, timeout=1))

    def test_silent_server_times_out(self):
        with self.assertRaises(TimeoutError):
            watch.probe(self.check(lambda q, n: None, timeout=1))

    def test_malformed_replies_are_rejected(self):
        with self.assertRaises(ValueError):
            watch.probe(self.check(lambda q, n: reply(q, mode=3)))
        with self.assertRaises(ValueError):
            watch.ntp_reply(bytes(20), 0, 0)

    def test_response_rule_matches_reported_lines(self):
        answer = lambda q, n: reply(q, stratum=3)
        self.assertEqual(watch.probe(self.check(answer, contains="stratum: 3")), "ok")
        self.assertEqual(watch.probe(self.check(answer, contains="stratum: 1")), "response pattern missing")

    def test_timestamps_after_2036_are_read_in_the_next_era(self):
        self.assertAlmostEqual(watch.ntp_time(struct.pack("!II", 1, 1 << 31)), 2**32 + 1 - watch.NTP_EPOCH + 0.5)

    def test_validation_and_defaults(self):
        watch.validate_check(dict(type="ntp", timeout_seconds=5), "check", "192.0.2.1")
        watch.validate_check(dict(type="ntp", timeout_seconds=5, host="t", port=1123, max_offset_seconds=0.5), "check", None)
        for bad in (dict(port=0), dict(max_offset_seconds=0), dict(max_offset_seconds=True), dict(max_offset_seconds="1"), dict(name="x")):
            with self.assertRaises(ValueError, msg=bad):
                watch.validate_check(dict(type="ntp", timeout_seconds=5, **bad), "check", "192.0.2.1")
        with self.assertRaises(ValueError):
            watch.validate_check(dict(type="ntp", timeout_seconds=5), "check", None)
        self.assertEqual(watch.resolve_check(dict(type="ntp"), "192.0.2.1"), dict(type="ntp", host="192.0.2.1", port=123))


if __name__ == "__main__":
    unittest.main()
