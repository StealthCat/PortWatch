"""Read-only, pre-authentication database listener checks."""
import struct


NAMES = {"mssql": "SQL Server", "mysql": "MySQL", "postgresql": "PostgreSQL"}


def read_exact(conn, size):
    data = bytearray()
    while len(data) < size:
        part = conn.recv(size - len(data))
        if not part:
            raise ValueError("Incomplete database handshake")
        data.extend(part)
    return bytes(data)


def mysql_greeting(conn):
    header = read_exact(conn, 4)
    size = int.from_bytes(header[:3], "little")
    if header[3] != 0 or not 1 <= size <= 65535:
        raise ValueError("Invalid MySQL greeting header")
    body = read_exact(conn, size)
    if body[0] == 0xff:
        raise ValueError("MySQL refused the connection")
    version, separator, fields = body[1:].partition(b"\0")
    if body[0] != 10 or not version or not separator or len(fields) < 15 or fields[12] != 0:
        raise ValueError("Invalid MySQL protocol 10 greeting")
    # Only expose the version, never the greeting's authentication challenge.
    return "MySQL protocol 10 · server version " + version[:255].decode("ascii", errors="replace")


def sql_server_prelogin(conn):
    # TDS 7.x PRELOGIN with VERSION and ENCRYPTION options.
    conn.sendall(bytes.fromhex("1201001a00000100 00000b0006 0100110001 ff 100000000000 01"))
    header = read_exact(conn, 8)
    size = int.from_bytes(header[2:4], "big")
    if header[0] != 4 or not header[1] & 1 or size < 20:
        raise ValueError("Invalid SQL Server PRELOGIN header")
    body = read_exact(conn, size - 8)
    offset, length = struct.unpack_from(">HH", body, 1)
    if body[0] != 0 or length != 6 or offset + length > len(body) or 255 not in body[:offset:5]:
        raise ValueError("Invalid SQL Server PRELOGIN version")
    major, minor, build = struct.unpack_from(">BBH", body, offset)
    return f"SQL Server TDS PRELOGIN · server version {major}.{minor}.{build}"


def greeting(conn, wire):
    if wire == "mysql":
        return mysql_greeting(conn)
    if wire == "mssql":
        return sql_server_prelogin(conn)
    conn.sendall(struct.pack(">II", 8, 80877103))
    response = conn.recv(8192)
    if response not in (b"S", b"N"):
        raise ValueError("Invalid PostgreSQL SSL negotiation response")
    return "PostgreSQL SSL negotiation · TLS " + ("supported" if response == b"S" else "unavailable")
