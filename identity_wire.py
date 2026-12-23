"""Read a single outgoing HTTPS sample. Never log or retain curl's debug buffers."""
import hashlib
import struct


class _Reader:
    def __init__(self, data):
        self.data = memoryview(data)
        self.offset = 0

    def take(self, count):
        start = self.offset
        self.offset += count
        if self.offset > len(self.data):
            raise ValueError("short TLS field")
        return self.data[start:self.offset]

    def number(self, width):
        return int.from_bytes(self.take(width), "big")

    def vector(self, width):
        return self.take(self.number(width))

    def done(self):
        return self.offset == len(self.data)


def _grease(code):
    return code >> 8 == code & 255 and code & 15 == 10


def _ids(data):
    return [n for n, in struct.iter_unpack("!H", data) if not _grease(n)]


def _hello(data):
    reader = _Reader(data)
    if data[0] == 22:  # Some backends include a TLS handshake record header.
        reader.take(3)
        body = reader.vector(2)
        if not reader.done():
            return None
        reader = _Reader(body)
    if reader.number(1) != 1:
        return None
    body = reader.vector(3)
    if not reader.done():
        return None
    reader = _Reader(body)
    version = reader.number(2)
    reader.take(32)
    if len(reader.vector(1)) > 32:
        return None
    ciphers = _ids(reader.vector(2))
    if not ciphers or not reader.vector(1):
        return None
    extensions, groups, formats = [], [], []
    if not reader.done():
        ext = _Reader(reader.vector(2))
        if not reader.done():
            return None
        while not ext.done():
            code = ext.number(2)
            value = ext.vector(2)
            if _grease(code):
                continue
            extensions.append(code)
            if code in (10, 11):
                field = _Reader(value)
                if code == 10:
                    groups = _ids(field.vector(2))
                else:
                    formats = list(field.vector(1))
                if not field.done():
                    return None
    fields = [str(version)] + ["-".join(map(str, seq)) for seq in (ciphers, extensions, groups, formats)]
    # JA3 uses MD5 as a public label only. It does not authenticate the peer.
    return hashlib.md5(",".join(fields).encode("ascii"), usedforsecurity=False).hexdigest()


def ja3(data):
    """Complete, bounded ClientHello only. Ignore split records and unrelated messages."""
    if not 40 <= len(data) <= 65535 or data[0] not in (1, 22):
        return None
    try:
        return _hello(data)
    except (ValueError, IndexError, struct.error):
        return None


class Sample:
    """curl calls this for all traffic. Inspect only outbound GET headers and ClientHello."""
    def __init__(self):
        self.ua = self.tls = None
        self.ambiguous = False
        self.sent = False

    def __call__(self, kind, data):
        try:
            if kind == 6 and len(data) > 5 and data[0] in (1, 22):  # CURLINFO_SSL_DATA_OUT
                if self.tls or self.sent:
                    self.ambiguous = True
                self.tls = ja3(data)
            elif kind == 2:  # CURLINFO_HEADER_OUT
                if self.sent or not data.startswith(b"GET ") or len(data) > 65535:
                    self.ambiguous = True
                    return
                self.sent = True
                fields = [line[11:].strip(b" \t") for line in data.split(b"\r\n")[1:]
                          if line[:11].lower() == b"user-agent:"]
                if len(fields) == 1 and fields[0]:
                    self.ua = hashlib.sha256(fields[0]).hexdigest()
        except Exception:
            # Exceptions must never reach the CFFI callback or print a traffic buffer.
            self.ambiguous = True

    def summary(self, preset):
        if self.sent:
            return {"preset": preset, "ua": self.ua, "ja3": None if self.ambiguous else self.tls}
        return None
