# Apurva's TSR parser (vendored, unchanged)

`parser.py` is Apurva's v2 extraction script (from `ai-data-analyzer.zip`),
copied byte-for-byte. SHA-256:
`e8d3f8b84cfc002e9433df333c2447748505d01674de3032f738f6afc8815054`

The AI service never edits or imports it. `app/ingest.py` runs it as a
subprocess in a private temporary folder containing exactly one TSR, then
prefixes its `chunk_000001`-style ids with the TSR name so they stay unique.

To update: replace `parser.py` with Apurva's new version, run the tests
(`python -m pytest -q`), and update the hash above.
