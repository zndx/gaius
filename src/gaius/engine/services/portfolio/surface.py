"""The Agenda card is the book the reader can check.

Current weights, target weights, the cost, the price as-of, and the
sentence that justified any name that was not already held. A card
that cannot be checked against those fields is not emitted.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from gaius.engine.services.portfolio.optimize import BOOK_BP, CASH

GURU_SUM = (
    "Portfolio card does not match the book.\n"
    "  Guru: #PF.00000005.SUM\n"
    "  The card was not written."
)


def support_of(lines: list[tuple[str, int]], *, min_bp: int = 50) -> tuple[str, ...]:
    return tuple(sorted(sym for sym, bp in lines if sym != CASH and bp >= min_bp))


def render_card(
    *,
    as_of: date,
    previous: list[tuple[str, int]],
    target: list[tuple[str, int]],
    decision: str,
    band_l1: float,
    cost: float,
    shrink: float,
    risk: list[tuple[str, float]],
    novel: list[dict[str, Any]],
    rejected: list[dict[str, str]],
    in_well: bool,
    gaps: list[str],
) -> tuple[str, str]:
    """Return (title, body). Raises when the targets do not sum to the book."""
    if sum(bp for _, bp in target) != BOOK_BP:
        raise RuntimeError(f"{GURU_SUM}\n  targets sum {sum(bp for _, bp in target)}")
    if in_well:
        title = "Portfolio still in the well"
    elif novel and any(_target_bp(target, v["symbol"]) > 0 for v in novel):
        opened = [v["symbol"] for v in novel if _target_bp(target, v["symbol"]) > 0]
        title = "Portfolio left the well: " + ", ".join(opened)
    elif decision == "hold":
        title = "Portfolio held inside the cost band"
    else:
        title = "Portfolio rebalanced to the tape"
    lines = [
        f"Price as-of {as_of.isoformat()}. Round-trip cost {cost:.3%} of L1 turnover. "
        f"Covariance shrinkage {shrink:.2f}.",
        "",
        f"Decision: {decision}. "
        + (
            f"The proposed move's utility did not clear the cost; "
            f"the band is an L1 of {band_l1:.4f} (about {band_l1 * BOOK_BP:.0f} bp). "
            if decision == "hold"
            else f"L1 turnover {band_l1:.4f}."
        ),
        "",
        "| Name | Was bp | Target bp |",
        "| --- | ---: | ---: |",
    ]
    prev = dict(previous)
    for sym, bp in target:
        if sym == CASH and bp == 0:
            continue
        lines.append(f"| {sym} | {prev.get(sym, 0)} | {bp} |")
    lines.append("")
    lines.append("Risk share (fraction of book variance):")
    for sym, share in risk[:6]:
        if sym == CASH:
            continue
        lines.append(f"- {sym}: {share:.1%}")
    lines.append("")
    if novel:
        lines.append("Novel lines, each tied to a tape or cognition origin:")
        for view in novel:
            got = _target_bp(target, view["symbol"])
            lines.append(
                f"- {view['symbol']} target {got} bp, confidence {view['confidence']:.2f}, "
                f"excess {view['excess_annual']:+.1%}, origin {view['origin']}. {view['thesis']}"
            )
        lines.append("")
    if rejected:
        lines.append("Outsiders faced and not added:")
        for row in rejected:
            lines.append(f"- {row['symbol']}: {row['reason']}")
        lines.append("")
    if in_well:
        lines.append(
            "The invested names are the same set as the previous book while the "
            "tape offered names outside it. The exploration sleeve was not used."
        )
        lines.append("")
    if gaps:
        lines.append("Unpriced names left out:")
        for gap in gaps:
            lines.append(f"- {gap}")
        lines.append("")
    lines.append(
        "Paper book only. Basis points sum to 10000, cash included. No order."
    )
    return title, "\n".join(lines) + "\n"


def card_is_sufficient(text: str, *, as_of: date, targets: list[tuple[str, int]]) -> str:
    """Empty string when the card carries the book. Otherwise the miss."""
    if f"Price as-of {as_of.isoformat()}" not in text:
        return "missing price as-of"
    if "10000" not in text:
        return "book size not stated"
    if sum(bp for _, bp in targets) != BOOK_BP:
        return "targets do not sum to 10000"
    for sym, bp in targets:
        if sym == CASH:
            continue
        if bp > 0 and sym not in text:
            return f"{sym} missing from the card"
    return ""


def _target_bp(target: list[tuple[str, int]], symbol: str) -> int:
    for sym, bp in target:
        if sym == symbol:
            return bp
    return 0


def in_well(
    previous_support: tuple[str, ...],
    new_lines: list[tuple[str, int]],
    outsiders: list[str],
) -> bool:
    if not outsiders or not previous_support:
        return False
    return support_of(new_lines) == previous_support
