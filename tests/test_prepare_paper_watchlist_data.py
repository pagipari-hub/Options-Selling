import pytest

from prepare_paper_watchlist_data import classify_company, extract_total_borrowings


def test_bank_classification_uses_issuer_name():
    assert classify_company("HDFC Bank Limited") == "BANK"
    assert classify_company("The Federal Bank Limited") == "BANK"


def test_nbfc_is_non_bank():
    assert classify_company("Bajaj Finance Limited") == "NON_BANK"


def test_missing_company_name_is_unknown():
    assert classify_company("") == "UNKNOWN"


def test_extracts_explicit_zero_aggregate_only_from_balance_sheet_context():
    xml = """<xbrl>
      <context id="OneI"><period><instant>2026-09-30</instant></period></context>
      <context id="OneD"><period><startDate>2026-07-01</startDate><endDate>2026-09-30</endDate></period></context>
      <TotalBorrowings contextRef="OneI">0</TotalBorrowings>
      <TotalBorrowings contextRef="OneD">999999</TotalBorrowings>
    </xbrl>"""
    value, tags, status = extract_total_borrowings(xml)
    assert value == 0
    assert tags == "TotalBorrowings"
    assert status == "aggregate_fact"


def test_requires_both_borrowings_components_when_no_aggregate():
    xml = """<xbrl>
      <LongTermBorrowings contextRef="OneI">0</LongTermBorrowings>
      <ShortTermBorrowings contextRef="OneI">0</ShortTermBorrowings>
    </xbrl>"""
    value, tags, status = extract_total_borrowings(xml)
    assert value == 0
    assert status == "sum_current_noncurrent"


def test_recognizes_nse_borrowings_noncurrent_tag_spelling():
    xml = """<xbrl>
      <BorrowingsCurrent contextRef="OneI">0</BorrowingsCurrent>
      <BorrowingsNoncurrent contextRef="OneI">0</BorrowingsNoncurrent>
    </xbrl>"""
    value, tags, status = extract_total_borrowings(xml)
    assert value == 0
    assert tags == "BorrowingsNoncurrent+BorrowingsCurrent"
    assert status == "sum_current_noncurrent"


def test_does_not_infer_zero_from_one_missing_component():
    xml = """<xbrl>
      <LongTermBorrowings contextRef="OneI">0</LongTermBorrowings>
    </xbrl>"""
    value, tags, status = extract_total_borrowings(xml)
    assert value is None
    assert status == "incomplete_or_unmapped_borrowings_facts"
