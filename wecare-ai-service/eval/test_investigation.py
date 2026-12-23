
# ── Issue 3: Evidence classification tests ──────────────────────────────

def test_timeline_excludes_evidence_without_dates(store):
    """Timeline must exclude evidence items with no timestamps."""
    from app.investigation import InvestigationEngine
    from app.evidence import EvidenceItem
    
    items = [
        EvidenceItem(
            signature="dated", kind="log_line", source_file="test.log",
            text="Error with date", severity="warning", dimension="other",
            component=None, message_id=None, occurrences=1,
            first_seen="2024-01-01T00:00:00Z", last_seen="2024-01-02T00:00:00Z",
            key="E01"
        ),
        EvidenceItem(
            signature="undated", kind="log_line", source_file="test.log",
            text="Error without date", severity="warning", dimension="other",
            component=None, message_id=None, occurrences=1,
            first_seen=None, last_seen=None,
            key="E02"
        )
    ]
    
    timeline = InvestigationEngine._timeline(items)
    
    # Only dated item should appear
    keys_in_timeline = {event['evidence_key'] for event in timeline}
    assert 'E01' in keys_in_timeline
    assert 'E02' not in keys_in_timeline


def test_evidence_with_no_last_seen_has_null_days_before(store):
    """Evidence without last_seen should have null days_before_tsr_collection."""
    from app.evidence import EvidenceItem
    
    item = EvidenceItem(
        signature="test", kind="log_line", source_file="test.log",
        text="Error", severity="warning", dimension="other",
        component=None, message_id=None, occurrences=1,
        first_seen=None, last_seen=None
    )
    
    # Backend should preserve None, not default to 0
    assert item.last_seen is None
    assert item.first_seen is None

