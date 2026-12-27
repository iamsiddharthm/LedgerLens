"""Pydantic v2 schemas for API requests and responses."""

from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

Direction = Literal["DEBIT", "CREDIT"]
PaymentMode = Literal["UPI", "CARD", "NEFT", "IMPS", "ATM", "AUTO_DEBIT", "CASH", "OTHER"]
MatchType = Literal["keyword", "regex", "vpa_prefix"]
SubStatus = Literal["ACTIVE", "CONFIRMED", "DISMISSED", "MISSED"]


class TransactionCreate(BaseModel):
    txn_date: date
    raw_description: str = Field(..., min_length=1, max_length=500)
    merchant_name: Optional[str] = Field(None, max_length=160)
    amount: float = Field(..., gt=0)
    direction: Direction = "DEBIT"
    payment_mode: PaymentMode = "UPI"
    upi_ref: Optional[str] = Field(None, max_length=64)
    category_id: Optional[int] = None
    notes: Optional[str] = Field(None, max_length=255)


class TransactionUpdate(BaseModel):
    category_id: Optional[int] = None
    merchant_name: Optional[str] = Field(None, min_length=1, max_length=160)
    notes: Optional[str] = Field(None, max_length=255)
    create_rule: bool = False
    rule_pattern: Optional[str] = Field(None, max_length=128)


class CategoryUpdate(BaseModel):
    monthly_budget: float = Field(..., ge=0)
    color_hex: Optional[str] = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")


class CategoryCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=64)
    color_hex: str = Field("#0F766E", pattern=r"^#[0-9A-Fa-f]{6}$")
    monthly_budget: float = Field(0.0, ge=0)
    is_essential: bool = False


class RuleCreate(BaseModel):
    category_id: int
    pattern: str = Field(..., min_length=2, max_length=128)
    match_type: MatchType = "keyword"
    priority: int = Field(30, ge=1, le=999)


class SubscriptionStatusUpdate(BaseModel):
    status: SubStatus


class AnomalyDismissRequest(BaseModel):
    reason: Optional[str] = Field(None, max_length=120)


class ExplainRequest(BaseModel):
    query_id: Literal[
        "monthly_summary",
        "category_breakdown",
        "daily_burn",
        "top_merchants",
        "recurring_candidates",
        "category_spikes",
        "merchant_surges",
        "duplicate_debits",
    ]
    month: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}$")
