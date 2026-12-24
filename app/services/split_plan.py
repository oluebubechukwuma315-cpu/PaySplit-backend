"""The arithmetic of a split. Nothing here touches the database."""

from collections.abc import Iterable
from dataclasses import dataclass

from app.models.split_rule import SplitRule


@dataclass(frozen=True)
class Limits:
    """How much may leave PaySplit, in kobo. Wallets don't count."""

    single: int
    daily: int
    already_sent_today: int


@dataclass(frozen=True)
class Planned:
    rule: SplitRule
    requested: int
    # What was left when this rule's turn came.
    available: int
    # Why it's skipped, or None if it goes ahead.
    skip_reason: str | None


def requested_amount(rule: SplitRule, salary: int) -> int:
    if rule.method == "fixed":
        return rule.amount
    # 10000 basis points = 100%. // rounds down to a whole kobo.
    return salary * rule.percentage_bp // 10_000


def plan_split(
    rules: Iterable[SplitRule],
    salary: int,
    available: int,
    limits: Limits,
) -> list[Planned]:
    """Decide what each rule gets: its full amount, or nothing."""
    plan = []
    sent_today = limits.already_sent_today

    for rule in sorted(rules, key=lambda r: (r.priority, r.created_at, r.id)):
        wanted = requested_amount(rule, salary)
        outgoing = rule.destination_type == "beneficiary"

        if wanted <= 0:
            reason = "amount_too_small"
        elif wanted > available:
            reason = "insufficient_funds"
        elif outgoing and wanted > limits.single:
            reason = "single_limit_exceeded"
        elif outgoing and sent_today + wanted > limits.daily:
            reason = "daily_limit_exceeded"
        else:
            reason = None

        plan.append(Planned(rule, wanted, available, reason))

        if reason is None:
            available -= wanted
            if outgoing:
                sent_today += wanted

    return plan
