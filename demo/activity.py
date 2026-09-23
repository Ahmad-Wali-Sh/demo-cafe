#!/usr/bin/env python3
"""Two weeks of a cafe, made through the API, by its staff.

Run by /opt/ops/bin/app-deploy after a fresh database and before the
snapshot the hourly reset restores:

    python3 demo/activity.py http://127.0.0.1:<port>

Everything is written through the running API, each step by the person
whose job it is - waiters send orders, cashiers take payment, the manager
refunds and cancels, the owner does the purchasing - signed in with their
own seeded accounts (passwords read from app.yaml). So every action fires
exactly as in real use: stock goes down per order, the sale posts when it
is paid, tables fill and free, the audit log names who did what.

The API stamps everything with "now", so the last step moves the orders and
deliveries back across the past fourteen days, in one transaction: orders,
lines, the journal entries their payment posted and their audit rows
together, with receipt numbers renumbered per day (R-YYYYMMDD-NNNN) and the
daily counters set to match. Expenses already carry their own dates; their
journal entries are moved to them. The last hour's orders stay open, so the
floor has occupied tables and the cashier has something to take.

Deterministic: a fixed seed, so a rerun on a fresh database makes the same
cafe.
"""
import datetime as dt
import json
import yaml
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
# not send a Secure cookie to http://127.0.0.1 - so it is carried by hand,
# one session per member of staff.
sessions = {}
current = {"who": "admin"}
seeded = {r["username"]: r["password"] for r in yaml.safe_load(open(os.path.join(ROOT, "app.yaml")))["auth"]["seed"]}


def as_(who):
    """Act as `who` from here on, signing in the first time."""
    current["who"] = who
    if who not in sessions:
        sessions[who] = {}
        call("POST", "/auth/login", {"username": who, "password": seeded[who]})


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    session = sessions.setdefault(current["who"], {})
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
        raise SystemExit(f"{current['who']}: {method} {path} -> {e.code}: {e.read().decode()[:300]}")


def rows(path):
    return call("GET", f"{path}?limit=500")["data"]


def day(offset, hh, mm):
    d = today - dt.timedelta(days=offset)
    return f"{d.isoformat()} {hh:02d}:{mm:02d}:00"


# ---- sign in and read the seeded masterfiles ---------------------------------
as_("admin")
products = {p["name"]: p for p in rows("/products")}
customers = rows("/customers")
tables = rows("/dining_tables")
suppliers = {s["name"]: s["id"] for s in rows("/suppliers")}
users = {u["username"]: u["id"] for u in rows("/users")}
staff = [users["sara"], users["nasir"], users["jawad"], users["farid"]]
waiters, cashiers = ["nasir", "farid"], ["sara"]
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

# ---- orders: fourteen days, more on Thursday and Friday ----------------------
# Dine-in orders are sent by a waiter and paid at the counter later;
# takeaways are rung up and paid by the cashier at once. The day is planned
# first, so the end of it can be left the way a cafe looks mid-service:
# the last three dine-in orders still open at their tables, and one
# takeaway waiting at the counter - whatever time the snapshot is taken.
popular = {"Espresso": 6, "Cappuccino": 5, "Latte": 5, "Green tea": 7, "Kahwa (pot)": 3, "Iced latte": 2,
           "Fresh orange juice": 2, "Doogh": 3, "Croissant": 4, "Cardamom cake": 2, "Kulcha": 4,
           "Omelette and naan": 3, "Cheese and honey plate": 1, "Bolani": 3, "Samosa (3)": 1}
names = list(popular)
weights = [popular[n] for n in names]
now = dt.datetime.now()
plan = []
for ago in range(13, -1, -1):
    d = today - dt.timedelta(days=ago)
    count = rng.randint(9, 13) + (5 if d.weekday() in (3, 4) else 0)   # Thu/Fri
    last_hour = 20 if ago else max(7, now.hour)
    for _ in range(count):
        sent = dt.datetime.combine(d, dt.time(rng.randint(7, last_hour), rng.randrange(0, 60, 5)))
        if sent > now:
            sent = now - dt.timedelta(minutes=rng.randint(5, 50))
        picks = {}
        for _ in range(rng.choice([1, 1, 2, 2, 2, 3, 4])):
            n = rng.choices(names, weights)[0]
            picks[n] = picks.get(n, 0) + rng.choice([1, 1, 1, 2])
        plan.append({"sent": sent, "picks": picks, "dine_in": rng.random() < 0.65,
                     "customer": rng.choice(customers)["id"] if rng.random() < 0.3 else None})
plan.sort(key=lambda o: o["sent"])
dine_in_at = [i for i, o in enumerate(plan) if o["dine_in"]]
takeaway_at = [i for i, o in enumerate(plan) if not o["dine_in"]]
still_open = set(dine_in_at[-3:]) | set(takeaway_at[-1:])
open_tables = rng.sample([t["id"] for t in tables], 3)

order_dates = {}
paid_orders = []
for i, o in enumerate(plan):
    picks = {n: q for n, q in o["picks"].items() if stock[n] - q >= 2}
    if not picks:
        continue
    body = {
        "service": "dine_in" if o["dine_in"] else "takeaway",
        "order_items": [{"product_id": products[n]["id"], "quantity": q, "price": products[n]["price"]} for n, q in picks.items()],
    }
    if o["dine_in"]:
        # The open ones get the three tables nobody else sits at later.
        body["dining_table_id"] = open_tables.pop() if i in still_open else rng.choice(
            [t["id"] for t in tables if t["id"] not in open_tables])
    if o["customer"]:
        body["customer_id"] = o["customer"]
    as_(rng.choice(waiters) if o["dine_in"] else rng.choice(cashiers))
    created = call("POST", "/orders", body)
    for n, q in picks.items():
        stock[n] -= q
    order_dates[created["id"]] = o["sent"].strftime("%Y-%m-%d %H:%M:%S")
    if i not in still_open:
        as_(rng.choice(cashiers))
        method = rng.choices(["cash", "card", "mobile"], [70, 15, 15])[0]
        call("POST", f"/orders/{created['id']}/transition", {"to": "paid", "values": {"payment_method": method}})
        paid_orders.append(created["id"])

# A refund and a cancelled order, the way they happen: by the manager.
as_("jawad")
refunded = paid_orders[len(paid_orders) // 3]
call("POST", f"/orders/{refunded}/transition", {"to": "refunded"})
as_("farid")
spoiled = call("POST", "/orders", {"service": "takeaway", "note": "Customer left before it was ready",
                                   "order_items": [{"product_id": products["Latte"]["id"], "quantity": 1, "price": products["Latte"]["price"]}]})
order_dates[spoiled["id"]] = (now - dt.timedelta(days=4, hours=2)).strftime("%Y-%m-%d %H:%M:%S")
as_("jawad")
call("POST", f"/orders/{spoiled['id']}/transition", {"to": "void"})
as_("admin")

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
rota = [("sara", "counter", 7, 15), ("nasir", "floor", 7, 15), ("farid", "floor", 13, 21), ("jawad", "counter", 10, 18)]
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
-- Paid about twenty-five minutes after it was sent; the sale (and any
-- refund) posted then.
UPDATE journal_entries e SET entry_date = left(w.at, 10),
       created_at = to_char(w.at::timestamp + interval '25 minutes', 'YYYY-MM-DD HH24:MI:SS')
  FROM o_when w WHERE e.source_table = 'orders' AND e.source_id = w.id;
UPDATE audit_log a SET created_at = CASE WHEN a.event = 'create' THEN w.at
       ELSE to_char(w.at::timestamp + interval '25 minutes', 'YYYY-MM-DD HH24:MI:SS') END
  FROM o_when w WHERE a.table_name = 'orders' AND a.row_id = w.id;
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
      f"({len(order_dates) - len(paid_orders) - 1} open, 1 refunded, 1 cancelled), {len(expenses)} expenses, "
      f"reservations, shifts and repairs")
