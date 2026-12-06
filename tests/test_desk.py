import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import order_desk as od  # noqa: E402
import order_parser as op  # noqa: E402

D = ROOT / "sample_data"
CHAT = (D / "sample_chat.txt").read_text(encoding="utf-8")


def run(chat=CHAT, **kw):
    read = lambda n: pd.read_csv(D / n, dtype=str, keep_default_na=False)
    msgs, _ = op.merge_chats([chat])
    returns = read("returns.csv")
    return od.build_orders(msgs, "Style Outlet", od.Catalog(read("catalog.csv")),
                           od.load_history(read("history.csv")), od.load_returns(returns),
                           upi="shop@upi", **kw)


def by_customer(orders):
    return {o["customer"]: o for o in orders}


def test_address_quality_good_and_bad():
    score, issues, city = od.address_quality("Flat 12, Green Park Extension, near metro station, New Delhi 110016", "110016")
    assert score == 100 and city == "new delhi" and issues == []
    score, issues, _ = od.address_quality("Kothrud, Mumbai 110016", "110016")
    assert score < od.GOOD_ADDRESS and any("does not look like Mumbai" in i for i in issues)
    assert od.address_quality("", "")[0] == 0


def test_catalog_match_is_forgiving_and_size_aware():
    cat = od.Catalog(pd.read_csv(D / "catalog.csv", dtype=str, keep_default_na=False))
    key, name = cat.match("track pants", "M")
    assert name == "Track Pants" and key == ("track pant", "M")
    assert cat.match("Cotton Shirts", "L")[0] is not None
    assert cat.match("Mystery Item", "M")[0] is None
    assert cat.needs_size("Cotton Shirt") and not cat.needs_size("Winter Scarf")


def test_sample_actions():
    o = by_customer(run())
    assert o["Aarav Mehta"]["action"] in {"Confirm COD, then ship", "Check duplicate"}
    assert o["Priya Sharma"]["action"] == "Ask customer"
    assert o["Rohan Verma"]["action"] == "Advance payment first" and o["Rohan Verma"]["risk_level"] == "High"
    assert o["Meera Joshi"]["action"] == "Fix address"
    assert o["Karan Malhotra"]["action"] == "Ask customer"
    assert o["Ishaan Khanna"]["action"] == "Ship" and o["Ishaan Khanna"]["risk_level"] == "Low"
    assert "Neha Gupta" not in o                      # only asked about timings


def test_duplicate_and_unsaved_contact():
    orders = run()
    dup = [o for o in orders if o["duplicate_of"]]
    assert len(dup) == 1 and dup[0]["action"] == "Check duplicate"
    scarf = [o for o in orders if o["customer"].startswith("+91")][0]
    assert scarf["phone"] == "+919000011122" and "your name for the parcel" in scarf["missing"]


def test_totals_and_cod_amount():
    o = by_customer(run())
    assert o["Aarav Mehta"]["total"] == 4497 and o["Aarav Mehta"]["cod_amount"] == 4497
    assert o["Priya Sharma"]["cod_amount"] == 0          # prepaid


def test_credit_balance_appears_in_message():
    ishaan = by_customer(run())["Ishaan Khanna"]
    assert ishaan["credit_balance"] == 1299 and "credit note balance of Rs 1,299" in ishaan["message"]


def test_high_risk_message_asks_advance_with_upi():
    msg = by_customer(run())["Rohan Verma"]["message"]
    assert "advance of Rs 200" in msg and "shop@upi" in msg


def test_oversell_is_flagged():
    chat = ("05/12/2026, 10:00 - A: Denim Jacket size L x 1\n05/12/2026, 10:01 - A: Address: 5 Park Road, near mall, Delhi 110001\n"
            "05/12/2026, 10:02 - A: 91111 22233 COD\n"
            "05/12/2026, 12:00 - B: Denim Jacket size L x 1\n05/12/2026, 12:01 - B: Address: 9 Lake Road, near gate, Delhi 110001\n"
            "05/12/2026, 12:02 - B: 92222 33344 COD\n")
    orders = run(chat)
    assert orders[0]["stock_flags"] == [] and orders[1]["action"] == "Check stock/catalog"
    assert "only 0 left" in orders[1]["stock_flags"][0]


def test_wa_link_encodes_message():
    link = od.wa_link("+919876501234", "Hi Rohan, ok?")
    assert link == "https://wa.me/919876501234?text=Hi%20Rohan%2C%20ok%3F" and od.wa_link("", "x") == ""


def test_courier_csv_only_contains_safe_orders():
    orders = run()
    ids = set(od.courier_csv(orders)["Order Id"])
    held = {o["order_id"] for o in orders if o["action"] in {"Ask customer", "Fix address", "Advance payment first", "Check duplicate"}}
    assert ids and not (ids & held)
    assert set(od.courier_csv(orders).columns) >= {"Order Id", "Customer mobile no", "Payment method", "Customer pincode", "COD Amount"}


def test_outputs_written(tmp_path):
    orders = run()
    summary = od.summarise(orders, [], 32)
    out = od.write_outputs(orders, summary, tmp_path / "desk.xlsx", od.returns_ledger(pd.read_csv(D / "returns.csv", dtype=str)))
    sheets = pd.read_excel(out, sheet_name=None, dtype=str)
    assert {"All orders", "Ready to ship", "Needs action", "Messages", "Stock alerts", "Returns ledger", "Summary"} <= set(sheets)
    assert (tmp_path / "courier_upload.csv").exists()
    assert summary["orders_found"] == 8


def test_no_history_or_catalog_still_works():
    msgs, _ = op.merge_chats([CHAT])
    orders = od.build_orders(msgs, "Style Outlet", od.Catalog(None), od.load_history(None), od.load_returns(None))
    assert len(orders) == 8 and all(o["total"] is None for o in orders)
