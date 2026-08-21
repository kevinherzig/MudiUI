#!/usr/bin/env python3
"""Strip identity out of a `src/diag_sim.py` capture so it can be published.

    python3 docs/redact_capture.py docs/*.txt        # rewrites in place

`diag_sim.py` masks the obvious identifiers as it captures, but a raw dump still carries
the operator names, home network codes, APNs, WAN/DNS addresses and serving-cell IDs — and
a cell ID is roughly a location. This is the pass to run before a capture goes into a repo
or a pull request.

It matches by FIELD, never by value, so this script never has to contain the very strings
it removes. Each distinct value gets a stable placeholder, so cross-references inside the
capture survive: the same carrier is `CarrierA` everywhere it appears, including inside
`+QSPN:` / `+COPS:` AT payloads and their UCS2-hex form.

What it deliberately leaves alone — this is the technical content a reader needs:
slot numbers, sim `type` (0 = card, 1 = eSIM), `status`/`strength`/`technology`, band,
mode, RSRP/RSRQ/SINR, bandwidths, `tx_channel`, netmasks, whether an entry has an IP at
all, and the `QNWPREFCFG` band lists.

Running it twice is a no-op: placeholders map to themselves.
"""
import re
import sys

HEADER = (
    "# REDACTED FOR PUBLICATION by docs/redact_capture.py. Operator names, SIM identifiers,\n"
    "# MCC/MNC, APNs, IP addresses and serving-cell IDs are placeholders. Everything the\n"
    "# code reasons about is as captured: slot numbers, sim `type` (0 card / 1 eSIM), band,\n"
    "# mode, rsrp, tx_channel, which entry carries an IP, and the QNWPREFCFG band lists.\n"
)

ID_KEYS = ("iccid", "imsi", "imei", "eid", "msisdn", "phone_number", "sim_number",
           "number", "serial", "sn")
NAME_KEYS = ("carrier", "operator", "network_name", "spn", "provider")
APN_KEYS = ("apn",)
ADDR_KEYS = ("ip", "gateway", "dns", "dns1", "dns2", "server", "endpoint")

# Ranges this script hands out. Anything already inside them is treated as redacted, which
# is what makes a second run a no-op.
PLACEHOLDER_NETS = ("192.0.2.", "10.0.0.", "100.64.0.")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
HEXID = re.compile(r"^[0-9A-Fa-f]{5,10}$")
TYPES = ("String", "Integer", "Boolean", "Table", "Array", "Double")   # `ubus -v list` signatures


def is_ucs2(s):
    return len(s) >= 8 and len(s) % 4 == 0 and all(c in "0123456789abcdefABCDEF" for c in s)


def from_ucs2(s):
    try:
        return bytes.fromhex(s).decode("utf-16-be").strip("\x00")
    except Exception:
        return None


def to_ucs2(s):
    return "".join("%04X" % ord(c) for c in s)


class Redactor:
    """Allocates a stable placeholder per distinct real value, per class of value."""

    def __init__(self):
        self.maps = {}
        self.counts = {}

    def _get(self, kind, value, make):
        m = self.maps.setdefault(kind, {})
        if value not in m:
            m[value] = make(len(m))
            self.counts[kind] = self.counts.get(kind, 0) + 1
        return m[value]

    def name(self, v):                                   # operator name -> CarrierA, ...
        if re.fullmatch(r"Carrier[A-Z]", v or ""):
            return v
        return self._get("name", v, lambda i: "Carrier" + chr(ord("A") + i % 26))

    def ident(self, v):                                  # keeps the shape, drops the digits
        if not v or v in TYPES or set(v) == {"*"} or re.fullmatch(r"\*+\d{4}", v):
            return v                       # a ubus signature, absent, fully masked, or already ours
        return self._get("ident", v, lambda i: "*" * max(0, len(v) - 4) + "%04d" % (i + 1))

    def apn(self, v):
        if not v or v.endswith(".example.net") or v == "internet":
            return v
        return self._get("apn", v, lambda i: "apn%s.example.net" % (i or ""))

    def addr(self, v):
        if (not v or v.startswith("255.") or v == "0.0.0.0"
                or any(v.startswith(p) for p in PLACEHOLDER_NETS)):
            return v
        return self._get("addr", v, lambda i: "192.0.2.%d" % (i + 1))

    def cell(self, v):                                   # a cell ID locates the device
        if not v or not HEXID.match(v) or v.startswith("1A2B"):
            return v
        return self._get("cell", v, lambda i: "1A2B%03X" % (i + 1))

    def mcc(self, v):
        return "001" if v and v != "001" else v          # 001 is the reserved test MCC

    def mnc(self, v):
        if not v or re.fullmatch(r"0[1-9]", v):
            return v
        return self._get("mnc", v, lambda i: "%02d" % (i + 1))

    def plmn(self, v):                                   # MCC+MNC as one 5-6 digit string
        if not v or v.startswith("001"):
            return v
        return self._get("plmn", v, lambda i: "001%02d" % (i + 1))


def redact(text, r):
    def field(keys, fn):
        """Rewrite "key": "value" for the given JSON keys, in plain and \\"escaped\\" form."""
        def sub(m):
            return m.group(1) + fn(m.group(2)) + m.group(3)
        pat = r'(\\?"(?:%s)\\?"\s*:\s*\\?")([^"\\]*)(\\?")' % "|".join(keys)
        return re.compile(pat, re.I).sub(sub, text)

    text = field(ID_KEYS, r.ident)
    text = field(NAME_KEYS, r.name)
    text = field(APN_KEYS, r.apn)
    text = field(ADDR_KEYS, r.addr)
    text = field(("mcc",), r.mcc)
    text = field(("mnc",), r.mnc)
    text = field(("id",), r.cell)                        # cell_info.id (hex); tx_channel untouched

    # apn_list / dns arrays: bare quoted strings under the key, across following lines
    def array(key, fn):
        def sub(m):
            body = re.sub(r'"([^"]+)"', lambda x: '"%s"' % fn(x.group(1)), m.group(2))
            return m.group(1) + body + m.group(3)
        return re.sub(r'("%s"\s*:\s*\[)(.*?)(\])' % key, sub, text, flags=re.S)

    text = array("apn_list", r.apn)
    text = array("dns", r.addr)

    # AT payloads. +QSPN gives three operator names (plain OR UCS2-hex) then a PLMN;
    # +COPS gives one name. Handle the whole line so a stray '","' elsewhere is never hit.
    def at_name(v):
        if is_ucs2(v):
            plain = from_ucs2(v)
            return to_ucs2(r.name(plain)) if plain else v
        return r.name(v)

    def at_field(m):
        v = m.group(2)
        if re.fullmatch(r"\d{5,6}", v):                   # the trailing MCC+MNC, not a name
            return m.group(1) + r.plmn(v) + m.group(3)
        return m.group(1) + at_name(v) + m.group(3)

    QUOTED = re.compile(r'(\\?")([^"\\]*)(\\?")')

    text = re.sub(r'(\+QSPN:)([^\n]*?)(\\r)',
                  lambda m: m.group(1) + QUOTED.sub(at_field, m.group(2)) + m.group(3), text)
    text = re.sub(r'(\+COPS:\s*\d+,\s*\d+,\s*\\?")([^"\\]*)(\\?")',
                  lambda m: m.group(1) + at_name(m.group(2)) + m.group(3), text)

    # bare identifier digit runs in AT answers (+CIMI, +CGSN)
    text = re.sub(r'(\+(?:CIMI|CGSN|ICCID)[^\r\n]*?)(\d{10,})',
                  lambda m: m.group(1) + r.ident(m.group(2)), text)

    # anything addressable we did not reach by key
    text = IPV4.sub(lambda m: r.addr(m.group(0)), text)
    return text


def main(paths):
    if not paths:
        print(__doc__.strip().splitlines()[2].strip())
        return 2
    for path in paths:
        r = Redactor()
        text = open(path).read()
        body = text.split(HEADER.splitlines()[0])[-1] if text.startswith("# REDACTED") else text
        if text.startswith("# REDACTED"):                # re-running: drop the old header first
            body = text[text.index("\n\n") + 2:]
        out = HEADER + "\n" + redact(body, r)
        open(path, "w").write(out)
        summary = ", ".join("%s x%d" % (k, v) for k, v in sorted(r.counts.items())) or "nothing"
        print("%s: %s" % (path, summary))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
