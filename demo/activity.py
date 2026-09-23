#!/usr/bin/env python3
"""Two weeks of a cafe, made through the API.

Run by /opt/ops/bin/app-deploy after a fresh database and before the
snapshot the hourly reset restores:

    python3 demo/activity.py http://127.0.0.1:<port>

Everything is written through the running API as the demo admin, so every
action fires exactly as in real use: stock goes down per sale and up per
delivery, each sale and expense posts to the ledger, low stock raises
notifications, the audit log records it all.

The API stamps everything with "now", so the last step moves the sales and
deliveries back across the past fourteen days, in one transaction: the
orders, their lines, their journal entries and audit rows together, with
receipt numbers renumbered per day (R-YYYYMMDD-NNNN) and the daily counters
set to match. Expenses already carry their own dates; their journal entries
are moved to them.

Deterministic: a fixed seed, so a rerun on a fresh database makes the same
cafe.
"""
import datetime as dt
import json
import os
import random
import subprocess
import sys
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:4100").rstrip("/") + "/api"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
rng = random.Random(20260923)
today = dt.date.today()

# The session cookie is Secure (NODE_ENV=production), and a cookie jar will
# not send a Secure cookie to http://127.0.0.1 - so it is carried by hand.
session = {}


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if session:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in session.items())
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            for c in r.headers.get_all("Set-Cookie") or []:
                k, v = c.split(";", 1)[0].split("=", 1)
                session[k.strip()] = v
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {path} -> {e.code}: {e.read().decode()[:300]}")


def rows(path):
    return call("GET", f"{path}?limit=500")["data"]


def day(offset, hh, mm):
    d = today - dt.timedelta(days=offset)
    return f"{d.isoformat()} {hh:02d}:{mm:02d}:00"


# ---- sign in and read the seeded masterfiles ---------------------------------
call("POST", "/auth/login", {"username": "admin", "password": "admin$8"})
products = {p["name"]: p for p in rows("/products")}
customers = rows("/customers")
tables = rows("/dining_tables")
suppliers = {s["name"]: s["id"] for s in rows("/suppliers")}
users = {u["username"]: u["id"] for u in rows("/users")}
staff = [users["sara"], users["nasir"], users["jawad"]]
stock = {name: p["stock"] for name, p in products.items()}

# ---- deliveries: (days ago, supplier, [(item, qty)], final status) -----------
deliveries = [
    (12, "Kabul Coffee Roasters", [("Espresso", 150), ("Cappuccino", 120), ("Kahwa (pot)", 60)], "received"),
    (9,  "Herat Bakery",          [("Croissant", 80), ("Kulcha", 120), ("Cardamom cake", 50)], "received"),
    (5,  "Green Valley Dairy",    [("Latte", 120), ("Iced latte", 60), ("Doogh", 60), ("Cheese and honey plate", 20)], "received"),
    (1,  "Herat Bakery",          [("Croissant", 60), ("Kulcha", 80)], "ordered"),
    (0,  "Kabul Coffee Roasters", [("Espresso", 100)], "draft"),
]
po_dates = {}
for ago, supplier, lines, status in deliveries:
    po = call("POST", "/purchase_orders", {
        "supplier_id": suppliers[supplier],
        "expected_on": (today - dt.timedelta(days=ago) + dt.timedelta(days=1)).isoformat(),
        "purchase_lines": [{"product_id": products[n]["id"], "quantity": q, "unit_cost": products[n]["cost"]} for n, q in lines],
    })
    for n, q in lines:
        stock[n] += q
    for step in {"draft": [], "ordered": ["ordered"], "received": ["ordered", "received"]}[status]:
        call("POST", f"/purchase_orders/{po['id']}/transition", {"to": step})
    po_dates[po["id"]] = day(ago, 10, 15)

# ---- sales: fourteen days, more on Thursday and Friday -----------------------
popular = {"Espresso": 6, "Cappuccino": 5, "Latte": 5, "Green tea": 7, "Kahwa (pot)": 3, "Iced latte": 2,
           "Fresh orange juice": 2, "Doogh": 3, "Croissant": 4, "Cardamom cake": 2, "Kulcha": 4,
           "Omelette and naan": 3, "Cheese and honey plate": 1, "Bolani": 3, "Samosa (3)": 1}
names = list(popular)
weights = [popular[n] for n in names]
order_dates = {}
receipts_by_day = {}
for ago in range(13, -1, -1):
    d = today - dt.timedelta(days=ago)
    count = rng.randint(9, 13) + (5 if d.weekday() in (3, 4) else 0)   # Thu/Fri
    last_hour = 20
    if ago == 0:                    # today is still going: nothing after now
        last_hour = dt.datetime.now().hour - 1
        count = min(count, max(0, (last_hour - 6) * 2))
    if last_hour < 7:
        continue
    times = sorted((rng.randint(7, last_hour), rng.randrange(0, 60, 5)) for _ in range(count))
    for hh, mm in times:
        picks = {}
        for _ in range(rng.choice([1, 1, 2, 2, 2, 3, 4])):
            n = rng.choices(names, weights)[0]
            picks[n] = picks.get(n, 0) + rng.choice([1, 1, 1, 2])
        picks = {n: q for n, q in picks.items() if stock[n] - q >= 2}
        if not picks:
            continue
        dine_in = rng.random() < 0.65
        body = {
            "service": "dine_in" if dine_in else "takeaway",
            "payment_method": rng.choices(["cash", "card", "mobile"], [70, 15, 15])[0],
            "served_by_id": rng.choice(staff),
            "order_items": [{"product_id": products[n]["id"], "quantity": q, "price": products[n]["price"]} for n, q in picks.items()],
        }
        if dine_in:
            body["dining_table_id"] = rng.choice(tables)["id"]
        if rng.random() < 0.3:
            body["customer_id"] = rng.choice(customers)["id"]
        o = call("POST", "/orders", body)
        for n, q in picks.items():
            stock[n] -= q
        order_dates[o["id"]] = day(ago, hh, mm)

# One refund, the way it happens: a manager reverses a paid order.
refunded = sorted(order_dates)[len(order_dates) // 3]
call("POST", f"/orders/{refunded}/transition", {"to": "refunded"})

# ---- expenses, on their own dates --------------------------------------------
first = today.replace(day=1)
prev = (first - dt.timedelta(days=1)).replace(day=1)
expenses = [
    (prev, "Shop rent", 18000, "rent", None),
    (first, "Shop rent", 18000, "rent", None),
    (prev + dt.timedelta(days=4), "Electricity", 3200, "utilities", None),
    (prev + dt.timedelta(days=18), "Generator diesel", 2400, "utilities", None),
    (first + dt.timedelta(days=min(4, (today - first).days)), "Electricity", 3400, "utilities", None),
    (prev + dt.timedelta(days=27), "Staff wages", 42000, "wages", None),
    (today - dt.timedelta(days=11), "Cups, lids and napkins", 1800, "supplies", "Herat Bakery"),
    (today - dt.timedelta(days=6), "Cleaning supplies", 900, "supplies", None),
    (today - dt.timedelta(days=3), "Espresso machine descaler", 650, "supplies", "Kabul Coffee Roasters"),
    (today - dt.timedelta(days=2), "Water delivery", 500, "other", None),
]
for d, desc, amount, cat, sup in expenses:
    if d > today:
        continue
    e = {"date": d.isoformat(), "description": desc, "amount": amount, "category": cat}
    if sup:
        e["supplier_id"] = suppliers[sup]
    call("POST", "/expenses", e)

# ---- reservations: some done, some tonight, some coming ---------------------
def at(offset_days, hh, mm=0):
    return f"{(today + dt.timedelta(days=offset_days)).isoformat()} {hh:02d}:{mm:02d}:00"

for off, hh, party, status, table in [(-6, 19, 4, "seated", "T5"), (-3, 20, 2, "no_show", "T2"), (-1, 13, 6, "seated", "T8"),
                                      (0, 19, 5, "confirmed", "T5"), (0, 20, 2, "pending", "T1"), (1, 12, 3, "confirmed", "T4"),
                                      (2, 19, 8, "pending", "T8"), (4, 18, 4, "confirmed", "T6")]:
    call("POST", "/reservations", {"starts_at": at(off, hh), "party_size": party, "status": status,
                                   "customer_id": rng.choice(customers)["id"],
                                   "dining_table_id": next(t["id"] for t in tables if t["name"] == table)})

# ---- shifts: this week and next ------------------------------------------------
rota = [("sara", "counter", 7, 15), ("nasir", "floor", 13, 21), ("jawad", "floor", 10, 18)]
for off in range(-3, 8):
    for who, station, start, end in rota:
        if (off + len(who)) % 7 == 0:       # a day off each
            continue
        call("POST", "/shifts", {"staff_id": users[who], "station": station,
                                 "starts_at": at(off, start), "ends_at": at(off, end)})

# ---- upkeep ----------------------------------------------------------------------
for subject, details, priority, cost, path in [
    ("Espresso machine losing pressure", "Group head 2 drips and the shot runs fast.", "high", 3500, ["triage", "in_progress", "waiting_parts"]),
    ("Terrace umbrella torn", "", "normal", 0, ["triage"]),
    ("Fridge door seal", "Cold drinks fridge does not close fully.", "urgent", 800, ["triage", "in_progress", "done"]),
    ("Replace a chair leg at T3", "", "low", 0, []),
]:
    m = call("POST", "/maintenance", {"subject": subject, "details": details, "priority": priority,
                                      "cost": cost, "reported_by_id": rng.choice(staff)})
    for step in path:
        call("POST", f"/maintenance/{m['id']}/transition", {"to": step})

# ---- move sales and deliveries back to the days they happened -----------------
def values(pairs):
    return ",\n".join(f"({i}, '{t}')" for i, t in sorted(pairs.items()))

sql = f"""
BEGIN;
CREATE TEMP TABLE o_when (id int PRIMARY KEY, at text) ON COMMIT DROP;
INSERT INTO o_when VALUES {values(order_dates)};
CREATE TEMP TABLE p_when (id int PRIMARY KEY, at text) ON COMMIT DROP;
INSERT INTO p_when VALUES {values(po_dates)};

UPDATE orders o SET created_at = w.at, updated_at = w.at FROM o_when w WHERE o.id = w.id;
UPDATE order_items l SET created_at = w.at, updated_at = w.at FROM o_when w WHERE l.order_id = w.id;
UPDATE journal_entries e SET entry_date = left(w.at, 10), created_at = w.at
  FROM order_items l JOIN o_when w ON w.id = l.order_id
  WHERE e.source_table = 'order_items' AND e.source_id = l.id;
UPDATE audit_log a SET created_at = w.at FROM o_when w WHERE a.table_name = 'orders' AND a.row_id = w.id AND a.event = 'create';
UPDATE audit_log a SET created_at = w.at FROM order_items l JOIN o_when w ON w.id = l.order_id
  WHERE a.table_name = 'order_items' AND a.row_id = l.id;

UPDATE purchase_orders p SET created_at = w.at FROM p_when w WHERE p.id = w.id;
UPDATE purchase_lines l SET created_at = w.at, updated_at = w.at FROM p_when w WHERE l.purchase_order_id = w.id;
UPDATE journal_entries e SET entry_date = left(w.at, 10), created_at = w.at
  FROM purchase_lines l JOIN p_when w ON w.id = l.purchase_order_id
  WHERE e.source_table = 'purchase_lines' AND e.source_id = l.id;

UPDATE journal_entries e SET entry_date = x.date, created_at = x.date || ' 10:00:00'
  FROM expenses x WHERE e.source_table = 'expenses' AND e.source_id = x.id;
UPDATE expenses SET created_at = date || ' 10:00:00';

-- Receipt numbers follow the day: two passes, because receipt_no is unique.
CREATE TEMP TABLE renum ON COMMIT DROP AS
  SELECT id, 'R-' || replace(left(created_at, 10), '-', '') || '-' ||
         lpad(row_number() OVER (PARTITION BY left(created_at, 10) ORDER BY created_at, id)::text, 4, '0') AS no
  FROM orders;
UPDATE orders o SET receipt_no = 'tmp-' || o.id FROM renum r WHERE o.id = r.id;
UPDATE orders o SET receipt_no = r.no FROM renum r WHERE o.id = r.id;
DELETE FROM sequences WHERE key = 'orders.receipt_no';
INSERT INTO sequences (key, period, value)
  SELECT 'orders.receipt_no', left(created_at, 10), count(*) FROM orders GROUP BY 1, 2;
COMMIT;
"""
env_file = os.path.join(ROOT, ".env")
url = next(l.split("=", 1)[1].strip() for l in open(env_file) if l.startswith("DATABASE_URL="))
subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "--dbname", url], input=sql, text=True,
               check=True, stdout=subprocess.DEVNULL)

print(f"demo activity: {len(po_dates)} purchase orders, {len(order_dates)} orders over 14 days "
      f"(1 refunded), {len(expenses)} expenses, reservations, shifts and repairs")
