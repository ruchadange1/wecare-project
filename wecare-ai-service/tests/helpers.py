"""Small synthetic datasets that mirror the real v2 schema exactly."""
import json
import tempfile
from pathlib import Path

from app import config

REAL_DATA = config.SERVICE_ROOT / "data" / "normalized_chunks.jsonl"
LCLOG = "tsr/hardware/sysinfo/lcfiles/curr_lclog.xml"
SEL = "tsr/hardware/CurrentMBSEL/CurrentMBSEL.txt"
STATE = "tsr/hardware/idracstateinfo/iDRACStateInfo.txt"


def event(n, tag, msg_id, content, severity="Warning", category="System Health",
          fqdd="iDRAC.Embedded.1", args=(), ts="2026-07-26T04:02:57-0500", tsr=None):
    return {
        "ticket_id": tag, "service_tag": tag,
        "source_tsr": tsr or f"TSR20260731160128_{tag}.pl.zip",
        "file": LCLOG, "content": content, "line_range": f"{n * 10}-{n * 10 + 9}",
        "timestamp": ts, "severity": severity, "category": category,
        "message_id": msg_id, "sequence": str(1000 + n), "agent_id": "RACLOG",
        "fqdd": fqdd, "message_args": list(args), "chunk_id": f"{tag}_c{n:04d}",
    }


def text_chunk(n, tag, file, content, ts=None, tsr=None):
    return {
        "ticket_id": tag, "service_tag": tag,
        "source_tsr": tsr or f"TSR20260731160128_{tag}.pl.zip",
        "file": file, "content": content, "line_range": f"{n}-{n + 19}",
        "timestamp": ts, "chunk_id": f"{tag}_t{n:04d}",
    }


SEL_CONTENT = (
    "Record : 1\nDate/Time : Sat Mar 07 2026 18:53:43\nSeverity : 2\nDescription : Log cleared.\n"
    "-----------------------------------------------------------------\n"
    "Record : 2\nDate/Time : Sun Jun 28 2026 18:21:42\nSeverity : 4\n"
    "Description : The watchdog timer reset the system.\n"
    "-----------------------------------------------------------------"
)


def faulty_server(tag="AAA1111"):
    return [
        event(1, tag, "NIC100", "The Integrated NIC 1 Port 3 network link is down.",
              fqdd="NIC.Integrated.1-3"),
        event(2, tag, "LOG007", "The previous log entry was repeated 5 times.",
              severity="Informational", category="Audit", args=["5"]),
        event(3, tag, "USR0030", "Successfully logged in using admin, from 10.0.0.5 and REDFISH.",
              severity="Informational", category="Audit", args=["admin", "10.0.0.5", "REDFISH"]),
        event(4, tag, "SYS1003", "System CPU Resetting.", severity="Informational",
              category="Audit", fqdd="iDRAC.Embedded.1"),
        event(5, tag, "NIC101", "The Integrated NIC 1 Port 3 network link is started.",
              severity="Informational", fqdd="NIC.Integrated.1-3"),
        event(6, tag, "USR0034", "Login attempt alert for svc.monitor from 10.226.1.9 using API, "
                                 "IP will be blocked for 60 seconds.", category="Audit",
              args=["svc.monitor", "10.226.1.9", "API"]),
        text_chunk(100, tag, SEL, SEL_CONTENT, ts="Sat Mar 07 2026 18:53:43"),
        text_chunk(200, tag, STATE, "header line\nother line\n"
                                    "[12.5] mctpd Bus:4 I2C mux switching failed\nnext line\nlast line"),
    ]


def quiet_server(tag="BBB2222"):
    """Only routine activity: the honest answer is 'no significant findings'."""
    return [
        event(1, tag, "USR0030", "Successfully logged in using admin, from 10.0.0.5 and REDFISH.",
              severity="Informational", category="Audit"),
        event(2, tag, "SRV088", "The SupportAssist Collection operation is successfully completed.",
              severity="Informational", category="Audit"),
        text_chunk(100, tag, STATE, "uptime 12 days\nall services running"),
    ]


def write_jsonl(records, lines_extra=()):
    tmp = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8")
    for r in records:
        tmp.write(json.dumps(r) + "\n")
    for line in lines_extra:
        tmp.write(line + "\n")
    tmp.close()
    return Path(tmp.name)
