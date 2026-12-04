"""'About 750 students × GH₵ 65 = GH₵ 48,750 per year on the Yearly plan' (screen 12).

Pure Python. Prices are the published ones on the website (GH₵ 25 per student per term,
GH₵ 65 per student per year). TODO(phase-9): read them from the Plans in billing.
"""

from dataclasses import dataclass

# A typical head count for each band the form offers.
TYPICAL_STUDENTS = {
    "under-200": 150,
    "200-499": 350,
    "500-999": 750,
    "1000-1999": 1500,
    "2000-plus": 2500,
}

PLAN_PRICES = {
    "term": (25, "term", "Term plan"),
    "yearly": (65, "year", "Yearly plan"),
}


@dataclass(frozen=True)
class Estimate:
    plan: str
    plan_label: str
    students: int
    price_per_student: int
    per: str  # "term" or "year"
    total: int

    @property
    def sentence(self) -> str:
        return (
            f"about {self.students:,} students × GH₵ {self.price_per_student} = "
            f"GH₵ {self.total:,} per {self.per} on the {self.plan_label}."
        )


def estimates_for(student_band: str, plan: str) -> list[Estimate]:
    """The chosen plan first; 'Not sure yet' gets both, yearly first (cheaper over a year)."""
    students = TYPICAL_STUDENTS.get(student_band)
    if students is None:
        return []
    order = [plan] if plan in PLAN_PRICES else ["yearly", "term"]
    result = []
    for key in order:
        price, per, plan_label = PLAN_PRICES[key]
        result.append(Estimate(key, plan_label, students, price, per, students * price))
    return result
