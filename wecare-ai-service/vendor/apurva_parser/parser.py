import json
import re
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

DATA_FOLDER = Path("data")
OUTPUT_FILE = Path("normalized_chunks.jsonl")
SUPPORTED_FORMATS = (".log", ".txt", ".xml")


def extract_ticket_id(filename):
    match = re.search(r"_([A-Za-z0-9]+)\.pl\.zip$", filename, re.IGNORECASE)
    if match:
        return match.group(1)
    raise ValueError(f"Could not extract ticket/service tag from filename: {filename}")


def extract_timestamp(text):
    patterns = [
        r"\d{2}/\d{2}/\d{2,4}\s*-\s*\d{1,2}:\d{2}:\d{2}",
        r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[+-]\d{4})?",
        r"[A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\w+\s+\d{4}",
        r"[A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{4}\s+\d{2}:\d{2}:\d{2}",
        r"\d{14}\.\d{6}[+-]\d{3}",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(0)
    return None


def decode_text(raw_bytes):
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw_bytes.decode("cp1252", errors="replace")


def parse_log(file_name, content, ticket_id, source_tsr):
    chunks = []
    lines = content.splitlines()
    clean_lines = []

    for line_number, line in enumerate(lines, start=1):
        line = line.replace("\x00", "").strip()
        if line:
            clean_lines.append((line_number, line))

    for i in range(0, len(clean_lines), 20):
        chunk = clean_lines[i:i + 20]
        if not chunk:
            continue

        start_line = chunk[0][0]
        end_line = chunk[-1][0]
        text = "\n".join(line for _, line in chunk)

        chunks.append({
            "ticket_id": ticket_id,
            "service_tag": ticket_id,
            "source_tsr": source_tsr,
            "file": file_name,
            "content": text,
            "line_range": f"{start_line}-{end_line}",
            "timestamp": extract_timestamp(text),
        })

    return chunks


def parse_curr_lclog_xml(file_name, raw_content, ticket_id, source_tsr):
    """Create one normalized record for every <Event> in curr_lclog.xml."""
    try:
        root = ET.fromstring(raw_content)
    except ET.ParseError as error:
        raise ValueError(f"XML parse error: {error}") from error

    text = decode_text(raw_content)
    event_matches = list(re.finditer(r"<Event\b.*?</Event>", text, flags=re.DOTALL))
    events = list(root.iter("Event"))
    chunks = []

    for index, event in enumerate(events):
        def child_text(tag):
            element = event.find(tag)
            return element.text.strip() if element is not None and element.text else ""

        message_args = []
        args_element = event.find("MessageArgs")
        if args_element is not None:
            for arg in args_element.findall("Arg"):
                if arg.text and arg.text.strip():
                    message_args.append(arg.text.strip())

        if index < len(event_matches):
            match = event_matches[index]
            start_line = text[:match.start()].count("\n") + 1
            end_line = text[:match.end()].count("\n") + 1
            line_range = f"{start_line}-{end_line}"
        else:
            line_range = None

        chunks.append({
            "ticket_id": ticket_id,
            "service_tag": ticket_id,
            "source_tsr": source_tsr,
            "file": file_name,
            "content": child_text("Message"),
            "line_range": line_range,
            "timestamp": event.attrib.get("Timestamp"),
            "severity": event.attrib.get("Severity"),
            "category": event.attrib.get("Category"),
            "message_id": child_text("MessageID"),
            "sequence": event.attrib.get("Sequence"),
            "agent_id": event.attrib.get("AgentID"),
            "fqdd": child_text("FQDD"),
            "message_args": message_args,
        })

    return chunks


def parse_other_xml(file_name, raw_content, ticket_id, source_tsr):
    """Keep the existing generic behavior for XML files other than curr_lclog.xml."""
    try:
        root = ET.fromstring(raw_content)
    except ET.ParseError as error:
        raise ValueError(f"XML parse error: {error}") from error

    text_parts = []
    for element in root.iter():
        if element.text and element.text.strip():
            text_parts.append(element.text.strip())

    text = "\n".join(text_parts)
    lines = decode_text(raw_content).splitlines()

    if not text:
        return []

    return [{
        "ticket_id": ticket_id,
        "service_tag": ticket_id,
        "source_tsr": source_tsr,
        "file": file_name,
        "content": text,
        "line_range": f"1-{len(lines)}",
        "timestamp": extract_timestamp(text),
    }]


zip_files = sorted(DATA_FOLDER.glob("*.pl.zip"))
if not zip_files:
    raise FileNotFoundError("No TSR .pl.zip files found in the data folder.")

all_chunks = []
skipped_files = []
xml_errors = []

for zip_path in zip_files:
    try:
        ticket_id = extract_ticket_id(zip_path.name)
    except ValueError as error:
        print(f"\nSKIPPED TSR: {zip_path.name}")
        print(f"Reason: {error}")
        skipped_files.append({"tsr": zip_path.name, "reason": str(error)})
        continue

    print(f"\nProcessing: {zip_path.name}")
    print(f"Service Tag: {ticket_id}")
    tsr_chunks = []

    try:
        with zipfile.ZipFile(zip_path, "r") as tsr:
            for file_name in tsr.namelist():
                lower_name = file_name.lower()
                if file_name.endswith("/") or not lower_name.endswith(SUPPORTED_FORMATS):
                    continue

                try:
                    with tsr.open(file_name, "r") as file:
                        raw_content = file.read()

                    if lower_name.endswith(".xml"):
                        if lower_name.endswith("curr_lclog.xml"):
                            chunks = parse_curr_lclog_xml(file_name, raw_content, ticket_id, zip_path.name)
                        else:
                            chunks = parse_other_xml(file_name, raw_content, ticket_id, zip_path.name)
                    else:
                        chunks = parse_log(file_name, decode_text(raw_content), ticket_id, zip_path.name)

                    tsr_chunks.extend(chunks)

                except Exception as error:
                    print(f"  ERROR: {file_name}")
                    print(f"  Reason: {error}")
                    if lower_name.endswith(".xml"):
                        xml_errors.append({"tsr": zip_path.name, "file": file_name, "error": str(error)})
                    else:
                        skipped_files.append({"tsr": zip_path.name, "file": file_name, "reason": str(error)})

    except zipfile.BadZipFile as error:
        print(f"  ERROR: Invalid ZIP file: {error}")
        skipped_files.append({"tsr": zip_path.name, "reason": f"Invalid ZIP file: {error}"})
        continue

    all_chunks.extend(tsr_chunks)
    print(f"Created {len(tsr_chunks)} chunks.")

for index, chunk in enumerate(all_chunks, start=1):
    chunk["chunk_id"] = f"chunk_{index:06d}"

with open(OUTPUT_FILE, "w", encoding="utf-8") as file:
    for chunk in all_chunks:
        file.write(json.dumps(chunk, ensure_ascii=False) + "\n")

report = {
    "total_tsr_files": len(zip_files),
    "total_normalized_chunks": len(all_chunks),
    "skipped_files": skipped_files,
    "xml_errors": xml_errors,
}

with open("parser_report.json", "w", encoding="utf-8") as file:
    json.dump(report, file, indent=2, ensure_ascii=False)

print("\n--------------------------------")
print(f"Total normalized chunks: {len(all_chunks)}")
print("--------------------------------")
if skipped_files:
    print(f"Skipped/error files: {len(skipped_files)}")
if xml_errors:
    print(f"XML parse errors: {len(xml_errors)}")
print("Saved: normalized_chunks.jsonl")
print("Saved: parser_report.json")
