# WhatsApp order desk

Turns exported WhatsApp order chats into a plan for the day: what to ship, what to confirm, what to hold and why. It checks every address, scores the risk of a cash-on-delivery (COD) parcel coming back, watches your stock, and writes a message for each customer that you send with one tap.

It runs on your own computer. No WhatsApp API, no monthly fee, no per-message charge.

All data in this repository is fictional.

## The problem it targets

Small sellers in India take orders in chats and then retype them. The costly part comes after the order:

- COD parcels are returned far more often than prepaid ones. One logistics vendor reports about 37.5% RTO (return to origin) for COD against about 5.3% for prepaid (ClickPost, FY2026).
- Address failures are a large share of RTOs (18 to 26% in the same report), and many written pincodes are wrong.
- Confirming a COD order before shipping is the most-cited habit for cutting returns.
- Chat tools such as Interakt and WATI start around Rs 2,700 a month and work through the official WhatsApp API, so they cannot read the chats of a seller who uses the normal WhatsApp Business app on a phone.

These figures come from vendor reports; treat them as indicative.

## What it does

| Step | Result |
| --- | --- |
| Reads one or more chat exports | Items, size, quantity, phone, address, pincode, payment mode. Unsaved contacts (shown as numbers) are handled. |
| Scores the address (0 to 100) | Flags a missing house number, locality, landmark or pincode, and a pincode that does not match the city (for example a Delhi pincode with Mumbai). |
| Reads your catalog | Price, order total, COD amount. Flags items not in the catalog and sizes you have run out of, in order. |
| Scores COD risk | Low, Medium or High from payment mode, order value, address quality, first-time buyer, earlier refusals and RTO-heavy pincodes in your history file. |
| Spots duplicates | Same phone and same items within 48 hours. |
| Reads your returns file | Credit-note balance and earlier returns per customer, shown in the message and the ledger. |
| Picks one action per order | Ship, Confirm COD then ship, Ship after payment check, Ask customer, Fix address, Advance payment first, Check duplicate, Check stock/catalog. |
| Writes the message | Asks only for what is missing, or asks for COD confirmation, or asks a high-risk order for a small advance by UPI. Each has a `wa.me` link that opens WhatsApp with the text filled in. |
| Exports | An Excel workbook and `courier_upload.csv` containing only orders that are safe to book. |

## Example (the sample chat)

32 messages, 8 orders:

| Customer | Order | Action | Why |
| --- | --- | --- | --- |
| Aarav Mehta | 2 shirts, 1 jacket, COD, Rs 4,497 | Confirm COD, then ship | High value, but earlier deliveries |
| Priya Sharma | Hoodie and track pants, UPI | Ask customer | No pincode, no sizes |
| Rohan Verma | 3 polo T-shirts, COD, Rs 1,797 | Advance payment first | Refused a parcel before |
| Unsaved number | Winter scarf, COD | Ask customer | No name for the parcel |
| Meera Joshi | 2 linen shirts, COD | Fix address | No house number; Delhi pincode with Mumbai |
| Karan Malhotra | Kurta set | Ask customer | No phone, address, size or payment mode |
| Ishaan Khanna | Chino pants, COD, Rs 1,299 | Ship | Complete address; delivered twice before |
| Aarav Mehta (next day) | Same items again | Check duplicate | Repeat of the first order |

Neha Gupta only asked about shop timings, so she is not counted as an order.

## Run it

```bash
pip install -r requirements.txt
python order_desk.py sample_data/sample_chat.txt --shop "Style Outlet" \
    --catalog sample_data/catalog.csv --history sample_data/history.csv \
    --returns sample_data/returns.csv --upi styleoutlet@upi --out output/order_desk.xlsx
python -m pytest -q        # 33 tests
```

Only the chat file is required. Every other input is optional.

In WhatsApp: open the chat, tap the menu, choose Export chat, Without media. WhatsApp silently cuts an export at 40,000 messages (10,000 with media), so export long chats month by month and pass all the files together. Repeated messages are merged, and the tool warns when a file looks cut off.

## Input files

| File | Columns |
| --- | --- |
| `catalog.csv` | `item,size,price,stock` (leave size blank for one-size items) |
| `history.csv` | `phone,outcome,pincode,date` where outcome is `delivered`, `rto` or `refused` |
| `returns.csv` | `phone,date,type,item,size,reason,status,credit_note_amount,credit_used` |

## Options

`--cod-limit` (default 1500) sets the COD value above which risk rises. `--advance` (default 200) is the advance asked from High-risk COD orders. `--upi` puts your UPI id in that message.

## Limits

- It is rule-based. Unusual wording can be missed, which is why nothing is guessed: missing details become a follow-up message.
- It cannot check that a pincode is serviceable by your courier or that an address truly exists. It checks completeness and that the pincode prefix fits the city for about twenty major cities.
- The risk score is a simple points system, not a trained model. Tune it with your own history file.
- `courier_upload.csv` uses column names modelled on Velocity's bulk upload. Check them against your courier's current template before uploading.
- "Prepaid" means the customer said they paid. It does not verify the payment.
- Instagram DMs have no one-tap export. Paste them into a text file in the same `date, time - name: message` layout.
- Stock is counted only within the chats you give it. Keep your own stock sheet as the source of truth.

## Files

| File | Purpose |
| --- | --- |
| `order_parser.py` | Reads chats and extracts order details |
| `order_desk.py` | Scoring, catalog, history, messages, exports and the command line |
| `sample_data/` | Fictional chat, catalog, history and returns files |
| `tests/` | 33 automated tests |

## Licence

MIT
