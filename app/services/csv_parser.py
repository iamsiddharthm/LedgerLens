"""Messy Indian bank & UPI statement CSV parser built with Pandas.

Handles real-world export quirks:
  - UTF-8 BOM, cp1252 / latin-1 encodings
  - Multi-line bank account summary preambles before the real header row
  - Blank separator rows & footer totals ("Closing Balance", "*** End of Statement ***")
  - Comma, semicolon, tab, and pipe delimiters
  - Multiple bank schemas (HDFC, SBI, ICICI, Axis, PhonePe/wallet, generic)
  - Separate Debit/Credit columns OR single Amount + Dr/Cr Type column OR signed amounts
  - Currency symbols (₹, Rs., INR), Indian/Western thousands commas, accounting parens (1,200.00)
  - Indian-first date parsing (DD/MM/YY, DD/MM/YYYY, DD-MMM-YYYY, YYYY-MM-DD, timestamps)
  - Canonical SHA-256 deduplication hash for idempotent re-uploads
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd
from charset_normalizer import from_bytes

from app.services.categorizer import (
    MerchantCategorizer,
    detect_payment_mode,
    extract_merchant_name,
    extract_upi_ref,
)

# Canonical column alias mapping (normalized lowercase stripped tokens)
COLUMN_ALIASES: dict[str, set[str]] = {
    "date": {
        "date", "txn date", "transaction date", "txndate", "trans date",
        "posting date", "tran date", "dated", "txn dt", "payment date",
    },
    "value_date": {"value date", "value dt", "val dt", "val date", "settlement date"},
    "description": {
        "narration", "description", "particulars", "transaction details",
        "details", "remarks", "transaction remarks", "merchant", "merchant name",
        "payee", "beneficiary", "txn description", "narration details",
    },
    "ref": {
        "chq./ref.no.", "chq/ref no", "ref no./cheque no.", "ref no",
        "reference", "reference no", "utr", "upi ref", "upi ref no",
        "transaction id", "txn id", "cheque no", "chq no",
    },
    "debit": {
        "withdrawal amt.", "withdrawal amt", "withdrawal", "withdrawal amount",
        "debit", "debit amt", "debit amount", "dr", "dr amount", "paid out",
        "debit(rs)", "withdrawal (inr)",
    },
    "credit": {
        "deposit amt.", "deposit amt", "deposit", "deposit amount",
        "credit", "credit amt", "credit amount", "cr", "cr amount", "paid in",
        "credit(rs)", "deposit (inr)",
    },
    "amount": {
        "amount", "txn amount", "transaction amount", "amt", "amount (inr)",
        "amount(rs)", "amount (rs.)", "net amount", "value",
    },
    "direction": {
        "type", "cr/dr", "dr/cr", "debit/credit", "txn type", "transaction type",
        "d/c", "indicator", "entry type",
    },
    "balance": {
        "closing balance", "balance", "running balance", "available balance",
        "bal", "balance (inr)", "closing bal",
    },
}

_HEADER_KEYWORDS = set().union(*COLUMN_ALIASES.values())
_FOOTER_MARKERS = (
    "*** end of statement",
    "end of statement",
    "closing balance",
    "opening balance",
    "statement summary",
    "generated on",
    "this is a computer generated",
    "page ",
    "disclaimer",
)
_CURRENCY_RE = re.compile(r"(?:₹|rs\.?|inr|\$|\s)", re.I)
_TRAILING_DRCR_RE = re.compile(r"^(.*?)\s*(dr|cr|debit|credit)\.?$", re.I)


@dataclass
class ParsedTransaction:
    line_number: int
    txn_date: date
    value_date: date | None
    raw_description: str
    merchant_name: str
    upi_ref: str | None
    payment_mode: str
    direction: str
    amount: Decimal
    running_balance: Decimal | None
    dedup_hash: str
    category_id: int | None = None
    category_slug: str = "uncategorized"
    category_name: str = "Uncategorized"
    category_source: str = "FALLBACK"

    def to_preview_dict(self) -> dict[str, Any]:
        return {
            "line_number": self.line_number,
            "txn_date": self.txn_date.isoformat(),
            "value_date": self.value_date.isoformat() if self.value_date else None,
            "raw_description": self.raw_description,
            "merchant_name": self.merchant_name,
            "upi_ref": self.upi_ref,
            "payment_mode": self.payment_mode,
            "direction": self.direction,
            "amount": float(self.amount),
            "running_balance": float(self.running_balance) if self.running_balance is not None else None,
            "category_id": self.category_id,
            "category_slug": self.category_slug,
            "category_name": self.category_name,
            "category_source": self.category_source,
            "dedup_hash": self.dedup_hash,
        }


@dataclass
class ParseResult:
    bank_format: str
    encoding: str
    delimiter: str
    header_row_index: int
    skipped_preamble_lines: int
    skipped_footer_lines: int
    column_mapping: dict[str, str]
    total_data_rows: int
    transactions: list[ParsedTransaction] = field(default_factory=list)
    intra_file_duplicates: int = 0
    row_errors: list[dict[str, Any]] = field(default_factory=list)


def decode_csv_bytes(raw_bytes: bytes) -> tuple[str, str]:
    """Decode CSV bytes safely across UTF-8 BOM, UTF-8, Windows-1252, and Latin-1."""
    if not raw_bytes:
        raise ValueError("Uploaded file is empty.")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return raw_bytes.decode("utf-8-sig"), "utf-8-sig"
    for enc in ("utf-8", "cp1252"):
        try:
            return raw_bytes.decode(enc), enc
        except UnicodeDecodeError:
            continue
    match = from_bytes(raw_bytes).best()
    if match is not None:
        return str(match), match.encoding
    return raw_bytes.decode("latin-1", errors="replace"), "latin-1"


def _normalize_header(col: str) -> str:
    col = str(col).strip().lower()
    col = re.sub(r"\s+", " ", col)
    return col.strip("\"' ")


def _detect_delimiter(lines: list[str]) -> str:
    sample = "\n".join(line for line in lines[:30] if line.strip())
    if not sample:
        return ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        counts = {d: sum(line.count(d) for line in lines[:30]) for d in (",", ";", "\t", "|")}
        return max(counts, key=counts.get)


def _find_header_row(lines: list[str], delimiter: str) -> int:
    best_idx = 0
    best_score = -1
    scan_limit = min(len(lines), 30)

    for idx in range(scan_limit):
        line = lines[idx].strip()
        if not line:
            continue
        try:
            cells = next(csv.reader([line], delimiter=delimiter))
        except Exception:
            continue
        if len(cells) < 3:
            continue
        norm_cells = [_normalize_header(c) for c in cells]
        hits = sum(1 for c in norm_cells if c in _HEADER_KEYWORDS)
        partial_hits = sum(
            1 for c in norm_cells
            if any(tok in c for tok in ("date", "narrat", "desc", "particular", "debit", "credit", "withdraw", "deposit", "amount", "bal"))
        )
        score = hits * 3 + partial_hits
        if score > best_score:
            best_score = score
            best_idx = idx

    if best_score < 4:
        raise ValueError(
            "Could not detect a valid transaction header row. Expected columns like "
            "Date, Narration/Description, and Debit/Credit or Amount."
        )
    return best_idx


def _map_columns(headers: list[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    used: set[str] = set()

    # Pass 1: exact alias matches
    for col in headers:
        norm = _normalize_header(col)
        for canonical, aliases in COLUMN_ALIASES.items():
            if canonical in mapping or col in used:
                continue
            if norm in aliases:
                mapping[canonical] = col
                used.add(col)

    # Pass 2: fuzzy substring fallback for slightly renamed exports
    fuzzy_rules = [
        ("value_date", ("value dt", "value date", "val dt")),
        ("date", ("txn date", "trans date", "date")),
        ("description", ("narration", "particular", "description", "remark", "merchant", "detail")),
        ("ref", ("ref", "utr", "cheque", "chq", "txn id", "transaction id")),
        ("debit", ("withdraw", "debit", "paid out")),
        ("credit", ("deposit", "credit", "paid in")),
        ("direction", ("cr/dr", "dr/cr", "debit/credit", "type")),
        ("amount", ("amount", "amt")),
        ("balance", ("balance", "bal")),
    ]
    for canonical, needles in fuzzy_rules:
        if canonical in mapping:
            continue
        for col in headers:
            if col in used:
                continue
            norm = _normalize_header(col)
            if any(n in norm for n in needles):
                # Avoid mapping "value date" to "date" or "balance" to "amount"
                if canonical == "date" and "value" in norm:
                    continue
                if canonical == "amount" and ("balance" in norm or "bal" in norm):
                    continue
                mapping[canonical] = col
                used.add(col)
                break

    if "date" not in mapping:
        raise ValueError("Missing required Date column in CSV.")
    if "description" not in mapping:
        raise ValueError("Missing required Narration / Description / Merchant column in CSV.")
    if not (("debit" in mapping or "credit" in mapping) or "amount" in mapping):
        raise ValueError("Missing amount columns (need Debit/Credit columns or an Amount column).")
    return mapping


def _detect_bank_format(preamble: str, mapping: dict[str, str], headers: list[str]) -> str:
    upper = preamble.upper()
    norm_headers = " ".join(_normalize_header(h) for h in headers)
    if "HDFC" in upper or "withdrawal amt." in norm_headers:
        return "HDFC / Classic Bank CSV"
    if "SBI" in upper or "ref no./cheque no." in norm_headers:
        return "SBI Statement CSV"
    if "ICICI" in upper:
        return "ICICI Statement CSV"
    if "AXIS" in upper:
        return "Axis Bank CSV"
    if "PHONEPE" in upper or ("transaction id" in norm_headers and "merchant" in norm_headers):
        return "UPI / Wallet Export CSV"
    if "debit" in mapping and "credit" in mapping:
        return "Split Debit/Credit CSV"
    return "Generic Single-Amount CSV"


def _parse_money(value: Any) -> tuple[Decimal | None, str | None]:
    """Parse messy currency strings into (Decimal | None, optional 'DR'|'CR' hint)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None, None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "-", "--", "na", "n/a", "null"}:
        return None, None

    dir_hint: str | None = None
    # Check trailing DR/CR indicator e.g. "1,250.00 Dr"
    trail = _TRAILING_DRCR_RE.match(text)
    if trail:
        text = trail.group(1).strip()
        dir_hint = "DEBIT" if trail.group(2).lower().startswith("d") else "CREDIT"

    # Accounting parentheses denote negative/debit
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1]

    text = _CURRENCY_RE.sub("", text)
    if text.startswith("+"):
        text = text[1:]
    elif text.startswith("-"):
        negative = True
        text = text[1:]

    text = text.replace(",", "").strip()
    if not text:
        return None, dir_hint
    try:
        dec = Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError(f"Unparseable amount: '{value}'")

    if negative:
        dec = -dec
    return dec, dir_hint


def _parse_date(value: Any) -> date:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        raise ValueError("Missing transaction date.")
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat"}:
        raise ValueError("Blank transaction date.")

    # ISO format should NOT use dayfirst=True so YYYY-MM-DD stays unambiguous
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        ts = pd.to_datetime(text, format="mixed", dayfirst=False, errors="coerce")
    else:
        ts = pd.to_datetime(text, format="mixed", dayfirst=True, errors="coerce")

    if pd.isna(ts):
        raise ValueError(f"Unparseable date: '{value}'")
    return ts.date()


def _is_footer_or_junk(row_values: list[str]) -> bool:
    joined = " ".join(v.strip().lower() for v in row_values if v.strip())
    if not joined:
        return True
    first = next((v.strip().lower() for v in row_values if v.strip()), "")
    if first in {"total", "totals", "grand total", "sub total", "subtotal"}:
        return True
    return any(marker in joined for marker in _FOOTER_MARKERS)


def compute_dedup_hash(
    txn_date: date,
    direction: str,
    amount: Decimal,
    upi_ref: str | None,
    normalized_desc: str,
    occurrence_index: int = 0,
) -> str:
    """Create canonical SHA-256 fingerprint for idempotent CSV imports.

    - When a unique UPI/UTR reference exists, hash on (date, dir, amt, ref) so
      exact duplicate rows inside or across bank exports collapse reliably.
    - When no ref exists, include occurrence_index within the statement so two
      legitimate identical unreferenced payments on the same day both survive,
      while re-uploading the exact same file remains idempotent.
    """
    if upi_ref:
        payload = f"REF|{txn_date.isoformat()}|{direction}|{amount:.2f}|{upi_ref.upper()}"
    else:
        desc_norm = re.sub(r"\s+", " ", normalized_desc.strip().lower())
        payload = f"NOREF|{txn_date.isoformat()}|{direction}|{amount:.2f}|{desc_norm}|{occurrence_index}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parse_bank_csv(
    raw_bytes: bytes,
    categorizer: MerchantCategorizer | None = None,
) -> ParseResult:
    """Parse messy bank/UPI CSV bytes into validated, categorized transaction records."""
    text, encoding = decode_csv_bytes(raw_bytes)
    lines = text.splitlines()
    if not lines:
        raise ValueError("Uploaded CSV contains no lines.")

    delimiter = _detect_delimiter(lines)
    header_idx = _find_header_row(lines, delimiter)
    preamble_text = "\n".join(lines[:header_idx])

    # Load from detected header row onward using Pandas; keep all columns as raw strings first
    csv_body = "\n".join(lines[header_idx:])
    df = pd.read_csv(
        io.StringIO(csv_body),
        sep=delimiter,
        dtype=str,
        keep_default_na=False,
        on_bad_lines="warn",
        engine="python",
    )
    # Drop completely empty spacer columns (common in trailing-comma bank exports)
    df = df.loc[:, [c for c in df.columns if not (str(c).startswith("Unnamed:") and (df[c].str.strip() == "").all())]]
    df.columns = [str(c).strip() for c in df.columns]

    mapping = _map_columns(list(df.columns))
    bank_format = _detect_bank_format(preamble_text, mapping, list(df.columns))

    transactions: list[ParsedTransaction] = []
    row_errors: list[dict[str, Any]] = []
    skipped_footer = 0
    intra_dups = 0
    seen_hashes: set[str] = set()
    noref_counter: dict[tuple[str, str, str, str], int] = defaultdict(int)

    total_data_rows = 0
    for idx, row in df.iterrows():
        line_num = header_idx + 2 + int(idx)  # 1-indexed file line number
        raw_vals = [str(v) for v in row.tolist()]

        if _is_footer_or_junk(raw_vals):
            if any(v.strip() for v in raw_vals):
                skipped_footer += 1
            continue

        total_data_rows += 1
        try:
            txn_date = _parse_date(row[mapping["date"]])
            value_date = None
            if "value_date" in mapping and str(row[mapping["value_date"]]).strip():
                try:
                    value_date = _parse_date(row[mapping["value_date"]])
                except ValueError:
                    value_date = None

            raw_desc = re.sub(r"\s+", " ", str(row[mapping["description"]]).strip())
            if not raw_desc:
                raise ValueError("Missing transaction description.")

            # Determine direction and positive amount
            direction: str | None = None
            amount: Decimal | None = None

            if "debit" in mapping or "credit" in mapping:
                dr_val, _ = _parse_money(row[mapping["debit"]]) if "debit" in mapping else (None, None)
                cr_val, _ = _parse_money(row[mapping["credit"]]) if "credit" in mapping else (None, None)
                if dr_val is not None and abs(dr_val) > 0:
                    direction = "DEBIT"
                    amount = abs(dr_val)
                elif cr_val is not None and abs(cr_val) > 0:
                    direction = "CREDIT"
                    amount = abs(cr_val)
                else:
                    raise ValueError("Both Debit and Credit are empty or zero.")
            else:
                parsed_amt, amt_hint = _parse_money(row[mapping["amount"]])
                if parsed_amt is None or parsed_amt == 0:
                    raise ValueError("Amount is empty or zero.")

                type_hint: str | None = None
                if "direction" in mapping:
                    raw_dir = str(row[mapping["direction"]]).strip().upper()
                    if raw_dir in {"DR", "DEBIT", "D", "WITHDRAWAL", "PAID", "DEBITED", "OUT"}:
                        type_hint = "DEBIT"
                    elif raw_dir in {"CR", "CREDIT", "C", "DEPOSIT", "RECEIVED", "CREDITED", "IN"}:
                        type_hint = "CREDIT"

                if type_hint:
                    direction = type_hint
                    amount = abs(parsed_amt)
                elif amt_hint:
                    direction = amt_hint
                    amount = abs(parsed_amt)
                elif parsed_amt < 0:
                    direction = "DEBIT"
                    amount = abs(parsed_amt)
                else:
                    # Positive unsigned single-amount rows default to DEBIT unless credit keyword found
                    direction = "CREDIT" if re.search(r"\b(?:salary|credit|refund|cashback|interest credit)\b", raw_desc, re.I) else "DEBIT"
                    amount = parsed_amt

            running_bal = None
            if "balance" in mapping:
                try:
                    bal_val, _ = _parse_money(row[mapping["balance"]])
                    running_bal = bal_val
                except ValueError:
                    running_bal = None

            explicit_ref = row[mapping["ref"]] if "ref" in mapping else None
            upi_ref = extract_upi_ref(raw_desc, explicit_ref)
            merchant_name = extract_merchant_name(raw_desc)
            payment_mode = detect_payment_mode(raw_desc)

            # Compute dedup hash (track occurrence count when no UTR/ref is present)
            if upi_ref:
                occ = 0
            else:
                key = (txn_date.isoformat(), direction, f"{amount:.2f}", raw_desc.lower())
                occ = noref_counter[key]
                noref_counter[key] += 1

            dedup_hash = compute_dedup_hash(txn_date, direction, amount, upi_ref, raw_desc, occ)
            if dedup_hash in seen_hashes:
                intra_dups += 1
                continue
            seen_hashes.add(dedup_hash)

            txn = ParsedTransaction(
                line_number=line_num,
                txn_date=txn_date,
                value_date=value_date,
                raw_description=raw_desc[:500],
                merchant_name=merchant_name[:160],
                upi_ref=upi_ref,
                payment_mode=payment_mode,
                direction=direction,
                amount=amount,
                running_balance=running_bal,
                dedup_hash=dedup_hash,
            )
            if categorizer is not None:
                cat = categorizer.categorize(txn.raw_description, txn.merchant_name, txn.direction)
                txn.category_id = cat.category_id
                txn.category_slug = cat.category_slug
                txn.category_name = cat.category_name
                txn.category_source = cat.source

            transactions.append(txn)

        except Exception as exc:
            row_errors.append({
                "line_number": line_num,
                "reason": str(exc),
                "preview": " | ".join(v.strip() for v in raw_vals[:4] if v.strip())[:140],
            })

    return ParseResult(
        bank_format=bank_format,
        encoding=encoding,
        delimiter=delimiter,
        header_row_index=header_idx + 1,
        skipped_preamble_lines=header_idx,
        skipped_footer_lines=skipped_footer,
        column_mapping=mapping,
        total_data_rows=total_data_rows,
        transactions=transactions,
        intra_file_duplicates=intra_dups,
        row_errors=row_errors,
    )
