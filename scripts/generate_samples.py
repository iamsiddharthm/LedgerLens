"""Generate realistic, intentionally messy Indian bank & UPI CSV exports.

Creates three distinct statement formats under sample_data/:
  1. hdfc_upi_messy_sample.csv  - BOM, preamble metadata rows, DD/MM/YY, Withdrawal/Deposit cols, footer summary
  2. sbi_statement_sample.csv   - DD-MMM-YYYY dates, Debit/Credit cols, duplicate row for dedup testing
  3. phonepe_upi_sample.csv     - Wallet CSV with rupee symbols, commas, single Amount + Type column
"""

from __future__ import annotations

import csv
import random
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "sample_data"


def _upi_ref(rng: random.Random) -> str:
    return str(rng.randint(410000000000, 499999999999))


def _fmt_inr(val: float) -> str:
    return f"{val:,.2f}"


def generate_hdfc_messy(rng: random.Random) -> Path:
    """7 months (Jun 2026 - Dec 2026) of realistic student / young-pro UPI & bank activity."""
    rows: list[tuple[date, str, str, float | None, float | None]] = []
    months = [
        (2026, 6), (2026, 7), (2026, 8), (2026, 9),
        (2026, 10), (2026, 11), (2026, 12),
    ]

    for yr, mo in months:
        # Monthly salary / stipend credit
        salary_day = date(yr, mo, 1)
        salary_amt = 48000.00 if mo < 10 else 52000.00
        rows.append((
            salary_day,
            f"NEFT CR-HDFC0000240-ACME LABS PVT LTD SALARY {salary_day.strftime('%b%Y').upper()}-EMP1042",
            f"NEFT{yr}{mo:02d}01991",
            None,
            salary_amt,
        ))

        # Fixed recurring subscriptions & essentials
        rows.append((
            date(yr, mo, 3),
            f"UPI/DR/{_upi_ref(rng)}/SHARMA PG RENT/SBIN/sharmapg@okaxis/{salary_day.strftime('%b')} rent",
            _upi_ref(rng),
            9500.00,
            None,
        ))
        rows.append((
            date(yr, mo, 5),
            f"UPI/DR/{_upi_ref(rng)}/BMTC BUS PASS/CNRB/bmtcpass@sbi/Monthly pass",
            _upi_ref(rng),
            1050.00,
            None,
        ))
        rows.append((
            date(yr, mo, 7),
            f"UPI-NETFLIX COM-netflix.bd@icici-ICIC0000104-{_upi_ref(rng)}-AutoPay",
            _upi_ref(rng),
            499.00,
            None,
        ))
        rows.append((
            date(yr, mo, 10),
            f"UPI-SPOTIFY INDIA-spotify@icici-ICIC0000104-{_upi_ref(rng)}-Subscription",
            _upi_ref(rng),
            119.00,
            None,
        ))
        rows.append((
            date(yr, mo, 12),
            f"ACH D- JIO FIBER BROADBAND-{rng.randint(10000000,99999999)}",
            f"ACH{yr}{mo:02d}12",
            824.82,
            None,
        ))
        rows.append((
            date(yr, mo, 15),
            f"UPI/DR/{_upi_ref(rng)}/YOUTUBE PREMIUM/HDFC/googleplay@axisbank/Monthly",
            _upi_ref(rng),
            149.00,
            None,
        ))
        rows.append((
            date(yr, mo, 18),
            f"UPI/DR/{_upi_ref(rng)}/BESCOM ELECTRICITY/SBIN/bescom@sbi/Bill",
            _upi_ref(rng),
            round(rng.uniform(780, 1180), 2),
            None,
        ))
        rows.append((
            date(yr, mo, 2),
            f"UPI/DR/{_upi_ref(rng)}/CULT FIT/YESB/cultfit@ybl/Fitness pass",
            _upi_ref(rng),
            1499.00,
            None,
        ))

        # Weekly metro card top-up (Sundays/Mondays) for weekly cadence detection
        if mo >= 10:
            for d in (4, 11, 18, 25):
                if d <= 28:
                    rows.append((
                        date(yr, mo, d),
                        f"UPI/DR/{_upi_ref(rng)}/BMRCL METRO/AXIS/bmrcl@okicici/Metro recharge",
                        _upi_ref(rng),
                        300.00,
                        None,
                    ))

        # Routine Food & Dining (Swiggy, Zomato, Chai Point, Udupi Cafe)
        food_merchants = [
            ("SWIGGY", "swiggy.pay@yesbank", (190, 480)),
            ("ZOMATO", "zomato@hdfcbank", (210, 520)),
            ("CHAI POINT", "chaipoint@okaxis", (90, 210)),
            ("UDUPI GRAND CAFE", "udupicafe@ybl", (120, 260)),
            ("THIRD WAVE COFFEE", "thirdwave@icici", (240, 420)),
        ]
        for _ in range(11):
            day = rng.randint(1, 27 if mo == 12 else 28)
            name, vpa, (lo, hi) = rng.choice(food_merchants)
            rows.append((
                date(yr, mo, day),
                f"UPI/DR/{_upi_ref(rng)}/{name}/YESB/{vpa}/Order",
                _upi_ref(rng),
                round(rng.uniform(lo, hi), 2),
                None,
            ))

        # Groceries (Zepto, Blinkit, DMart Ready)
        groc_merchants = [
            ("ZEPTO MARKETPLACE", "zepto@ybl", (260, 740)),
            ("BLINKIT", "blinkit.pay@icici", (220, 680)),
            ("DMART READY", "dmart@hdfcbank", (780, 1420)),
        ]
        for _ in range(5):
            day = rng.randint(2, 26)
            name, vpa, (lo, hi) = rng.choice(groc_merchants)
            rows.append((
                date(yr, mo, day),
                f"UPI/P2M/{_upi_ref(rng)}/{name}/{vpa}/Groceries",
                _upi_ref(rng),
                round(rng.uniform(lo, hi), 2),
                None,
            ))

        # Transport rides (Uber, Rapido, Namma Yatri)
        for _ in range(5):
            day = rng.randint(1, 26)
            name, vpa, (lo, hi) = rng.choice([
                ("UBER INDIA", "uber@axisbank", (140, 390)),
                ("RAPIDO BIKE", "rapido@ybl", (45, 130)),
                ("NAMMA YATRI", "nammayatri@okhdfcbank", (80, 240)),
            ])
            rows.append((
                date(yr, mo, day),
                f"UPI/DR/{_upi_ref(rng)}/{name}/ICIC/{vpa}/Ride",
                _upi_ref(rng),
                round(rng.uniform(lo, hi), 2),
                None,
            ))

        # Routine Shopping & Pharmacy
        rows.append((
            date(yr, mo, rng.randint(8, 22)),
            f"POS 4111XXXXXXXX1234 AMAZON INDIA BANGALORE",
            f"POS{yr}{mo:02d}{rng.randint(100,999)}",
            round(rng.uniform(450, 1290), 2),
            None,
        ))
        rows.append((
            date(yr, mo, rng.randint(10, 24)),
            f"UPI/DR/{_upi_ref(rng)}/APOLLO PHARMACY/HDFC/apollo@hdfcbank/Medicines",
            _upi_ref(rng),
            round(rng.uniform(180, 520), 2),
            None,
        ))

    # Intentional unusual spikes & edge cases for analytics showcase!
    rows.extend([
        # 1. Big Dining spike (group dinner)
        (date(2026, 11, 14), f"UPI/DR/{_upi_ref(rng)}/ZOMATO/HDFC/zomato@hdfcbank/Birthday dinner", _upi_ref(rng), 3850.00, None),
        # 2. Big Shopping spike (electronics)
        (date(2026, 10, 21), f"POS 4111XXXXXXXX1234 CROMA ELECTRONICS, KORAMANGALA", "POS2026102190", 14999.00, None),
        # 3. Travel spike in Dec (flight home)
        (date(2026, 12, 19), f"UPI/DR/{_upi_ref(rng)}/INDIGO AIRLINES/ICIC/indigo@icici/Flight booking", _upi_ref(rng), 6840.00, None),
        # 4. Electricity spike in Aug (summer/AC bill surge)
        (date(2026, 8, 19), f"UPI/DR/{_upi_ref(rng)}/BESCOM ELECTRICITY/SBIN/bescom@sbi/Bill", _upi_ref(rng), 3420.00, None),
        # 5. Accidental duplicate UPI debit (same merchant + exact amount within 1 day!)
        (date(2026, 12, 8), f"UPI/DR/{_upi_ref(rng)}/MYNTRA DESIGNS/AXIS/myntra@axisbank/Order 8821", _upi_ref(rng), 1899.00, None),
        (date(2026, 12, 8), f"UPI/DR/{_upi_ref(rng)}/MYNTRA DESIGNS/AXIS/myntra@axisbank/Order 8821 retry", _upi_ref(rng), 1899.00, None),
        # 6. Merchant refund credit
        (date(2026, 12, 10), f"UPI/CR/{_upi_ref(rng)}/MYNTRA DESIGNS REFUND/AXIS/myntra@axisbank/Refund", _upi_ref(rng), None, 1899.00),
        # 7. Merchant surge on Zepto (stock-up)
        (date(2026, 12, 22), f"UPI/P2M/{_upi_ref(rng)}/ZEPTO MARKETPLACE/zepto@ybl/Party supplies", _upi_ref(rng), 2890.00, None),
        # 8. Uncategorized cash/misc transfer for user rule creation demo
        (date(2026, 12, 16), f"UPI/DR/{_upi_ref(rng)}/ROHIT STATIONERY MART/SBIN/rohitmart@oksbi/Notebooks", _upi_ref(rng), 420.00, None),
        # 9. Legitimate two identical Chai Point payments on the same day!
        (date(2026, 12, 20), f"UPI/DR/{_upi_ref(rng)}/CHAI POINT/YESB/chaipoint@okaxis/Order", _upi_ref(rng), 110.00, None),
        (date(2026, 12, 20), f"UPI/DR/{_upi_ref(rng)}/CHAI POINT/YESB/chaipoint@okaxis/Order", _upi_ref(rng), 110.00, None),
    ])

    rows.sort(key=lambda r: r[0])

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "hdfc_upi_messy_sample.csv"
    balance = 24500.00

    # Write with UTF-8 BOM + messy preamble + quoted commas + footer junk
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        f.write("HDFC BANK LTD - Account Statement Export\n")
        f.write("Account Holder : AARAV SHARMA, Account No : XXXXXXXXXX4821\n")
        f.write("Statement From : 01/06/2026 To : 26/12/2026\n")
        f.write("Currency : INR\n")
        f.write("\n")

        writer = csv.writer(f)
        writer.writerow([
            "Date", "Narration", "Chq./Ref.No.", "Value Dt",
            "Withdrawal Amt.", "Deposit Amt.", "Closing Balance",
        ])

        total_dr = 0.0
        total_cr = 0.0
        for txn_dt, desc, ref, dr, cr in rows:
            if dr is not None:
                balance -= dr
                total_dr += dr
            if cr is not None:
                balance += cr
                total_cr += cr
            writer.writerow([
                txn_dt.strftime("%d/%m/%y"),
                desc,
                ref,
                txn_dt.strftime("%d/%m/%y"),
                _fmt_inr(dr) if dr is not None else "",
                _fmt_inr(cr) if cr is not None else "",
                _fmt_inr(balance),
            ])

        f.write("\n")
        writer.writerow(["Total", "Statement Summary", "", "", _fmt_inr(total_dr), _fmt_inr(total_cr), _fmt_inr(balance)])
        f.write("*** End of Statement ***\n")

    return out_path


def generate_sbi_sample(rng: random.Random) -> Path:
    """SBI-style export with DD-MMM-YYYY dates, Debit/Credit columns, and 1 duplicate row."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "sbi_statement_sample.csv"
    data = [
        ("02-Dec-2026", "TRANSFER TO SWIGGY INSTAMART UPI/433600112233", "SBIN9001", "540.00", "", "31,200.00"),
        ("04-Dec-2026", "UPI/DR/433811223344/UDEMY INDIA/udemy@icici", "433811223344", "499.00", "", "30,701.00"),
        ("06-Dec-2026", "ATM WDL-SBI KORAMANGALA ATM-00412", "ATM412", "2,000.00", "", "28,701.00"),
        ("09-Dec-2026", "UPI/DR/434011223344/BLUE TOKAI COFFEE/bluetokai@okaxis", "434011223344", "345.00", "", "28,356.00"),
        # Duplicate row in same export to test intra-file handling & cross-check
        ("09-Dec-2026", "UPI/DR/434011223344/BLUE TOKAI COFFEE/bluetokai@okaxis", "434011223344", "345.00", "", "28,356.00"),
        ("14-Dec-2026", "INTEREST CREDIT QUARTERLY", "INT2026Q4", "", "412.50", "28,768.50"),
        ("17-Dec-2026", "UPI/DR/434511223344/DECATHLON SPORTS/decathlon@ybl", "434511223344", "1,699.00", "", "27,069.50"),
    ]
    with out_path.open("w", encoding="utf-8", newline="") as f:
        f.write("Account Name,AARAV SHARMA\n")
        f.write("Branch,INDIRANAGAR BENGALURU\n")
        f.write("\n")
        writer = csv.writer(f)
        writer.writerow(["Txn Date", "Description", "Ref No./Cheque No.", "Debit", "Credit", "Balance"])
        for row in data:
            writer.writerow(row)
        f.write("Closing Balance,,,,27069.50\n")
    return out_path


def generate_phonepe_sample() -> Path:
    """PhonePe / wallet-style CSV with rupee symbol, single Amount + Type column."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "phonepe_upi_sample.csv"
    with out_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Transaction Date", "Merchant", "Transaction ID", "Type", "Amount"])
        writer.writerow(["2026-12-03 08:15:22", "Chai Point - Indiranagar", "T261203081522", "DEBIT", "₹ 135.00"])
        writer.writerow(["2026-12-05 19:42:10", "Flipkart Internet Pvt Ltd", "T261205194210", "DEBIT", "₹ 1,249.00"])
        writer.writerow(["2026-12-07 12:11:04", "Cashback Reward", "T261207121104", "CREDIT", "₹ 75.00"])
        writer.writerow(["2026-12-11 21:05:55", "Swiggy Bundl", "T261211210555", "DEBIT", "₹ 318.50"])
        writer.writerow(["2026-12-15 09:30:00", "Metro Smart Card", "T261215093000", "DEBIT", "₹ 500.00"])
    return out_path


def main() -> None:
    rng = random.Random(20261227)
    p1 = generate_hdfc_messy(rng)
    p2 = generate_sbi_sample(rng)
    p3 = generate_phonepe_sample()
    print(f"Generated:\n  - {p1}\n  - {p2}\n  - {p3}")


if __name__ == "__main__":
    main()
