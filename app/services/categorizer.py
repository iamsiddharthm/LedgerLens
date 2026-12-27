"""Merchant name cleaning, UPI narration parsing, and DB-driven categorization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Common noise words stripped from bank narrations when extracting a clean merchant label
_UPI_PREFIX_RE = re.compile(r"^(?:UPI|IMPS|NEFT|RTGS|ACH|ECS|SI|POS|ECOM|MB|IB)\b[\s/\-:]*", re.I)
_BANK_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b", re.I)
_BANK_CODE_TOKENS = {
    "HDFC", "ICIC", "ICICI", "SBIN", "SBI", "AXIS", "UTIB", "YESB", "KKBK",
    "CNRB", "BARB", "PUNB", "INDB", "IDFB", "MAHB", "UBIN", "IOBA", "AIRP",
    "PAYTM", "DR", "CR", "P2M", "P2A", "P2P", "UPI", "POS", "ECOM", "NEFT",
    "IMPS", "ACH", "ECS", "AUTOPAY", "TRANSFER", "TO", "FROM", "PAYMENT",
    "PAID", "VIA", "RET", "MANDATE", "REF", "RETRY", "D", "WDL",
}
_TRAILING_NOISE_RE = re.compile(
    r"\b(?:PVT\.?\s*LTD\.?|PRIVATE\s+LIMITED|LIMITED|LTD\.?|INDIA|IN|ONLINE|"
    r"BANGALORE|BENGALURU|MUMBAI|DELHI|HYDERABAD|CHENNAI|PUNE|KORAMANGALA|"
    r"INDIRANAGAR|COM|BILL|ORDER\s*\d*|REFUND)\b",
    re.I,
)
_CARD_MASK_RE = re.compile(r"\b\d{4}[X*]{4,10}\d{2,4}\b", re.I)
_UTR_RE = re.compile(r"\b(\d{12})\b")
_VPA_RE = re.compile(r"([a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+)")
_LONG_NUM_RE = re.compile(r"\b\d{7,}\b")

_KNOWN_MERCHANT_CANONICAL: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bnetflix\b", re.I), "Netflix"),
    (re.compile(r"\bspotify\b", re.I), "Spotify"),
    (re.compile(r"\byoutube\s+premium\b", re.I), "YouTube Premium"),
    (re.compile(r"\b(?:jio\s*)?hotstar\b", re.I), "JioHotstar"),
    (re.compile(r"\bamazon\s+prime|prime\s+video\b", re.I), "Amazon Prime"),
    (re.compile(r"\bswiggy\s+instamart\b", re.I), "Swiggy Instamart"),
    (re.compile(r"\bswiggy\b", re.I), "Swiggy"),
    (re.compile(r"\bzomato\b", re.I), "Zomato"),
    (re.compile(r"\bzepto\b", re.I), "Zepto"),
    (re.compile(r"\bblinkit\b", re.I), "Blinkit"),
    (re.compile(r"\bbigbasket\b", re.I), "BigBasket"),
    (re.compile(r"\bdmart(?:\s+ready)?\b", re.I), "DMart Ready"),
    (re.compile(r"\bchai\s+point\b", re.I), "Chai Point"),
    (re.compile(r"\bthird\s+wave(?:\s+coffee)?\b", re.I), "Third Wave Coffee"),
    (re.compile(r"\bblue\s+tokai(?:\s+coffee)?\b", re.I), "Blue Tokai Coffee"),
    (re.compile(r"\budupi\s+grand(?:\s+cafe)?\b", re.I), "Udupi Grand Cafe"),
    (re.compile(r"\bbmtc\s+bus\s+pass\b", re.I), "BMTC Bus Pass"),
    (re.compile(r"\bbmrcl(?:\s+metro)?\b|\bmetro\s+smart\s+card\b", re.I), "BMRCL Metro"),
    (re.compile(r"\buber\b", re.I), "Uber"),
    (re.compile(r"\brapido\b", re.I), "Rapido"),
    (re.compile(r"\bnamma\s+yatri\b", re.I), "Namma Yatri"),
    (re.compile(r"\bolacabs|\bola\s+cabs\b", re.I), "Ola Cabs"),
    (re.compile(r"\bindigo\b", re.I), "IndiGo Airlines"),
    (re.compile(r"\bjio\s*fiber\b", re.I), "JioFiber Broadband"),
    (re.compile(r"\bbescom\b", re.I), "BESCOM Electricity"),
    (re.compile(r"\bcult[\s.]?fit\b", re.I), "Cult.fit"),
    (re.compile(r"\bmyntra\b", re.I), "Myntra"),
    (re.compile(r"\bflipkart\b", re.I), "Flipkart"),
    (re.compile(r"\bamazon\b", re.I), "Amazon"),
    (re.compile(r"\bcroma\b", re.I), "Croma Electronics"),
    (re.compile(r"\bdecathlon\b", re.I), "Decathlon"),
    (re.compile(r"\bapollo\s+pharmacy\b", re.I), "Apollo Pharmacy"),
    (re.compile(r"\budemy\b", re.I), "Udemy"),
    (re.compile(r"\bcoursera\b", re.I), "Coursera"),
    (re.compile(r"\binterest\s+credit\b", re.I), "Bank Interest"),
    (re.compile(r"\bcashback\b", re.I), "Cashback Reward"),
    (re.compile(r"\bsalary|payroll\b", re.I), "Salary Credit"),
    (re.compile(r"\batm\s+(?:wdl|withdrawal)\b", re.I), "ATM Withdrawal"),
]

# Built-in fallback rules when running unit tests without a DB connection
DEFAULT_FALLBACK_RULES: list[dict[str, Any]] = [
    {"category_slug": "salary-income", "pattern": "salary", "match_type": "keyword", "priority": 15},
    {"category_slug": "salary-income", "pattern": "stipend", "match_type": "keyword", "priority": 15},
    {"category_slug": "salary-income", "pattern": "interest credit", "match_type": "keyword", "priority": 20},
    {"category_slug": "salary-income", "pattern": "cashback", "match_type": "keyword", "priority": 25},
    {"category_slug": "salary-income", "pattern": "refund", "match_type": "keyword", "priority": 25},
    {"category_slug": "rent-housing", "pattern": "pg rent", "match_type": "keyword", "priority": 15},
    {"category_slug": "rent-housing", "pattern": "house rent", "match_type": "keyword", "priority": 15},
    {"category_slug": "rent-housing", "pattern": r"\brent\b", "match_type": "regex", "priority": 45},
    {"category_slug": "subscriptions", "pattern": "netflix", "match_type": "keyword", "priority": 20},
    {"category_slug": "subscriptions", "pattern": "spotify", "match_type": "keyword", "priority": 20},
    {"category_slug": "subscriptions", "pattern": "youtube premium", "match_type": "keyword", "priority": 20},
    {"category_slug": "subscriptions", "pattern": "hotstar", "match_type": "keyword", "priority": 20},
    {"category_slug": "subscriptions", "pattern": "cult.fit", "match_type": "keyword", "priority": 22},
    {"category_slug": "subscriptions", "pattern": "cultfit", "match_type": "keyword", "priority": 22},
    {"category_slug": "transport", "pattern": "bus pass", "match_type": "keyword", "priority": 15},
    {"category_slug": "transport", "pattern": "bmtc", "match_type": "keyword", "priority": 20},
    {"category_slug": "transport", "pattern": "metro", "match_type": "keyword", "priority": 25},
    {"category_slug": "transport", "pattern": "uber", "match_type": "keyword", "priority": 30},
    {"category_slug": "transport", "pattern": "rapido", "match_type": "keyword", "priority": 30},
    {"category_slug": "transport", "pattern": "namma yatri", "match_type": "keyword", "priority": 30},
    {"category_slug": "transport", "pattern": "indigo", "match_type": "keyword", "priority": 35},
    {"category_slug": "groceries", "pattern": "zepto", "match_type": "keyword", "priority": 22},
    {"category_slug": "groceries", "pattern": "blinkit", "match_type": "keyword", "priority": 22},
    {"category_slug": "groceries", "pattern": "instamart", "match_type": "keyword", "priority": 22},
    {"category_slug": "groceries", "pattern": "dmart", "match_type": "keyword", "priority": 25},
    {"category_slug": "food-dining", "pattern": "swiggy", "match_type": "keyword", "priority": 30},
    {"category_slug": "food-dining", "pattern": "zomato", "match_type": "keyword", "priority": 30},
    {"category_slug": "food-dining", "pattern": "chai", "match_type": "keyword", "priority": 55},
    {"category_slug": "food-dining", "pattern": "coffee", "match_type": "keyword", "priority": 50},
    {"category_slug": "food-dining", "pattern": "cafe", "match_type": "keyword", "priority": 50},
    {"category_slug": "utilities", "pattern": "jio fiber", "match_type": "keyword", "priority": 20},
    {"category_slug": "utilities", "pattern": "jiofiber", "match_type": "keyword", "priority": 20},
    {"category_slug": "utilities", "pattern": "bescom", "match_type": "keyword", "priority": 20},
    {"category_slug": "utilities", "pattern": "electricity", "match_type": "keyword", "priority": 30},
    {"category_slug": "health-fitness", "pattern": "apollo pharmacy", "match_type": "keyword", "priority": 22},
    {"category_slug": "education", "pattern": "udemy", "match_type": "keyword", "priority": 22},
    {"category_slug": "shopping", "pattern": "amazon", "match_type": "keyword", "priority": 45},
    {"category_slug": "shopping", "pattern": "flipkart", "match_type": "keyword", "priority": 35},
    {"category_slug": "shopping", "pattern": "myntra", "match_type": "keyword", "priority": 30},
    {"category_slug": "shopping", "pattern": "croma", "match_type": "keyword", "priority": 30},
    {"category_slug": "shopping", "pattern": "decathlon", "match_type": "keyword", "priority": 30},
    {"category_slug": "transfers-misc", "pattern": "atm wdl", "match_type": "keyword", "priority": 30},
]


@dataclass(frozen=True)
class CategorizationResult:
    category_id: int | None
    category_slug: str
    category_name: str
    source: str  # 'RULE' | 'FALLBACK'


def detect_payment_mode(raw_desc: str) -> str:
    upper = raw_desc.upper()
    if "UPI" in upper or "@" in raw_desc:
        return "UPI"
    if any(tok in upper for tok in ("ACH ", "ECS ", "AUTO-DEBIT", "AUTOPAY", "SI ", "MANDATE")):
        return "AUTO_DEBIT"
    if "IMPS" in upper:
        return "IMPS"
    if "NEFT" in upper or "RTGS" in upper:
        return "NEFT"
    if "ATM WDL" in upper or "ATM WITHDRAWAL" in upper or "CASH WDL" in upper:
        return "ATM"
    if any(tok in upper for tok in ("POS ", "ECOM", "DEBIT CARD", "CREDIT CARD")):
        return "CARD"
    if "CASH" in upper:
        return "CASH"
    return "OTHER"


def extract_upi_ref(raw_desc: str, explicit_ref: str | None = None) -> str | None:
    if explicit_ref:
        cleaned = str(explicit_ref).strip()
        if cleaned and cleaned.lower() not in {"nan", "none", "-", "na", "n/a"}:
            return cleaned[:64]
    match = _UTR_RE.search(raw_desc)
    return match.group(1) if match else None


def extract_vpa(raw_desc: str) -> str | None:
    match = _VPA_RE.search(raw_desc)
    return match.group(1).lower() if match else None


def _smart_title(text: str) -> str:
    acronyms = {"PG", "BMTC", "BMRCL", "BESCOM", "ATM", "HPCL", "IRCTC", "SBI", "HDFC", "ICICI", "ACT", "DTC"}
    words = []
    for w in text.split():
        if w.upper() in acronyms:
            words.append(w.upper())
        elif len(w) <= 2 and w.isupper():
            words.append(w)
        else:
            words.append(w.capitalize())
    return " ".join(words)


def extract_merchant_name(raw_desc: str) -> str:
    """Turn messy UPI/NEFT/POS narrations into a consistent, human-readable merchant name.

    Consistent merchant normalization is critical for accurate SQL LAG()-based
    subscription detection across varying monthly UPI reference numbers.
    """
    raw = (raw_desc or "").strip()
    if not raw:
        return "Unknown Merchant"

    # 1. Check canonical brand patterns first so Netflix/Swiggy/PG always group cleanly
    for pattern, canonical in _KNOWN_MERCHANT_CANONICAL:
        if pattern.search(raw):
            return canonical

    # 2. Split slash/dash delimited bank narrations (common in HDFC/ICICI/SBI UPI strings)
    working = _CARD_MASK_RE.sub(" ", raw)
    working = _BANK_IFSC_RE.sub(" ", working)
    if "/" in working or working.upper().startswith(("UPI-", "ACH ", "NEFT ", "IMPS-")):
        parts = [p.strip() for p in re.split(r"[/|]+|(?<=[A-Z0-9])-(?=[A-Z0-9])", working) if p.strip()]
        candidates: list[str] = []
        for part in parts:
            if "@" in part:
                continue
            part_clean = re.sub(r"[^A-Za-z0-9&\s.]", " ", part)
            part_clean = _LONG_NUM_RE.sub(" ", part_clean)
            tokens = [t for t in part_clean.split() if t.upper() not in _BANK_CODE_TOKENS and not t.isdigit()]
            if tokens:
                text = " ".join(tokens)
                text = _TRAILING_NOISE_RE.sub(" ", text)
                text = re.sub(r"\s+", " ", text).strip(" .-&")
                if len(text) >= 3:
                    candidates.append(text)
        if candidates:
            # Prefer longest informative merchant segment early in the narration
            best = candidates[0] if len(candidates[0]) >= 4 else max(candidates[:3], key=len)
            return _smart_title(best)[:120]

    # 3. Generic cleanup fallback
    cleaned = _UPI_PREFIX_RE.sub("", working)
    cleaned = _VPA_RE.sub(" ", cleaned)
    cleaned = _LONG_NUM_RE.sub(" ", cleaned)
    cleaned = _TRAILING_NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^A-Za-z0-9&\s.]", " ", cleaned)
    tokens = [t for t in cleaned.split() if t.upper() not in _BANK_CODE_TOKENS]
    cleaned = " ".join(tokens).strip(" .-&")
    if not cleaned:
        return "Unknown Merchant"
    return _smart_title(cleaned)[:120]


class MerchantCategorizer:
    """Evaluates prioritized category rules against raw narration, merchant, and VPA."""

    def __init__(self, rules: list[dict[str, Any]], categories_by_id: dict[int, dict[str, Any]] | None = None):
        self._compiled: list[tuple[dict[str, Any], re.Pattern[str] | None]] = []
        sorted_rules = sorted(
            (r for r in rules if r.get("is_active", 1)),
            key=lambda r: (int(r.get("priority", 100)), int(r.get("id", 0))),
        )
        for rule in sorted_rules:
            mtype = rule.get("match_type", "keyword")
            pat = str(rule.get("pattern", "")).strip()
            if not pat:
                continue
            compiled = None
            if mtype == "regex":
                try:
                    compiled = re.compile(pat, re.I)
                except re.error:
                    continue
            self._compiled.append((rule, compiled))

        self._categories_by_id = categories_by_id or {}
        self._categories_by_slug = {
            c["slug"]: c for c in self._categories_by_id.values() if "slug" in c
        }

    def categorize(self, raw_desc: str, merchant_name: str, direction: str = "DEBIT") -> CategorizationResult:
        haystack = f"{merchant_name} {raw_desc}".lower()
        vpa = extract_vpa(raw_desc) or ""

        for rule, compiled in self._compiled:
            slug = rule.get("category_slug", "")
            if direction == "DEBIT" and slug == "salary-income":
                # Don't accidentally label a debit containing "refund"/"salary" as Income
                continue
            mtype = rule.get("match_type", "keyword")
            pat = str(rule["pattern"]).lower()
            matched = False
            if mtype == "keyword":
                matched = pat in haystack
            elif mtype == "regex" and compiled is not None:
                matched = bool(compiled.search(f"{merchant_name} {raw_desc}"))
            elif mtype == "vpa_prefix":
                matched = vpa.startswith(pat)

            if matched:
                cat_id = rule.get("category_id")
                cat_info = self._categories_by_id.get(cat_id, {}) if cat_id else self._categories_by_slug.get(slug, {})
                return CategorizationResult(
                    category_id=cat_id or cat_info.get("id"),
                    category_slug=cat_info.get("slug", slug or "uncategorized"),
                    category_name=cat_info.get("name", slug.replace("-", " ").title() or "Uncategorized"),
                    source="RULE",
                )

        # Fallback: Credits default to Salary & Income if uncategorized, debits to Uncategorized
        fallback_slug = "salary-income" if direction == "CREDIT" else "uncategorized"
        fb = self._categories_by_slug.get(fallback_slug, {})
        return CategorizationResult(
            category_id=fb.get("id"),
            category_slug=fb.get("slug", fallback_slug),
            category_name=fb.get("name", "Salary & Income" if direction == "CREDIT" else "Uncategorized"),
            source="FALLBACK",
        )
