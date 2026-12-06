"""Read WhatsApp chat exports and pull out orders.

This module only extracts facts from chats (items, size, phone, address, payment).
Scoring, stock checks and exports live in order_desk.py.
All sample data in this repository is fictional.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

HEADER_RE = re.compile(
    r"^\[?(?P<date>\d{1,2}[/.]\d{1,2}[/.]\d{2,4}),?\s+"
    r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap][Mm])?)\]?\s*(?:-\s*)?"
    r"(?P<sender>[^:]+?):\s(?P<text>.*)$"
)
QTY_FIRST = re.compile(r"^\s*[-*•]?\s*(?P<qty>\d{1,2})\s*[x×]\s*(?P<item>[A-Za-z][^,\n]*?)\s*$")
QTY_LAST = re.compile(r"^\s*[-*•]?\s*(?P<item>[A-Za-z][^,\n]*?)\s*[x×]\s*(?P<qty>\d{1,2})\s*$")
SIZE_RE = re.compile(r"\b(?:size\s*)?(XXS|XS|S|M|L|XL|XXL|XXXL|\d{2})\b", re.I)
PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?([6-9]\d{4}[\s-]?\d{5})(?!\d)")
PINCODE_RE = re.compile(r"(?<!\d)([1-9]\d{5})(?!\d)")
COD_RE = re.compile(r"\b(cod|c\.o\.d|cash on delivery|cash on del)\b", re.I)
PREPAID_RE = re.compile(r"\b(upi|gpay|google ?pay|phone ?pe|paytm|prepaid|paid|payment done|payment sent)\b", re.I)
SKIP_TEXT = ("<media omitted>", "this message was deleted", "image omitted", "missed voice call")
FILLER_RE = re.compile(r"^(?:ok(?:ay)?|hi|hello|please|i\s+(?:want|need)(?:\s+to\s+order)?|also|and)\s+", re.I)
SPLIT_RE = re.compile(r"\s*(?:,|\band\b|\+|&)\s*", re.I)
GAP = timedelta(hours=6)
EXPORT_CAP = 39_000   # WhatsApp silently stops at 40,000 messages (10,000 with media)


def parse_timestamp(date: str, time: str) -> datetime | None:
    """Day-first dates, 24h or 12h times. Returns None if unreadable."""
    date = date.replace(".", "/")
    for dfmt in ("%d/%m/%Y", "%d/%m/%y"):
        for tfmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p", "%I:%M:%S %p"):
            try:
                return datetime.strptime(f"{date} {time.upper()}", f"{dfmt} {tfmt}")
            except ValueError:
                continue
    return None


def read_messages(text: str) -> list[dict]:
    """Split an export into messages; lines without a header continue the previous one."""
    messages: list[dict] = []
    for raw in text.splitlines():
        line = raw.replace(chr(0x200E), "").replace(chr(0x202F), " ").rstrip()
        match = HEADER_RE.match(line)
        if match:
            ts = parse_timestamp(match["date"], match["time"])
            if ts is None:
                continue
            messages.append({"time": ts, "sender": match["sender"].strip(), "text": match["text"]})
        elif messages and line:
            messages[-1]["text"] += "\n" + line
    return [m for m in messages if not any(s in m["text"].lower() for s in SKIP_TEXT)]


def merge_chats(texts: list[str]) -> tuple[list[dict], list[str]]:
    """Merge several exports (for example one per month). Identical messages are kept once.

    Returns (messages sorted by time, warnings). A warning is raised for any export
    long enough that WhatsApp has probably cut off its oldest messages.
    """
    seen, merged, warnings = set(), [], []
    for i, text in enumerate(texts, 1):
        msgs = read_messages(text)
        if len(msgs) >= EXPORT_CAP:
            first = min(m["time"] for m in msgs).strftime("%d %b %Y")
            warnings.append(f"File {i} has {len(msgs):,} messages, close to WhatsApp's 40,000 limit. "
                            f"It may start late (earliest message {first}); export older months separately.")
        for m in msgs:
            key = (m["time"], m["sender"], m["text"])
            if key not in seen:
                seen.add(key)
                merged.append(m)
    return sorted(merged, key=lambda m: m["time"]), warnings


def extract_items(text: str) -> list[dict]:
    """Find 'qty x item' or 'item x qty' lines; several items on one line are split apart."""
    items = []
    pieces = [p for line in text.splitlines() for p in SPLIT_RE.split(line)]
    for line in pieces:
        while FILLER_RE.match(line):
            line = FILLER_RE.sub("", line, count=1)
        m = QTY_FIRST.match(line) or QTY_LAST.match(line)
        if not m:
            continue
        name = m["item"].strip(" -:,.")
        size = SIZE_RE.search(name)
        if size and size.group(1).upper() == name.upper():
            continue
        items.append({"item": SIZE_RE.sub("", name).strip(" -,") or name, "qty": int(m["qty"]),
                      "size": size.group(1).upper() if size else ""})
    return items


def extract_phone(text: str) -> str:
    m = PHONE_RE.search(text)
    return "+91" + re.sub(r"\D", "", m.group(1)) if m else ""


def extract_payment(text: str) -> str:
    """COD, PREPAID (customer says they paid or will pay by UPI) or '' if not stated."""
    if COD_RE.search(text):
        return "COD"
    if PREPAID_RE.search(text):
        return "PREPAID"
    return ""


def extract_address(text: str) -> tuple[str, str]:
    """Return (address, pincode). Uses an 'address:' line, else any line holding a pincode."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if re.match(r"(?i)^(address|addr|deliver(y)? to)\s*[:\-]", line):
            body = re.sub(r"(?i)^(address|addr|deliver(y)? to)\s*[:\-]\s*", "", line)
            extra = [l for l in lines[i + 1:i + 3]
                     if not (QTY_FIRST.match(l) or QTY_LAST.match(l) or PHONE_RE.search(l)
                             or COD_RE.search(l) or PREPAID_RE.search(l))]
            address = ", ".join([body] + extra if not PINCODE_RE.search(body) else [body])
            pin = PINCODE_RE.search(address)
            return address, pin.group(1) if pin else ""
    for line in lines:
        pin = PINCODE_RE.search(line)
        if pin and not PHONE_RE.fullmatch(line.strip()):
            return line, pin.group(1)
    return "", ""


def group_orders(messages: list[dict], shop: str = "") -> list[dict]:
    """One order per customer; a gap of more than six hours starts a new order."""
    open_orders: dict[str, dict] = {}
    done: list[dict] = []
    for msg in messages:
        if shop and msg["sender"].lower() == shop.lower():
            continue
        current = open_orders.get(msg["sender"])
        if current and msg["time"] - current["last"] > GAP:
            done.append(current)
            current = None
        if current is None:
            current = {"customer": msg["sender"], "first": msg["time"], "last": msg["time"], "text": []}
            open_orders[msg["sender"]] = current
        current["last"] = msg["time"]
        current["text"].append(msg["text"])
    done.extend(open_orders.values())
    return sorted(done, key=lambda o: o["first"])


def extract_order(raw: dict) -> dict | None:
    """Facts for one customer's messages. Returns None if they only chatted (no items)."""
    text = "\n".join(raw["text"])
    items = extract_items(text)
    if not items:
        return None
    phone = extract_phone(text)
    if not phone and PHONE_RE.fullmatch(raw["customer"].strip()):   # unsaved contact shows as a number
        phone = extract_phone(raw["customer"])
    address, pincode = extract_address(text)
    return {"time": raw["first"], "customer": raw["customer"], "items": items, "phone": phone,
            "address": address, "pincode": pincode, "payment": extract_payment(text), "text": text}


def extract_orders(messages: list[dict], shop: str = "") -> list[dict]:
    return [o for o in (extract_order(r) for r in group_orders(messages, shop)) if o]
