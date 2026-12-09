DEMO_PHONE_PREFIX = "+23320000"
DEMO_EMAIL_DOMAIN = "example.com"


def is_demo_phone(number: str) -> bool:
    return (number or "").startswith(DEMO_PHONE_PREFIX)


def is_demo_email(address: str) -> bool:
    return (address or "").strip().lower().endswith(f"@{DEMO_EMAIL_DOMAIN}")


def real_phones(numbers) -> list[str]:
    return [n for n in numbers if not is_demo_phone(n)]


def real_emails(addresses) -> list[str]:
    return [a for a in addresses if not is_demo_email(a)]
