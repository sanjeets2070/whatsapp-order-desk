import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import order_parser as op  # noqa: E402

SAMPLE = (ROOT / "sample_data" / "sample_chat.txt").read_text(encoding="utf-8")


def test_android_and_iphone_headers():
    assert op.read_messages("05/12/2026, 10:15 - Aarav: 2 x Shirt M")[0]["sender"] == "Aarav"
    msg = op.read_messages("[05/12/2026, 10:15:30 pm] Aarav: 2 x Shirt M")[0]
    assert msg["sender"] == "Aarav" and msg["time"].hour == 22


def test_continuation_lines_join_previous_message():
    msgs = op.read_messages("05/12/2026, 10:15 - A: 2 x Shirt M\n1 x Jacket L\n05/12/2026, 10:20 - A: ok")
    assert len(msgs) == 2 and "1 x Jacket L" in msgs[0]["text"]


def test_media_lines_skipped():
    msgs = op.read_messages("05/12/2026, 10:15 - A: <Media omitted>\n05/12/2026, 10:16 - A: hi")
    assert [m["text"] for m in msgs] == ["hi"]


@pytest.mark.parametrize("text,expected", [
    ("2 x Cotton Shirt size M", [("Cotton Shirt", 2, "M")]),
    ("Hoodie x 1 and Track pants x 2", [("Hoodie", 1, ""), ("Track pants", 2, "")]),
    ("ok Kurta Set x 1", [("Kurta Set", 1, "")]),
    ("Chino Pants size 32 x 1", [("Chino Pants", 1, "32")]),
    ("what are your timings?", []),
])
def test_items(text, expected):
    assert [(i["item"], i["qty"], i["size"]) for i in op.extract_items(text)] == expected


@pytest.mark.parametrize("text,expected", [
    ("98765 43210", "+919876543210"), ("call +91 91234 56789", "+919123456789"),
    ("09876501234", "+919876501234"), ("order 110016", ""),
])
def test_phone(text, expected):
    assert op.extract_phone(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("98765 43210, COD", "COD"), ("cash on delivery please", "COD"), ("paid by UPI", "PREPAID"),
    ("gpay done", "PREPAID"), ("2 x shirt M", ""),
])
def test_payment(text, expected):
    assert op.extract_payment(text) == expected


def test_unsaved_contact_phone_taken_from_sender():
    msgs = op.read_messages("05/12/2026, 10:00 - +91 90000 11122: Scarf x 1")
    assert op.extract_orders(msgs)[0]["phone"] == "+919000011122"


def test_second_order_after_gap():
    chat = ("05/12/2026, 09:00 - A: 1 x Shirt M\n06/12/2026, 09:00 - A: 2 x Belt L\n")
    assert len(op.extract_orders(op.read_messages(chat))) == 2


def test_merge_chats_dedupes_and_sorts():
    a = "05/12/2026, 10:00 - A: 1 x Shirt M\n05/12/2026, 11:00 - A: hi"
    b = "05/12/2026, 11:00 - A: hi\n04/12/2026, 09:00 - B: 2 x Belt L"
    msgs, warnings = op.merge_chats([a, b])
    assert [m["sender"] for m in msgs] == ["B", "A", "A"] and warnings == []


def test_merge_chats_warns_near_whatsapp_limit():
    big = "\n".join(f"05/12/2026, 10:{i % 60:02d} - A: msg {i}" for i in range(39_500))
    _, warnings = op.merge_chats([big])
    assert warnings and "40,000" in warnings[0]
