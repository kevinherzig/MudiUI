#!/usr/bin/env python3
"""Dump the modem's SIM/eSIM view so slot handling can be verified against the live box.

Read-only: it never switches a slot, writes a setting or sends a set-AT — only queries.
Identifiers (IMSI/ICCID/EID/IMEI/phone) are masked so the output is safe to paste.

Run on the Mudi with the eSIM ACTIVE, then again on the physical SIM:

    ssh root@<router-ip> 'cat > /tmp/diag_sim.py' < src/diag_sim.py
    ssh root@<router-ip> 'python3 /tmp/diag_sim.py' > esim.txt

What to look for in the output:
  * cellular.modem status -> current_sim_slot: the slot number an eSIM reports.
  * cellular.network info -> does `networks` list every slot, and does the `slot` argument
    filter it? Which entry carries the negative rsrp (the one actually on air)?
  * a per-slot `slot_type` / `slot_support_esim` value: what marks a slot as an eSIM.
  * AT+QSPN / AT+COPS? per sub_id: which sub_id returns the ACTIVE SIM's operator.
"""
import json
import re
import subprocess
import sys

BUS = "cpu"
SLOTS = (0, 1, 2)
SECRET = re.compile(r'("(?:imsi|iccid|eid|imei|msisdn|phone_number|number|sim_number)"\s*:\s*")([^"]*)(")', re.I)


TYPES = ("String", "Integer", "Boolean", "Table", "Array", "Double")   # ubus -v signatures


def mask(text):
    def keep_tail(m):
        v = m.group(2)
        if v in TYPES:                                   # a signature, not a captured value
            return m.group(0)
        return m.group(1) + ("*" * max(0, len(v) - 4) + v[-4:] if len(v) > 4 else "****") + m.group(3)
    text = SECRET.sub(keep_tail, text)
    return re.sub(r"\b(\d{6})\d{4,}\b", r"\1******", text)   # bare IMSI/ICCID/EID digit runs


def run(cmd):
    try:
        o = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return (o.stdout or o.stderr or "").strip()
    except Exception as e:
        return "!! %s" % e


def show(title, cmd):
    print("\n### %s\n$ %s" % (title, " ".join(cmd)))
    out = run(cmd)
    print(mask(out) if out else "(empty)")


def ubus(obj, method, args=None):
    show("%s %s %s" % (obj, method, args or ""),
         ["ubus", "call", obj, method, json.dumps(args or {})])


def main():
    print("== ubus objects ==")
    objs = [l for l in run(["ubus", "list"]).splitlines()
            if re.search(r"cell|modem|sim|lpm|mcu", l, re.I)]
    print("\n".join(objs) or "(none)")

    for o in objs:
        show("signatures: " + o, ["ubus", "-v", "list", o])

    # --- modem / SIM state -------------------------------------------------
    ubus("cellular.modem", "status", {"bus": BUS})
    ubus("cellular.modem", "status")
    for obj, meth in (("cellular.sim", "info"), ("cellular.sim", "status"),
                      ("cellular.esim", "status"), ("cellular.esim", "list"),
                      ("cellular.esim", "profile_list")):
        ubus(obj, meth, {"bus": BUS})

    # --- serving cell, with and without the slot filter --------------------
    ubus("cellular.network", "info", {"bus": BUS})
    for s in SLOTS:
        ubus("cellular.network", "info", {"bus": BUS, "slot": s})

    # --- carrier per sub_id (which one tracks the ACTIVE sim?) -------------
    for cmd in ('AT+QSPN', 'AT+COPS?', 'AT+QUIMSLOT?', 'AT+CPIN?'):
        for sub in SLOTS:
            ubus("modem.CPU.AT", "get_result_AT", {"cmd": cmd, "sub_id": sub, "timeout": 5})

    # --- band lists: what `Settings -> Lock current band` reads, narrows and restores ---
    for key in ("nr5g_band", "nsa_nr5g_band", "lte_band"):
        for sub in SLOTS[1:]:
            ubus("modem.CPU.AT", "get_result_AT",
                 {"cmd": 'AT+QNWPREFCFG="%s"' % key, "sub_id": sub, "timeout": 5})

    # --- GL's own config: how the slots are declared -----------------------
    for pkg in ("cellular", "modem", "glmodem", "mudi"):     # mudi.main.band_saved lives here
        show("uci " + pkg, ["uci", "-q", "show", pkg])


if __name__ == "__main__":
    sys.exit(main())
