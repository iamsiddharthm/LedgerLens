"""Unit tests for messy Indian bank & UPI CSV parsing."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.services.categorizer import DEFAULT_FALLBACK_RULES, MerchantCategorizer
from app.services.csv_parser import parse_bank_csv

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_data"


def _make_categorizer() -> MerchantCategorizer:
    return MerchantCategorizer(rules=DEFAULT_FALLBACK_RULES)


def test_parse_hdfc_messy_sample():
    raw = (SAMPLE_DIR / "hdfc_upi_messy_sample.csv").read_bytes()
    result = parse_bank_csv(raw, categorizer=_make_categorizer())

    assert result.encoding == "utf-8-sig"
    assert result.skipped_preamble_lines == 5
    assert result.skipped_footer_lines >= 2
    assert "HDFC" in result.bank_format
    assert result.row_errors == []
    assert len(result.transactions) > 150

    merchants = {t.merchant_name for t in result.transactions}
    assert "Netflix" in merchants
    assert "Spotify" in merchants
    assert "BMTC Bus Pass" in merchants
    assert "JioFiber Broadband" in merchants
    assert "Swiggy" in merchants
    assert "Zomato" in merchants
    assert "Myntra" in merchants

    # Verify both identical Chai Point payments on 2026-12-20 survive (distinct UPI refs)
    chai_dec20 = [
        t for t in result.transactions
        if t.txn_date == date(2026, 12, 20) and t.merchant_name == "Chai Point" and t.amount == Decimal("110.00")
    ]
    assert len(chai_dec20) == 2

    # Verify accidental duplicate Myntra payments both import so anomaly detector can flag them
    myntra_dec8 = [
        t for t in result.transactions
        if t.txn_date == date(2026, 12, 8) and t.merchant_name == "Myntra" and t.amount == Decimal("1899.00")
    ]
    assert len(myntra_dec8) == 2


def test_parse_sbi_sample_deduplicates_identical_utr():
    raw = (SAMPLE_DIR / "sbi_statement_sample.csv").read_bytes()
    result = parse_bank_csv(raw, categorizer=_make_categorizer())

    assert result.skipped_preamble_lines == 3
    assert result.skipped_footer_lines >= 1
    assert result.intra_file_duplicates == 1
    assert result.row_errors == []
    assert len(result.transactions) == 6

    interest = next(t for t in result.transactions if t.direction == "CREDIT")
    assert interest.amount == Decimal("412.50")
    assert interest.category_slug == "salary-income"


def test_parse_phonepe_wallet_with_rupee_symbols():
    raw = (SAMPLE_DIR / "phonepe_upi_sample.csv").read_bytes()
    result = parse_bank_csv(raw, categorizer=_make_categorizer())

    assert result.row_errors == []
    assert len(result.transactions) == 5
    flipkart = next(t for t in result.transactions if t.merchant_name == "Flipkart")
    assert flipkart.direction == "DEBIT"
    assert flipkart.amount == Decimal("1249.00")
    assert flipkart.txn_date == date(2026, 12, 5)
    assert flipkart.category_slug == "shopping"


def test_handles_semicolon_delimiter_parens_and_bad_rows():
    csv_text = (
        "Statement Export\n"
        "Txn Date;Particulars;Amount;Balance\n"
        "01/12/2026;UPI/DR/999000111222/SWIGGY/swiggy@ybl;(450.50);12,000.00\n"
        "02/12/2026;Zomato Dinner;1,250.00 Dr;10,749.50\n"
        "03/12/2026;Salary Credit;Rs. 45,000.00 Cr;55,749.50\n"
        "BADDATE;Corrupt Row;99.00;55,650.50\n"
        "04/12/2026;Cash Tea;50.00;55,600.50\n"
        "04/12/2026;Cash Tea;50.00;55,550.50\n"
        "*** End of Statement ***\n"
    ).encode("cp1252")

    result = parse_bank_csv(csv_text, categorizer=_make_categorizer())
    assert result.delimiter == ";"
    assert result.skipped_preamble_lines == 1
    assert result.skipped_footer_lines == 1
    assert len(result.row_errors) == 1
    assert result.row_errors[0]["line_number"] == 6
    assert len(result.transactions) == 5

    # Two unreferenced Cash Tea rows on the same day survive with distinct occurrence hashes
    teas = [t for t in result.transactions if "Tea" in t.raw_description]
    assert len(teas) == 2
    assert teas[0].dedup_hash != teas[1].dedup_hash

    salary = next(t for t in result.transactions if "Salary" in t.raw_description)
    assert salary.direction == "CREDIT"
    assert salary.amount == Decimal("45000.00")


def test_idempotent_reparse_produces_identical_hashes():
    raw = (SAMPLE_DIR / "phonepe_upi_sample.csv").read_bytes()
    r1 = parse_bank_csv(raw)
    r2 = parse_bank_csv(raw)
    assert [t.dedup_hash for t in r1.transactions] == [t.dedup_hash for t in r2.transactions]


def test_empty_csv_raises():
    with pytest.raises(ValueError):
        parse_bank_csv(b"")
