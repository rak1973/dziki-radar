"""Wspólne obliczenia finansowe bez zależności zewnętrznych."""


def growth_pct(current, previous):
    if previous is None or previous <= 0 or current is None:
        return None
    return round((current / previous - 1) * 100, 2)
