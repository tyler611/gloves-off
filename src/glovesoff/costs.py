"""Honest cost accounting. Unknown provider usage is never a fabricated zero."""

from __future__ import annotations

from dataclasses import dataclass, field

from glovesoff.transport import Usage


@dataclass(frozen=True)
class RoleUsage:
    role: str
    name: str
    model: str
    usage: Usage
    billing: str = "metered"


@dataclass
class Ledger:
    entries: list[RoleUsage] = field(default_factory=list)

    def add(self, entry: RoleUsage) -> None:
        self.entries.append(entry)

    def _metered(self) -> list[RoleUsage]:
        return [e for e in self.entries if e.billing == "metered"]

    def metered_total(self) -> float | None:
        """The sum of every known metered cost, or None when nothing is known.

        Rounded to 10 decimal places to absorb IEEE-754 summation noise (e.g.
        0.01 + 0.05 + 0.04 + 0.02 != 0.12 at full float precision) — far finer than the
        4-decimal-place money ever displayed by `format_money`, so no real precision is lost.
        """
        known = [e.usage.cost_usd for e in self._metered() if e.usage.cost_usd is not None]
        return round(sum(known), 10) if known else None

    def has_unknown(self) -> bool:
        """Whether any metered call reported no cost, making the total a lower bound."""
        return any(e.usage.cost_usd is None for e in self._metered())

    def subscription_seats(self) -> int:
        return len({e.name for e in self.entries if e.billing == "subscription"})

    def by_role(self) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for role in sorted({entry.role for entry in self.entries}):
            known = [
                e.usage.cost_usd
                for e in self._metered()
                if e.role == role and e.usage.cost_usd is not None
            ]
            out[role] = round(sum(known), 10) if known else None
        return out

    def over_ceiling(self, ceiling: float | None) -> bool | None:
        """Advisory only: checked after usage arrives, never a promise made before dispatch.

        Tri-state, because the known total is a LOWER BOUND whenever any call reported no
        cost. Returning False there would answer "did this run stay under budget?" with a
        confident no-it-did-not-exceed built on treating unknown spend as zero — the
        fabricated zero of §14 in the one place a user is relying on the number.

        True   the known spend alone already exceeds the ceiling.
        False  every cost is known and the total is within it.
        None   under the ceiling on what is known, but something was never metered.
        """
        if ceiling is None:
            return False
        total = self.metered_total()
        if total is not None and total > ceiling:
            return True
        return None if self.has_unknown() or self.subscription_seats() else False


def format_money(value: float | None) -> str:
    """Render a dollar amount, or an em dash when it is genuinely unknown."""
    return "—" if value is None else f"${value:.4f}"
