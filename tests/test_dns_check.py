import socket
import struct
import threading
import unittest

import watch


def record(kind, body):
    return b"\xc0\x0c" + struct.pack("!HHIH", kind, 1, 60, len(body)) + body


class Server:
    """A simulated DNS server on localhost that answers every query from a canned function."""

    def __init__(self, answer, tcp=None):
        self.answer, self.seen = answer, []
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.port = self.udp.getsockname()[1]
        self.tcp = None
        if tcp:
            self.tcp = socket.socket()
            self.tcp.bind(("127.0.0.1", self.port))
            self.tcp.listen()
            threading.Thread(target=self.stream, args=(tcp,), daemon=True).start()
        threading.Thread(target=self.datagrams, daemon=True).start()

    def datagrams(self):
        while True:
            try:
                query, peer = self.udp.recvfrom(4096)
            except OSError:
                return
            self.seen.append(query)
            reply = self.answer(query, len(self.seen))
            if reply:
                self.udp.sendto(reply, peer)

    def stream(self, answer):
        conn, _ = self.tcp.accept()
        with conn:
            size = struct.unpack("!H", conn.recv(2))[0]
            reply = answer(conn.recv(size), 1)
            conn.sendall(struct.pack("!H", len(reply)) + reply)

    def close(self):
        self.udp.close()
        if self.tcp:
            self.tcp.close()


def reply(query, records=(), flags=0x8180):
    return query[:2] + struct.pack("!HHHHH", flags, 1, len(records), 0, 0) + query[12:] + b"".join(records)


class DnsCheckTests(unittest.TestCase):
    def serve(self, answer, tcp=None):
        server = Server(answer, tcp)
        self.addCleanup(server.close)
        return server

    def check(self, server, **extra):
        return watch.resolve_check(dict(type="dns", name="printer.lan", timeout_seconds=3, port=server.port, **extra),
                                   "127.0.0.1")

    def test_answer_is_healthy_and_shown(self):
        server = self.serve(lambda q, n: reply(q, [record(1, bytes([192, 0, 2, 7]))]))
        c = self.check(server)
        self.assertEqual(watch.probe(c), "ok")
        self.assertEqual(watch.capture(c), dict(status=None, text="printer.lan A 192.0.2.7", truncated=False, result="ok"))
        question = server.seen[0][12:]
        self.assertEqual(question, b"\x07printer\x03lan\x00" + struct.pack("!HH", 1, 1))

    def test_record_types_render(self):
        mail = b"\x04mail\xc0\x0c"
        cases = [("AAAA", record(28, socket.inet_pton(socket.AF_INET6, "2001:db8::1")), "printer.lan AAAA 2001:db8::1"),
                 ("MX", record(15, struct.pack("!H", 10) + mail), "printer.lan MX 10 mail.printer.lan"),
                 ("CNAME", record(5, mail), "printer.lan CNAME mail.printer.lan"),
                 ("TXT", record(16, b"\x05hello\x02hi"), 'printer.lan TXT "hello" "hi"')]
        for kind, body, text in cases:
            with self.subTest(kind):
                server = self.serve(lambda q, n, body=body: reply(q, [body]))
                self.assertEqual(watch.capture(self.check(server, record=kind))["text"], text)
                self.assertEqual(struct.unpack("!H", server.seen[0][-4:-2])[0], watch.DNS_RECORDS[kind])

    def test_error_codes_and_empty_answers_fail(self):
        self.assertEqual(watch.probe(self.check(self.serve(lambda q, n: reply(q, flags=0x8183)))), "DNS NXDOMAIN")
        self.assertEqual(watch.probe(self.check(self.serve(lambda q, n: reply(q, flags=0x8182)))), "DNS SERVFAIL")
        self.assertEqual(watch.probe(self.check(self.serve(lambda q, n: reply(q)))), "no DNS answer")

    def test_response_rule_applies_to_the_answers(self):
        server = self.serve(lambda q, n: reply(q, [record(1, bytes([192, 0, 2, 7]))]))
        self.assertEqual(watch.probe(self.check(server, contains="192.0.2.7")), "ok")
        self.assertEqual(watch.probe(self.check(server, contains="192.0.2.8")), "response pattern missing")
        rule = dict(mode="regex", patterns=[r"A 192\.0\.2\.\d+$"])
        self.assertEqual(watch.probe(self.check(server, match=rule)), "ok")

    def test_lost_datagram_is_resent(self):
        server = self.serve(lambda q, n: reply(q, [record(1, bytes(4))]) if n > 1 else None)
        self.assertEqual(watch.probe(self.check(server)), "ok")
        self.assertEqual(len(server.seen), 2)

    def test_silence_times_out_and_foreign_replies_are_ignored(self):
        wrong = lambda q, n: bytes([q[0] ^ 1]) + reply(q, [record(1, bytes(4))])[1:]
        for answer in (lambda q, n: None, wrong):
            c = dict(self.check(self.serve(answer)), timeout_seconds=1)
            with self.assertRaises(TimeoutError):
                watch.probe(c)

    def test_truncated_reply_retries_over_tcp(self):
        full = lambda q, n: reply(q, [record(16, b"\x04full")])
        server = self.serve(lambda q, n: reply(q, flags=0x8380), tcp=full)
        self.assertEqual(watch.capture(self.check(server, record="TXT"))["text"], 'printer.lan TXT "full"')

    def test_malformed_replies_are_failed_checks(self):
        looping = lambda q, n: reply(q)[:6] + b"\x00\x01" + reply(q)[8:] + b"\xc0" + bytes([12 + len(q) - 12])
        short = lambda q, n: reply(q, [record(1, bytes(4))])[:-6]
        mismatch = lambda q, n: q[:2] + reply(b"\0" * 12 + b"\x05other\x00\x00\x01\x00\x01")[2:]
        for answer in (looping, short, mismatch):
            with self.assertRaises(ValueError):
                watch.probe(self.check(self.serve(answer)))

    def test_worker_reports_a_dns_failure_as_a_failed_check(self):
        server = self.serve(lambda q, n: reply(q, flags=0x8185))
        self.assertEqual(watch.sample(self.check(server)), "DNS REFUSED")


class DnsConfigTests(unittest.TestCase):
    def test_defaults_come_from_the_endpoint(self):
        c = dict(type="dns", name="example.com", timeout_seconds=2)
        watch.validate_check(c, host="resolver.lan")
        self.assertEqual(watch.resolve_check(c, "resolver.lan"),
                         dict(type="dns", name="example.com", timeout_seconds=2, host="resolver.lan", port=53, record="A"))
        own = dict(c, host="10.0.0.2", port=5353, record="TXT")
        watch.validate_check(own)
        self.assertEqual(watch.resolve_check(own, "resolver.lan"), own)

    def test_bad_settings_are_named(self):
        base = dict(type="dns", name="example.com", timeout_seconds=2)
        cases = [(dict(base), None, "missing DNS server host"),
                 (dict(base, name="bad name"), "h", "enter the name to query"),
                 (dict(base, name="a..b"), "h", "enter the name to query"),
                 (dict(base, name="x" * 64 + ".com"), "h", "enter the name to query"),
                 (dict(base, record="ANY"), "h", "record must be one of"),
                 (dict(base, record=1), "h", "record must be text"),
                 (dict(base, port=0), "h", "DNS port"),
                 (dict(base, send="x"), "h", "unknown settings"),
                 ({k: v for k, v in base.items() if k != "name"}, "h", "missing name")]
        for check, host, message in cases:
            with self.subTest(message=message, check=check), self.assertRaisesRegex(ValueError, message):
                watch.validate_check(check, host=host)

    def test_names_encode_as_labels(self):
        self.assertEqual(watch.dns_name("_sip._tcp.Example.com."), b"\x04_sip\x04_tcp\x07Example\x03com\x00")


if __name__ == "__main__":
    unittest.main()
