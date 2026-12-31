"""
Each rule engine keeps giving the answers it gave.

Decisions stored elsewhere name the engine that made them and are replayed
against it. If one of these expectations fails, the scoring logic changed: give
it a new ENGINE_VERSION, keep the old function in ENGINES, and add cases for the
new one. Do not edit the expectations of an existing version.
"""

from src.services.aml_service import ENGINE_VERSION, ENGINES, Facts, Policy

RULES = {
    "US": {
        "currency": "USD",
        "transaction_limits": {
            "max_single_transaction": 100_000,
            "daily_aggregate_limit": 25_000,
        },
        "aml_rules": {"ctr_threshold": 10_000, "structuring_detection": True},
        "geographic_restrictions": {
            "blocked_countries": ["KP"],
            "high_risk_countries": ["IR"],
            "enhanced_monitoring": ["RU"],
        },
    }
}
POLICY = Policy(
    usd_per_unit={"USD": 1.0},
    velocity_window_minutes=60,
    velocity_max_transactions=5,
    amount_threshold_usd=10_000,
    high_risk_score=0.6,
    country_risk={"US": 0.05, "RU": 0.7, "KP": 0.98, "IR": 0.92, "NG": 0.8},
    default_country_risk=0.35,
)


def facts(**changes):
    base = {
        "amount": 100.0,
        "currency": "USD",
        "countries": ("US",),
        "recent_count": 0,
        "history_usd": (),
        "pep_match": False,
        "kyc_status": None,
        "manual_hold": False,
    }
    return Facts(**{**base, **changes})


VERSION_1 = {
    "quiet": (facts(), (0.0025, "clear", 0)),
    "large": (facts(amount=20_000.0), (0.4025, "flagged", 1)),
    "velocity": (facts(recent_count=5), (0.3525, "flagged", 1)),
    "structuring": (
        facts(amount=9_500.0, history_usd=(9_400.0, 9_300.0)),
        (0.7525, "flagged", 2),
    ),
    "blocked": (facts(countries=("US", "KP")), (1.0, "blocked", 1)),
    "high risk": (facts(countries=("IR",)), (0.46, "flagged", 1)),
    "monitored": (facts(countries=("RU",)), (0.25, "clear", 0)),
    "elevated": (facts(countries=("NG",)), (0.16, "clear", 0)),
    "watched": (facts(pep_match=True, manual_hold=True), (1.0, "flagged", 2)),
    "not verified": (facts(kyc_status="pending"), (0.4025, "flagged", 1)),
    "no rate": (facts(currency="XYZ"), (0.4025, "flagged", 1)),
}


def test_version_1_still_answers_as_it_did():
    for name, (given, expected) in VERSION_1.items():
        verdict = ENGINES["1"]({"US": RULES["US"]}, given, POLICY)
        got = (verdict.score, verdict.status, len(verdict.reasons))
        assert got == expected, name


def test_the_current_version_is_one_that_is_kept():
    assert ENGINE_VERSION in ENGINES
