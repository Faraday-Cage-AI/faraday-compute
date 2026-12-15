"""Dated retrieval tasks built from fictional records in an in-memory database."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass

from .environment_data import group_partition
from .environment_models import EnvironmentSpec
from .learning_models import Contract, Name
from .source_data import encode, jsonl, sha

DATES = ("2026-11-15", "2026-12-15")
COMPANIES = 24
SEED = "company-v1"


class CompanyExample(Contract):
    project: Name = "company-example"


@dataclass(frozen=True)
class Measure:
    sql: str
    questions: tuple[str, str, str]


# Reviewed queries only. Neither the API caller nor a model supplies SQL.
MEASURES = {
    "engineers": Measure(
        "SELECT count(*) FROM staff WHERE team = 'engineering' AND kind = 'employee'",
        (
            "How many engineers work at our company?",
            "What is the headcount in engineering?",
            "How many people do we employ on the engineering team?",
        ),
    ),
    "employees": Measure(
        "SELECT count(*) FROM staff WHERE kind = 'employee'",
        (
            "How many employees do we have across all teams?",
            "What is our company-wide employee headcount?",
            "How many people are on payroll excluding contractors?",
        ),
    ),
    "open_orders": Measure(
        "SELECT count(*) FROM orders",
        (
            "How many orders are still open?",
            "How many orders have yet to ship?",
            "Count outstanding orders, including those due later.",
        ),
    ),
    "overdue_units": Measure(
        "SELECT coalesce(sum(units), 0) FROM orders WHERE due < ?",
        (
            "How many units are overdue for shipment?",
            "How many units are on open orders past their due date?",
            "Sum the unshipped units whose promised ship date has passed.",
        ),
    ),
}

# Vary the wording independently of the records. These phrases are for training only.
TRAIN_VARIANTS = {
    "engineers": (
        "Give me engineering headcount excluding contractors.",
        "How many engineers are employees here?",
        "Count the staff working in engineering.",
        "What is the size of engineering without contractors?",
        "Find the employee total for engineering.",
        "What is the engineering department's payroll headcount?",
        "How many engineers are employed here?",
    ),
    "employees": (
        "What is our total headcount?",
        "How many workers are on the company payroll?",
        "Count all current employees, leaving out contractors.",
        "How many staff members do we employ?",
        "What is our total workforce excluding contractors?",
        "Give me employee numbers for the whole business.",
        "Across all departments, what is our staff count?",
    ),
    "open_orders": (
        "How many orders await fulfillment?",
        "What is the count of open sales orders?",
        "How many orders have we received but not yet shipped or cancelled?",
        "Give me our backlog in orders.",
        "Count pending orders regardless of due date.",
        "How many orders remain to be dispatched?",
        "How many active orders are awaiting delivery to the carrier?",
    ),
    "overdue_units": (
        "How many units remain to ship after their deadline?",
        "What quantity is on past-due shipments?",
        "Count overdue items across all outstanding orders.",
        "Add up the units that are late leaving the warehouse.",
        "What is the late order backlog in units?",
        "How many products missed their promised ship date?",
        "Give me the total overdue quantity awaiting dispatch.",
    ),
}

DESCRIPTION = (
    "Read one measure for the selected company. Use as_of in YYYY-MM-DD and metric equal to "
    "engineers, employees, open_orders or overdue_units. Headcounts exclude contractors. "
    "Orders close on shipment or cancellation. Units due today are on time."
)


def _snapshot(company: int, date: str):
    """Materialize only facts visible on this date. Intervals are [start, end)."""
    staff = []
    orders = []
    # One employee leaves on the same day that four start in the preview company.
    engineers = 100 if company == 1 else 23 + (company * 31) % 117
    hires = 4 if company == 1 else (company * 5) % 8
    for i in range(engineers + hires):
        hired = "2026-10-01" if i < engineers else DATES[1]
        ended = DATES[1] if i < company % 6 else None
        if hired <= date and (ended is None or date < ended):
            staff.append((i, "engineering", "employee"))
    # Extra hires and departures vary independently of the overall company size.
    for i in range(12 + company * 3 + (company % 4 if date == DATES[1] else 0)):
        staff.append((1000 + i, "operations", "employee"))
    for i in range(3 + company % 7):
        staff.append((2000 + i, "engineering", "contractor"))
    for i in range(17 + company):
        placed = DATES[1] if i % 7 == 0 and i % 4 != 1 and i % 6 != 2 else "2026-11-01"
        shipped = DATES[1] if i % 4 == 1 else None
        cancelled = DATES[0] if i % 6 == 2 else None
        due = max(placed, ("2026-11-12", DATES[0], "2026-12-01", DATES[1], "2027-01-03")[i % 5])
        if placed <= date and all(end is None or end > date for end in (shipped, cancelled)):
            orders.append((i, 1 + (17 * i + company) % 37, due))
    digest = sha(encode([SEED, company, date, staff, orders]))
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE staff (id INTEGER PRIMARY KEY, team TEXT, kind TEXT)")
        db.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, units INTEGER, due TEXT)")
        db.executemany("INSERT INTO staff VALUES (?, ?, ?)", staff)
        db.executemany("INSERT INTO orders VALUES (?, ?, ?)", orders)
        db.execute("PRAGMA query_only = ON")
        answers = {
            name: db.execute(m.sql, (date,) if "?" in m.sql else ()).fetchone()[0]
            for name, m in MEASURES.items()
        }
    return digest, answers


def preview():
    points = []
    for date in DATES:
        _, answers = _snapshot(1, date)
        points.append({"date": date, "value": answers["engineers"]})
    return {
        "question": MEASURES["engineers"].questions[0],
        "points": points,
        "companies": COMPANIES,
        "tasks": COMPANIES * len(DATES) * len(MEASURES),
    }


def company_example(tenant: str, project: str):
    """Build from fixed recipes only. Keep all dates for one firm in one partition."""
    spec = EnvironmentSpec(
        name="company-snapshots",
        source_ref="synthetic://faraday/company-v1/2026-11-15/2026-12-15",
        evidence_kind="synthetic",
        split_seed=SEED,
        policy={
            "tenant": tenant,
            "project": project,
            "principals": ["fixture-reviewer"],
            "allowed_uses": ["training", "evaluation"],
            "rights_ref": "Fictional staff and orders generated locally",
            "approved_by": "fixture-reviewer",
        },
    )
    tasks = []
    training_index = 0
    for company in range(COMPANIES):
        group = f"company-{company:02d}"
        # Keep each wording family in a separate split using the environment's split rule.
        wording = ("train", "dev", "test").index(group_partition(spec, group))
        for date in DATES:
            digest, answers = _snapshot(company, date)
            for name, metric in MEASURES.items():
                question = metric.questions[wording]
                if wording == 0:
                    variants = (question, *TRAIN_VARIANTS[name])
                    question = variants[training_index % len(variants)]
                tasks.append(
                    {
                        "id": f"{group}-{date}-{name}",
                        "group": group,
                        "input": f"Company {company:02d} as of {date}. {question} "
                        "Return only the whole number.",
                        "expected": str(answers[name]),
                        "metric": "exact_match",
                        "approved": True,
                        "review_ref": f"{SEED}/{date}/{digest}/{name}",
                        "calls": [
                            {
                                "name": "company.measure",
                                "description": DESCRIPTION,
                                "arguments": {"as_of": date, "metric": name},
                                "result": {"as_of": date, "value": answers[name]},
                            }
                        ],
                    }
                )
        if wording == 0:
            training_index += 1
    return spec, jsonl(tasks).decode()
