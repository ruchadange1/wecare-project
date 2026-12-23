
# ── Issue 2: Backend citation validation tests ───────────────────────────

def test_narrative_section_validation_flags_uncited_sections(store, evidence):
    """Section validation identifies sections without valid citations."""
    from app.citations import validate_narrative_sections, CitationValidator
    
    validator = CitationValidator(store, {}, "TAG", "tsr.zip")
    
    report = {
        'initial_insights': 'Server had issues. See E01 for details.',
        'change_event_analysis': 'No change events detected.',
        'entity_analysis': '',
        'final_report': 'Investigation complete.'
    }
    
    section_val = validate_narrative_sections(report, validator, evidence_available=True)
    
    # initial_insights has E01 but it's invalid (not in evidence)
    assert section_val['initial_insights']['has_content']
    assert not section_val['initial_insights']['has_citation']
    
    # change_event_analysis has content but no citations at all
    assert section_val['change_event_analysis']['has_content']
    assert not section_val['change_event_analysis']['has_citation']
    
    # entity_analysis is empty
    assert not section_val['entity_analysis']['has_content']


def test_report_needs_retry_true_when_no_valid_citations(store):
    """Retry required when evidence exists but no section cites it."""
    from app.citations import report_needs_retry
    
    report = {
        'initial_insights': 'Issues detected.',
        'final_report': 'Investigation complete.',
        'change_event_analysis': '',
        'entity_analysis': ''
    }
    
    # Has content but no E## keys
    assert report_needs_retry(
        raw={'initial_insights': 'Issues'}, 
        report=report, 
        require_citations=True,
        evidence_available=True
    )


def test_report_does_not_require_citations_when_no_evidence(store):
    """Report without evidence should not require citations."""
    from app.citations import report_needs_retry
    
    report = {
        'initial_insights': 'No issues found.',
        'final_report': 'System healthy.',
        'change_event_analysis': '',
        'entity_analysis': ''
    }
    
    # No evidence available, so citations not required
    assert not report_needs_retry(
        raw={'initial_insights': 'No issues'},
        report=report,
        require_citations=False,
        evidence_available=False
    )

