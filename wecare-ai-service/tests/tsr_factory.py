"""Builds small but realistic TSR bundles in the exact structure Apurva's parser reads."""
import io
import zipfile
from pathlib import Path

LCLOG = """<?xml version="1.0" encoding="UTF-8"?>
<Events>
<Event AgentID="RACLOG" Category="System Health" Severity="Warning" Timestamp="2026-07-25T20:27:30-0500" Sequence="5001">
  <MessageID>NIC100</MessageID>
  <Message>The Integrated NIC 1 Port 3 network link is down.</Message>
  <FQDD>NIC.Integrated.1-3-1</FQDD>
  <MessageArgs><Arg>1</Arg><Arg>3</Arg></MessageArgs>
</Event>
<Event AgentID="RACLOG" Category="Audit" Severity="Informational" Timestamp="2026-07-25T20:27:31-0500" Sequence="5002">
  <MessageID>LOG007</MessageID>
  <Message>The previous log entry was repeated 3 times.</Message>
  <FQDD>iDRAC.Embedded.1</FQDD>
  <MessageArgs><Arg>3</Arg></MessageArgs>
</Event>
<Event AgentID="RACLOG" Category="Audit" Severity="Informational" Timestamp="2026-07-26T10:00:00-0500" Sequence="5003">
  <MessageID>USR0030</MessageID>
  <Message>Successfully logged in using root, from 10.0.0.9 and REDFISH.</Message>
  <FQDD>iDRAC.Embedded.1</FQDD>
  <MessageArgs><Arg>root</Arg><Arg>10.0.0.9</Arg><Arg>REDFISH</Arg></MessageArgs>
</Event>
</Events>
"""

SEL = """Record : 1
Date/Time : Sat Mar 07 2026 18:53:43
Severity : 2
Description : Log cleared.
-----------------------------------------------------------------
Record : 2
Date/Time : Sun Jun 28 2026 18:21:42
Severity : 4
Description : The watchdog timer reset the system.
-----------------------------------------------------------------
"""

STATE = """COMMAND =========>
ls -l /var/cores
OUTPUT ==========>
3336 -rwxrwxr-x 1 root backup 3414235 Dec 19  2024 core.6.10.03.30.20.raidpop.199.gz
"""

DEFAULT_FILES = {
    "tsr/hardware/sysinfo/lcfiles/curr_lclog.xml": LCLOG,
    "tsr/hardware/CurrentMBSEL/CurrentMBSEL.txt": SEL,
    "tsr/hardware/idracstateinfo/iDRACStateInfo.txt": STATE,
    "tsr/metadata.json": '{"note": "unsupported by the parser"}',
}


def make_tsr(folder: Path, name: str = "TSR20260731160128_ZZZ9999.pl.zip", files=None) -> Path:
    path = Path(folder) / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for member, text in (DEFAULT_FILES if files is None else files).items():
            zf.writestr(member, text)
    return path
