from dataclasses import dataclass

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
    per: str
    total: int

    @property
    def sentence(self) -> str:
        return (
            f"about {self.students:,} students × GH₵ {self.price_per_student} = "
            f"GH₵ {self.total:,} per {self.per} on the {self.plan_label}."
        )


def estimates_for(student_band: str, plan: str) -> list[Estimate]:
    students = TYPICAL_STUDENTS.get(student_band)
    if students is None:
        return []
    order = [plan] if plan in PLAN_PRICES else ["yearly", "term"]
    result = []
    for key in order:
        price, per, plan_label = PLAN_PRICES[key]
        result.append(Estimate(key, plan_label, students, price, per, students * price))
    return result
