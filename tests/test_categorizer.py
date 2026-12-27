"""Unit tests for merchant normalization, payment mode detection, and rule categorization."""

from __future__ import annotations

from app.services.categorizer import (
    DEFAULT_FALLBACK_RULES,
    MerchantCategorizer,
    detect_payment_mode,
    extract_merchant_name,
    extract_upi_ref,
)


def test_extract_merchant_from_messy_upi_strings():
    assert extract_merchant_name("UPI/DR/431298765432/SWIGGY/YESB/swiggy.pay@yesbank/Order") == "Swiggy"
    assert extract_merchant_name("UPI-NETFLIX COM-netflix.bd@icici-ICIC0000104-432112345678-AutoPay") == "Netflix"
    assert extract_merchant_name("ACH D- JIO FIBER BROADBAND-90876543") == "JioFiber Broadband"
    assert extract_merchant_name("POS 4111XXXXXXXX1234 CROMA ELECTRONICS, KORAMANGALA") == "Croma Electronics"
    assert extract_merchant_name("UPI/DR/431501234567/SHARMA PG RENT/SBIN/sharmapg@okaxis/Oct rent") == "Sharma PG Rent"


def test_payment_mode_detection():
    assert detect_payment_mode("UPI/DR/4312/ZOMATO/zomato@hdfcbank") == "UPI"
    assert detect_payment_mode("ACH D- JIO FIBER BROADBAND-90876543") == "AUTO_DEBIT"
    assert detect_payment_mode("NEFT CR-HDFC0000240-ACME SALARY") == "NEFT"
    assert detect_payment_mode("POS 4111XXXXXXXX1234 DMART READY") == "CARD"
    assert detect_payment_mode("ATM WDL-SBI KORAMANGALA") == "ATM"


def test_extract_upi_ref():
    assert extract_upi_ref("UPI/DR/431298765432/SWIGGY/ybl") == "431298765432"
    assert extract_upi_ref("Swiggy", explicit_ref="TXN99881") == "TXN99881"
    assert extract_upi_ref("Cash payment", explicit_ref="-") is None


def test_rule_priority_and_direction_guard():
    cat = MerchantCategorizer(DEFAULT_FALLBACK_RULES)

    # Specific "bus pass" / "bmtc" -> transport
    assert cat.categorize("UPI/DR/123/BMTC BUS PASS", "BMTC Bus Pass", "DEBIT").category_slug == "transport"
    # "pg rent" -> rent-housing
    assert cat.categorize("UPI/DR/123/SHARMA PG RENT", "Sharma PG Rent", "DEBIT").category_slug == "rent-housing"
    # "swiggy instamart" -> groceries (priority 22 beats swiggy food priority 30!)
    assert cat.categorize("UPI/DR/123/SWIGGY INSTAMART", "Swiggy Instamart", "DEBIT").category_slug == "groceries"
    # Debit containing "refund" must NOT become salary-income
    assert cat.categorize("MYNTRA REFUND CHARGEBACK", "Myntra", "DEBIT").category_slug == "shopping"
    # Unmatched credit falls back to salary-income; debit falls back to uncategorized
    assert cat.categorize("NEFT FROM FRIEND", "Friend", "CREDIT").category_slug == "salary-income"
    assert cat.categorize("ROHIT STATIONERY MART", "Rohit Stationery Mart", "DEBIT").category_slug == "uncategorized"
