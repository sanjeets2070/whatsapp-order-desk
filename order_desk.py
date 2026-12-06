"""Order desk for WhatsApp and Instagram sellers (India).

Reads exported WhatsApp chats and produces, for every order:
  * clean fields: items, size, phone, address, pincode, payment mode
  * address quality score and the exact problems found
  * COD risk score (Low / Medium / High) and the recommended action
  * price, total and COD amount from your catalog; stock and oversell alerts
  * duplicate-order and repeat-customer flags, from your own history file
  * credit-note balance and return history per customer
  * a ready-to-send message with a one-tap wa.me link (no WhatsApp API, no monthly fee)
  * a courier-ready CSV for orders that are safe to ship

Usage:
    python order_desk.py chat_nov.txt chat_dec.txt --shop "Style Outlet" \
        --catalog sample_data/catalog.csv --history sample_data/history.csv \
        --returns sample_data/returns.csv --upi styleoutlet@upi --out output/order_desk.xlsx

Everything runs on your computer. All sample data in this repository is fictional.
"""
from __future__ import annotations

import argparse
import difflib
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

import pandas as pd

import order_parser as op

# 3-digit pincode prefixes for common cities, used to catch a pincode that does not match the city.
CITY_PINCODE_PREFIXES = {
    "delhi": ("110",), "new delhi": ("110",), "gurugram": ("122",), "gurgaon": ("122",),
    "faridabad": ("121",), "noida": ("201",), "greater noida": ("201",), "ghaziabad": ("201",),
    "mumbai": ("400",), "pune": ("411", "412"), "bengaluru": ("560",), "bangalore": ("560",),
    "chennai": ("600",), "hyderabad": ("500",), "kolkata": ("700",), "ahmedabad": ("380",),
    "jaipur": ("302",), "lucknow": ("226",), "chandigarh": ("160",), "indore": ("452",), "surat": ("395",),
}
LANDMARK_RE = re.compile(r"\b(near|opp\.?|opposite|behind|beside|next to|landmark|metro|chowk|market|"
                         r"mandir|temple|school|hospital|mall|petrol|gate|crossing)\b", re.I)
HOUSE_RE = re.compile(r"\b(flat|house|h\.?\s?no|plot|shop|room|villa|apt|apartment|floor|block|"
                      r"[A-Za-z]-?\d{1,4}[A-Za-z]?|\d{1,4}[A-Za-z]?)\b", re.I)
GOOD_ADDRESS = 60
DUPLICATE_WINDOW = timedelta(hours=48)


# ---------------------------------------------------------------- address quality
def find_city(address: str) -> str:
    low = address.lower()
    for city in sorted(CITY_PINCODE_PREFIXES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(city)}\b", low):
            return city
    return ""


def address_quality(address: str, pincode: str) -> tuple[int, list[str], str]:
    """Score 0-100 and list what is wrong. Returns (score, issues, city)."""
    issues: list[str] = []
    if not address:
        return 0, ["no address given"], ""
    body = address.replace(pincode, " ") if pincode else address
    city = find_city(address)
    score = 0
    if HOUSE_RE.search(body):
        score += 25
    else:
        issues.append("no house or flat number")
    words = re.findall(r"[A-Za-z]{3,}", body)
    if len(words) >= 3:
        score += 20
    else:
        issues.append("no street or locality")
    if city:
        score += 15
    else:
        issues.append("city not recognised")
    if pincode:
        score += 25
    else:
        issues.append("no 6-digit pincode")
    if LANDMARK_RE.search(address):
        score += 15
    else:
        issues.append("no landmark")
    if pincode and city and not pincode.startswith(CITY_PINCODE_PREFIXES[city]):
        score = max(0, score - 30)
        issues.append(f"pincode {pincode} does not look like {city.title()}")
    return score, issues, city


# ---------------------------------------------------------------- catalog and stock
def _norm_item(name: str) -> str:
    return re.sub(r"s$", "", re.sub(r"[^a-z0-9 ]", "", name.lower()).strip())


class Catalog:
    """Prices and stock from a CSV with columns item,size,price,stock (size may be blank = any size)."""

    def __init__(self, df: pd.DataFrame | None = None):
        self.rows: dict[tuple[str, str], dict] = {}
        if df is not None:
            for _, r in df.fillna("").iterrows():
                key = (_norm_item(str(r["item"])), str(r.get("size", "")).strip().upper())
                self.rows[key] = {"item": str(r["item"]).strip(), "price": float(r["price"]),
                                  "stock": int(float(r["stock"])) if str(r.get("stock", "")) != "" else None}
        self.names = sorted({k[0] for k in self.rows})

    def known(self, item: str) -> bool:
        name = _norm_item(item)
        return name in self.names or bool(difflib.get_close_matches(name, self.names, n=1, cutoff=0.8))

    def needs_size(self, item: str) -> bool:
        """True unless the catalog lists this item only as a one-size product."""
        key, _ = self.match(item, "")
        if key is None and not self.rows:
            return True
        name = key[0] if key else _norm_item(item)
        sizes = {k[1] for k in self.rows if k[0] == name}
        return bool(sizes - {""}) if sizes else True

    def match(self, item: str, size: str) -> tuple[tuple[str, str] | None, str]:
        """Find the catalog row for an ordered item. Returns (row key, matched display name)."""
        name = _norm_item(item)
        if name not in self.names:
            close = difflib.get_close_matches(name, self.names, n=1, cutoff=0.8)
            if not close:
                return None, ""
            name = close[0]
        for key in ((name, size), (name, "")):
            if key in self.rows:
                return key, self.rows[key]["item"]
        return None, ""


# ---------------------------------------------------------------- history and returns
def last10(phone: str) -> str:
    return re.sub(r"\D", "", str(phone))[-10:]


def load_history(df: pd.DataFrame | None) -> dict:
    """phone -> counts of past outcomes; pincode -> number of past RTOs."""
    info = {"phones": {}, "rto_pincodes": {}}
    if df is None:
        return info
    for _, r in df.fillna("").iterrows():
        outcome = str(r["outcome"]).strip().lower()
        p = info["phones"].setdefault(last10(r["phone"]), {"delivered": 0, "bad": 0})
        if outcome == "delivered":
            p["delivered"] += 1
        elif outcome in {"rto", "refused", "returned_to_origin"}:
            p["bad"] += 1
            pin = str(r.get("pincode", "")).strip()
            if pin:
                info["rto_pincodes"][pin] = info["rto_pincodes"].get(pin, 0) + 1
    return info


def load_returns(df: pd.DataFrame | None) -> dict:
    """phone -> return count, open returns, credit balance (credit_note_amount - credit_used)."""
    out: dict[str, dict] = {}
    if df is None:
        return out
    for _, r in df.fillna("").iterrows():
        p = out.setdefault(last10(r["phone"]), {"returns": 0, "open": 0, "credit": 0.0})
        p["returns"] += 1
        if str(r.get("status", "")).strip().lower() == "open":
            p["open"] += 1
        p["credit"] += float(r.get("credit_note_amount") or 0) - float(r.get("credit_used") or 0)
    return out


# ---------------------------------------------------------------- risk
def cod_risk(order: dict, history: dict, returns: dict, cod_limit: float) -> tuple[int, str, list[str]]:
    """Return (score 0-100, level, reasons). Higher means more likely to come back undelivered."""
    score, why = 0, []
    pay = order["payment"]
    past = history["phones"].get(last10(order["phone"])) if order["phone"] else None
    if pay == "COD":
        score += 30
        why.append("cash on delivery")
    elif pay == "":
        score += 15
        why.append("payment mode not stated")
    if pay != "PREPAID" and order["total"] and order["total"] > cod_limit:
        score += 20
        why.append(f"COD value above Rs {cod_limit:,.0f}")
    if order["total_qty"] >= 5:
        score += 10
        why.append("unusually high quantity")
    if order["address_score"] < GOOD_ADDRESS:
        score += 20
        why.append("weak address")
    if not order["phone"]:
        score += 15
        why.append("no phone number")
    if past and past["bad"]:
        score += 40
        why.append(f"{past['bad']} earlier refused/returned-to-origin parcel(s)")
    elif past and past["delivered"]:
        score -= 15
        why.append("has received orders before")
    elif pay != "PREPAID":
        score += 10
        why.append("first-time customer")
    if order["pincode"] and history["rto_pincodes"].get(order["pincode"], 0) >= 2:
        score += 15
        why.append("pincode with repeated past RTOs")
    ret = returns.get(last10(order["phone"])) if order["phone"] else None
    if ret and ret["returns"] >= 3:
        score += 10
        why.append(f"{ret['returns']} earlier returns")
    score = max(0, min(100, score))
    return score, "High" if score >= 60 else "Medium" if score >= 30 else "Low", why


# ---------------------------------------------------------------- messages
def money(x) -> str:
    return f"Rs {x:,.0f}"


def draft_message(o: dict, advance: float, upi: str) -> tuple[str, str]:
    """Return (message kind, text). Asks only for what is missing."""
    first = o["customer"].split()[0] if not re.fullmatch(r"[+\d\s-]+", o["customer"]) else "there"
    if o["missing"]:
        ask = o["missing"][0] if len(o["missing"]) == 1 else ", ".join(o["missing"][:-1]) + " and " + o["missing"][-1]
        return "Ask for details", f"Hi {first}, thanks for your order! To confirm it, please share {ask}."
    lines = f"{o['items_text']}" + (f" Total {money(o['total'])}." if o["total"] else "")
    credit = (f" You have a credit note balance of {money(o['credit_balance'])}; reply USE CREDIT to apply it."
              if o["credit_balance"] else "")
    if o["payment"] == "PREPAID":
        return "Order summary", (f"Hi {first}, order {o['order_id']} is noted: {lines} "
                                 f"Delivery to: {o['address']}. We will ship once the payment shows in our account.{credit}")
    text = (f"Hi {first}, please confirm order {o['order_id']}: {lines} Cash on delivery. "
            f"Delivery to: {o['address']}. Reply YES to confirm or send any correction.{credit}")
    if o["risk_level"] == "High":
        pay_to = f" to {upi}" if upi else ""
        text += (f" To keep your order, please pay an advance of {money(advance)} by UPI{pay_to}; "
                 f"the balance is paid on delivery.")
    return "COD confirmation", text


def wa_link(phone: str, text: str) -> str:
    return f"https://wa.me/{re.sub(r'[^0-9]', '', phone)}?text={quote(text)}" if phone else ""


# ---------------------------------------------------------------- pipeline
def build_orders(messages: list[dict], shop: str, catalog: Catalog, history: dict, returns: dict,
                 cod_limit: float = 1500, advance: float = 200, upi: str = "") -> list[dict]:
    raw_orders = op.extract_orders(messages, shop)
    orders: list[dict] = []
    stock_left = {k: v["stock"] for k, v in catalog.rows.items() if v["stock"] is not None}
    counter: dict[str, int] = {}
    for raw in raw_orders:
        day = raw["time"].strftime("%Y%m%d")
        counter[day] = counter.get(day, 0) + 1
        o = {"order_id": f"ORD-{day}-{counter[day]:03d}", "time": raw["time"], "customer": raw["customer"],
             "phone": raw["phone"], "address": raw["address"], "pincode": raw["pincode"],
             "payment": raw["payment"], "total_qty": sum(i["qty"] for i in raw["items"])}
        # catalog: price, total, stock
        total, lines, notes, stock_flags = 0.0, [], [], []
        for it in raw["items"]:
            key, name = catalog.match(it["item"], it["size"])
            label = f"{it['qty']} x {name or it['item']}" + (f" ({it['size']})" if it["size"] else "")
            lines.append(label)
            if catalog.rows and key is None:
                notes.append(f"'{it['item']}' not in catalog" if not catalog.known(it["item"])
                             else f"size needed to price '{it['item']}'")
                total = float("nan")
            elif key is not None:
                price = catalog.rows[key]["price"]
                total += price * it["qty"]
                if key in stock_left:
                    if stock_left[key] < it["qty"]:
                        stock_flags.append(f"{name} {it['size']}: asked {it['qty']}, only {max(stock_left[key], 0)} left")
                    stock_left[key] -= it["qty"]
        o["items_text"] = "; ".join(lines) + "."
        o["items_plain"] = "; ".join(lines)
        o["total"] = None if (not catalog.rows or total != total) else total
        o["item_notes"] = notes
        o["stock_flags"] = stock_flags
        # missing details
        missing = []
        if not o["phone"]:
            missing.append("a 10-digit mobile number")
        if not o["address"]:
            missing.append("the full delivery address")
        elif not o["pincode"]:
            missing.append("the 6-digit pincode")
        if any(not i["size"] and catalog.needs_size(i["item"]) for i in raw["items"]):
            missing.append("the size for each item")
        if not o["payment"]:
            missing.append("payment mode (COD or UPI)")
        if re.fullmatch(r"[+\d\s-]+", o["customer"].strip()):   # unsaved contact: no name for the parcel
            missing.append("your name for the parcel")
        o["missing"] = missing
        o["address_score"], o["address_issues"], o["city"] = address_quality(o["address"], o["pincode"])
        o["cod_amount"] = o["total"] if o["payment"] != "PREPAID" else 0
        o["risk_score"], o["risk_level"], o["risk_reasons"] = cod_risk(o, history, returns, cod_limit)
        ret = returns.get(last10(o["phone"])) if o["phone"] else None
        o["credit_balance"] = round(ret["credit"], 2) if ret and ret["credit"] > 0 else 0
        o["earlier_returns"] = ret["returns"] if ret else 0
        orders.append(o)
    # duplicates: same phone and same items within 48 hours
    for i, o in enumerate(orders):
        o["duplicate_of"] = ""
        for prev in orders[:i]:
            if (o["phone"] and prev["phone"] == o["phone"] and prev["items_plain"] == o["items_plain"]
                    and o["time"] - prev["time"] <= DUPLICATE_WINDOW):
                o["duplicate_of"] = prev["order_id"]
                break
    for o in orders:
        o["action"], o["action_reasons"] = decide(o)
        o["message_kind"], o["message"] = draft_message(o, advance, upi)
        o["wa_link"] = wa_link(o["phone"], o["message"])
    return orders


def decide(o: dict) -> tuple[str, list[str]]:
    """Pick one action, most urgent first, and say why."""
    if o["missing"]:
        return "Ask customer", ["missing: " + ", ".join(o["missing"])]
    if o["duplicate_of"]:
        return "Check duplicate", [f"looks like a repeat of {o['duplicate_of']}"]
    if o["stock_flags"] or o["item_notes"]:
        return "Check stock/catalog", o["stock_flags"] + o["item_notes"]
    if o["address_score"] < GOOD_ADDRESS:
        return "Fix address", o["address_issues"]
    if o["payment"] != "PREPAID" and o["risk_level"] == "High":
        return "Advance payment first", o["risk_reasons"]
    if o["payment"] == "PREPAID":
        return "Ship after payment check", ["customer says prepaid: confirm the money arrived"]
    if o["risk_level"] == "Medium":
        return "Confirm COD, then ship", o["risk_reasons"]
    return "Ship", o["risk_reasons"] or ["low risk"]


# ---------------------------------------------------------------- outputs
COLUMNS = ["order_id", "date", "customer", "phone", "items", "total", "payment", "cod_amount", "address", "pincode",
           "city", "address_score", "address_issues", "risk_score", "risk_level", "risk_reasons", "credit_balance",
           "earlier_returns", "action", "why", "message_kind", "message", "wa_link"]


def to_frame(orders: list[dict]) -> pd.DataFrame:
    rows = [{
        "order_id": o["order_id"], "date": o["time"].strftime("%Y-%m-%d"), "customer": o["customer"],
        "phone": o["phone"], "items": o["items_plain"], "total": o["total"], "payment": o["payment"] or "not stated",
        "cod_amount": o["cod_amount"], "address": o["address"], "pincode": o["pincode"], "city": o["city"].title(),
        "address_score": o["address_score"], "address_issues": "; ".join(o["address_issues"]),
        "risk_score": o["risk_score"], "risk_level": o["risk_level"], "risk_reasons": "; ".join(o["risk_reasons"]),
        "credit_balance": o["credit_balance"], "earlier_returns": o["earlier_returns"], "action": o["action"],
        "why": "; ".join(o["action_reasons"]), "message_kind": o["message_kind"], "message": o["message"],
        "wa_link": o["wa_link"],
    } for o in orders]
    return pd.DataFrame(rows, columns=COLUMNS)


def courier_csv(orders: list[dict]) -> pd.DataFrame:
    """Orders that are safe to book with a courier. Column names follow Velocity's bulk upload;
    check them against your courier's current template before uploading."""
    ok = [o for o in orders if o["action"] in {"Ship", "Confirm COD, then ship", "Ship after payment check"}]
    return pd.DataFrame([{
        "Order Id": o["order_id"], "Customer name": o["customer"], "Customer mobile no": last10(o["phone"]),
        "Payment method": "PREPAID" if o["payment"] == "PREPAID" else "COD", "Address line 1": o["address"],
        "Customer pincode": o["pincode"], "Customer city": o["city"].title(), "Product name": o["items_plain"],
        "Order total": o["total"] if o["total"] is not None else "",
        "COD Amount": o["cod_amount"] if o["cod_amount"] is not None else "",
        "Note": "send only after the customer confirms" if o["action"] == "Confirm COD, then ship" else "",
    } for o in ok])


def summarise(orders: list[dict], warnings: list[str], n_messages: int) -> dict:
    count = lambda a: sum(o["action"] == a for o in orders)
    return {
        "messages_read": n_messages, "orders_found": len(orders), "ship_now": count("Ship"),
        "confirm_cod_then_ship": count("Confirm COD, then ship"), "ship_after_payment_check": count("Ship after payment check"),
        "ask_customer": count("Ask customer"), "fix_address": count("Fix address"),
        "advance_payment_first": count("Advance payment first"), "check_duplicate": count("Check duplicate"),
        "check_stock_or_catalog": count("Check stock/catalog"), "warnings": " | ".join(warnings) or "none",
    }


def write_outputs(orders: list[dict], summary: dict, out: Path, returns_df: pd.DataFrame | None = None) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    df = to_frame(orders)
    ready = df[df["action"].isin(["Ship", "Confirm COD, then ship", "Ship after payment check"])]
    needs = df[~df.index.isin(ready.index)]
    stock = pd.DataFrame([{"order_id": o["order_id"], "customer": o["customer"], "problem": p}
                          for o in orders for p in o["stock_flags"] + o["item_notes"]],
                         columns=["order_id", "customer", "problem"])
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="All orders", index=False)
        ready.to_excel(writer, sheet_name="Ready to ship", index=False)
        needs.to_excel(writer, sheet_name="Needs action", index=False)
        df[["order_id", "customer", "phone", "message_kind", "message", "wa_link"]].to_excel(
            writer, sheet_name="Messages", index=False)
        stock.to_excel(writer, sheet_name="Stock alerts", index=False)
        if returns_df is not None and len(returns_df):
            returns_df.to_excel(writer, sheet_name="Returns ledger", index=False)
        pd.DataFrame(list(summary.items()), columns=["measure", "value"]).to_excel(
            writer, sheet_name="Summary", index=False)
        for sheet in writer.sheets.values():
            for cells in sheet.columns:
                width = max(len(str(c.value)) if c.value is not None else 0 for c in cells)
                sheet.column_dimensions[cells[0].column_letter].width = min(width + 2, 60)
    courier_csv(orders).to_csv(out.with_name("courier_upload.csv"), index=False, encoding="utf-8")
    return out


def returns_ledger(df: pd.DataFrame | None) -> pd.DataFrame | None:
    """One row per customer: returns, open cases, credit balance and the most common reason."""
    if df is None or not len(df):
        return None
    d = df.fillna("").copy()
    d["credit_note_amount"] = pd.to_numeric(d["credit_note_amount"], errors="coerce").fillna(0)
    d["credit_used"] = pd.to_numeric(d.get("credit_used", 0), errors="coerce").fillna(0)
    d["phone"] = d["phone"].map(last10)
    g = d.groupby("phone")
    out = pd.DataFrame({
        "returns_and_exchanges": g.size(),
        "open_cases": g["status"].apply(lambda s: int((s.str.lower() == "open").sum())),
        "credit_balance": g["credit_note_amount"].sum() - g["credit_used"].sum(),
        "common_reason": g["reason"].agg(lambda s: s.mode().iloc[0] if len(s.mode()) else ""),
    }).reset_index()
    return out


def read_csv(path: Path | None) -> pd.DataFrame | None:
    return pd.read_csv(path, dtype=str, keep_default_na=False) if path else None


def main() -> None:
    ap = argparse.ArgumentParser(description="Turn WhatsApp order chats into a ship / hold / confirm plan.")
    ap.add_argument("chats", nargs="+", type=Path, help="one or more exported WhatsApp .txt files")
    ap.add_argument("--shop", default="", help="your own name in the chat (your replies are ignored)")
    ap.add_argument("--catalog", type=Path, help="CSV: item,size,price,stock")
    ap.add_argument("--history", type=Path, help="CSV: phone,outcome,pincode,date (delivered / rto / refused)")
    ap.add_argument("--returns", type=Path, help="CSV: phone,date,type,item,size,reason,status,credit_note_amount,credit_used")
    ap.add_argument("--cod-limit", type=float, default=1500, help="COD orders above this value count as higher risk")
    ap.add_argument("--advance", type=float, default=200, help="advance asked from high-risk COD orders")
    ap.add_argument("--upi", default="", help="your UPI id, shown in advance-payment messages")
    ap.add_argument("--out", type=Path, default=Path("output/order_desk.xlsx"))
    a = ap.parse_args()

    messages, warnings = op.merge_chats([p.read_text(encoding="utf-8") for p in a.chats])
    returns_df = read_csv(a.returns)
    orders = build_orders(messages, a.shop, Catalog(read_csv(a.catalog)), load_history(read_csv(a.history)),
                          load_returns(returns_df), a.cod_limit, a.advance, a.upi)
    summary = summarise(orders, warnings, len(messages))
    write_outputs(orders, summary, a.out, returns_ledger(returns_df))
    print(f"Wrote {a.out} and {a.out.with_name('courier_upload.csv')}")
    for k, v in summary.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
