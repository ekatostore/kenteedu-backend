"""Contact form topics. Mirrors the frontend's src/features/contact/schema.ts."""

TOPICS = [
    ("new-school", "Bringing my school on board"),
    ("pricing", "Pricing and billing"),
    ("support", "Help with our school’s account"),
    ("partnership", "Partnerships"),
    ("media", "Press and media"),
    ("other", "Something else"),
]


def topic_label(value: str) -> str:
    return dict(TOPICS).get(value, value)
