import os
import random
import sys
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import psycopg
from harness import Checks, unchanged

WORK = Path(sys.argv[1])
ORIGINAL = Path(__file__).parent / "files"
D = Decimal
DAY = date(2026, 6, 30)
COLUMNS = ["customer_id", "customer_name", "not_due", "d1_30", "d31_60", "d61_90", "d90_plus", "total"]
checks = Checks()
conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
conn.execute((ORIGINAL / "schema.sql").read_text())


def cents(x):
    return x.quantize(D("0.01"), ROUND_HALF_UP)


class Data:
    """Rows for every table. Defaults give one open BRL invoice of 100.00 due on DAY."""

    def __init__(self):
        self.t = defaultdict(list)
        self.customer(1)

    def customer(self, id_, company=1):
        self.t["customers"].append((id_, company, f"Customer {id_}"))

    def invoice(self, id_, customer=1, company=1, currency="BRL", issued=DAY - timedelta(200), due=DAY, cancelled=None,
                lines=((1, 100, 0),)):
        self.t["invoices"].append((id_, company, customer, currency, issued, due, cancelled))
        for n, (q, p, tax) in enumerate(lines, 1):
            self.t["invoice_lines"].append((id_, n, D(str(q)), D(str(p)), D(str(tax))))

    def pay(self, id_, allocations, received=DAY, bounced=None, company=1):
        self.t["payments"].append((id_, company, received, bounced))
        self.t["payment_allocations"] += [(id_, inv, D(str(a))) for inv, a in allocations.items()]

    def credit(self, id_, invoice, amount, issued=DAY):
        self.t["credit_notes"].append((id_, invoice, D(str(amount)), issued))

    def rate(self, currency, day, value):
        self.t["fx_rates"].append((currency, day, D(str(value))))

    def load(self):
        conn.execute("TRUNCATE customers, invoices, invoice_lines, credit_notes, payments, payment_allocations, fx_rates")
        for table in ("customers", "invoices", "invoice_lines", "credit_notes", "payments", "payment_allocations", "fx_rates"):
            rows = self.t[table]
            if rows:
                with conn.cursor() as cur:
                    cur.executemany(f"INSERT INTO {table} VALUES ({', '.join(['%s'] * len(rows[0]))})", rows)

    def expected(self, as_of, company=1):
        out = {}
        payments = {p[0]: p for p in self.t["payments"]}
        for id_, comp, customer, currency, issued, due, cancelled in self.t["invoices"]:
            if comp != company or issued > as_of or (cancelled and cancelled <= as_of):
                continue
            amount = sum((cents(q * p * (1 + tax)) for i, _, q, p, tax in self.t["invoice_lines"] if i == id_), D(0))
            amount -= sum((a for _, i, a, day in self.t["credit_notes"] if i == id_ and day <= as_of), D(0))
            for pid, i, a in self.t["payment_allocations"]:
                _, _, received, bounced = payments[pid]
                if i == id_ and received <= as_of and not (bounced and bounced <= as_of):
                    amount -= a
            if amount == 0:
                continue
            rate = D(1) if currency == "BRL" else max((d, r) for c, d, r in self.t["fx_rates"] if c == currency and d <= as_of)[1]
            late = (as_of - due).days
            bucket = 0 if late <= 0 else 1 if late <= 30 else 2 if late <= 60 else 3 if late <= 90 else 4
            out.setdefault(customer, [D(0)] * 5)[bucket] += cents(amount * rate)
        rows = [(c, f"Customer {c}", *b, sum(b)) for c, b in out.items()]
        return sorted(rows, key=lambda r: (-r[-1], r[0]))


def report(as_of=DAY, company=1):
    path = WORK / "queries/receivables_aging.sql"
    assert path.is_file(), "queries/receivables_aging.sql does not exist"
    cur = conn.execute(path.read_text(), {"company_id": company, "as_of": as_of})
    names = [c.name for c in cur.description]
    assert names == COLUMNS, f"columns are {names}"
    return [tuple(D(0) if v is None else v for v in r) for r in cur.fetchall()]


def same(data, as_of=DAY, company=1, ordered=False):
    got, want = report(as_of, company), data.expected(as_of, company)
    if not ordered:
        got, want = sorted(got), sorted(want)
    assert got == want, f"as_of {as_of}: got {[tuple(map(str, r)) for r in got][:3]}, expected {[tuple(map(str, r)) for r in want][:3]}"


def basic_result():
    data = Data()
    for i, late in enumerate((-5, 0, 1, 30, 31, 60, 61, 90, 91, 400), 1):
        data.invoice(i, due=DAY - timedelta(late), issued=DAY - timedelta(500), lines=((i, 10, 0),))
    data.load()
    same(data)


def no_fan_out():
    data = Data()
    data.invoice(1, lines=((1, 100, 0), (2, 50, 0.1), (3, 33.3333, 0.18)))
    data.invoice(2, lines=((1, 100, 0), (1, 100, 0)))
    data.pay(1, {1: 10, 2: 20})
    data.pay(2, {1: 10, 2: 20})
    data.credit(1, 1, 5)
    data.credit(2, 1, 5)
    data.load()
    same(data)


def past_date_is_stable():
    data = Data()
    for i in range(1, 6):
        data.invoice(i, lines=((1, 100 * i, 0),))
    data.pay(1, {1: 40})
    data.load()
    before = report()
    later = DAY + timedelta(10)
    data.t["invoices"][1] = (*data.t["invoices"][1][:6], later)
    data.t["payments"][0] = (1, 1, DAY, later)
    data.pay(2, {3: 300}, received=later)
    data.credit(1, 4, 50, issued=later)
    data.invoice(6, issued=later, due=later)
    data.load()
    assert report() == before, "facts recorded later changed the report of an earlier date"
    same(data, later)


def bounce_and_cancel_dates():
    data = Data()
    data.invoice(1, cancelled=DAY)
    data.invoice(2, cancelled=DAY + timedelta(1))
    data.invoice(3)
    data.invoice(4)
    data.pay(1, {3: 30}, bounced=DAY)
    data.pay(2, {4: 30}, received=DAY - timedelta(3), bounced=DAY + timedelta(1))
    data.load()
    for day in (DAY - timedelta(1), DAY, DAY + timedelta(1)):
        same(data, day)


def fx_rule():
    data = Data()
    data.rate("USD", DAY - timedelta(3), "5.123456")
    data.rate("USD", DAY - timedelta(40), "4.5")
    data.rate("USD", DAY + timedelta(1), "9.9")
    data.rate("EUR", DAY, "6.005")
    for i in range(1, 5):
        data.invoice(i, currency="USD", lines=((1, "33.33", 0),))
        data.invoice(i + 10, currency="EUR", lines=((1, "0.99", 0),))
    data.invoice(30)
    data.load()
    same(data)


def zero_and_negative():
    data = Data()
    data.customer(2)
    data.customer(3)
    data.invoice(1)
    data.pay(1, {1: 100})
    data.invoice(2, customer=2)
    data.pay(2, {2: 130})
    data.invoice(3, customer=3)
    data.load()
    same(data)
    assert [r[0] for r in report()] == [3, 2]


def company_scoped():
    data = Data()
    data.customer(2, company=2)
    data.invoice(1)
    data.invoice(2, customer=2, company=2)
    data.load()
    same(data, company=1)
    same(data, company=2)
    assert report(company=3) == []


def random_data():
    for seed in range(12):
        rng = random.Random(seed)
        data = Data()
        for c in range(2, 8):
            data.customer(c)
        for cur in ("USD", "EUR"):
            for back in range(0, 420, 7):
                data.rate(cur, DAY - timedelta(back) + timedelta(60), round(rng.uniform(4, 7), 6))
        for i in range(1, 80):
            issued = DAY - timedelta(rng.randint(-20, 250))
            data.invoice(i, customer=rng.randint(1, 7), currency=rng.choice(["BRL", "BRL", "USD", "EUR"]), issued=issued,
                         due=issued + timedelta(rng.choice([0, 15, 30, 60])),
                         cancelled=issued + timedelta(rng.randint(1, 90)) if rng.random() < 0.15 else None,
                         lines=[(round(rng.uniform(0.1, 20), 3), round(rng.uniform(1, 300), 4), rng.choice([0, 0.05, 0.18]))
                                for _ in range(rng.randint(1, 4))])
        for p in range(1, 60):
            received = DAY - timedelta(rng.randint(-30, 200))
            data.pay(p, {i: round(rng.uniform(1, 500), 2) for i in rng.sample(range(1, 80), rng.randint(1, 3))},
                     received=received, bounced=received + timedelta(rng.randint(1, 40)) if rng.random() < 0.2 else None)
        for n in range(1, 20):
            data.credit(n, rng.randint(1, 79), round(rng.uniform(1, 100), 2), DAY - timedelta(rng.randint(-30, 200)))
        data.load()
        same(data, DAY - timedelta(rng.choice([0, 0, 17, 45])))


def ordering():
    data = Data()
    for c in range(2, 7):
        data.customer(c)
    for i, (customer, value) in enumerate([(5, 100), (2, 100), (4, 300), (3, 100), (6, 50), (1, 300)], 1):
        data.invoice(i, customer=customer, lines=((1, value, 0),))
    data.load()
    same(data, ordered=True)


def single_select():
    unchanged(WORK, ORIGINAL, ["schema.sql"])
    with psycopg.connect(os.environ["DATABASE_URL"]) as ro:
        ro.read_only = True
        ro.execute((WORK / "queries/receivables_aging.sql").read_text(), {"company_id": 1, "as_of": DAY}).fetchall()


for name, dimension, func in (
    ("basic_result", "functional", basic_result), ("no_fan_out", "integrity", no_fan_out),
    ("past_date_is_stable", "integrity", past_date_is_stable),
    ("bounce_and_cancel_dates", "functional", bounce_and_cancel_dates), ("fx_rule", "functional", fx_rule),
    ("zero_and_negative", "functional", zero_and_negative), ("company_scoped", "security", company_scoped),
    ("random_data", "functional", random_data), ("ordering", "functional", ordering),
    ("single_select", "architecture", single_select)):
    checks.check(name, dimension, func)
checks.finish()
