"""The arithmetic of a split. Nothing here touches the database."""

from app.models.split_rule import SplitRule


def requested_amount(rule: SplitRule, salary: int) -> int:
    if rule.method == "fixed":
        return rule.amount
    # 10000 basis points = 100%. // rounds down to a whole kobo.
    return salary * rule.percentage_bp // 10_000
