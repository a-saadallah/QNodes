"""Donation links shown in Help › Support QNodes (pure Python, no QGIS).

QNodes is free. These links let people and companies who find it useful give
something back. The dialog only opens the links in the browser: nothing is sent.

Replace the placeholder links before a release (``scripts/deploy.py --zip``
warns while any are left). Remove a platform by deleting its line.

A build without donations (e.g. for a company): set ``LINKS = ()``. The toolbar
button and the Plugins menu entry are then left out.
"""

from __future__ import annotations

from dataclasses import dataclass

PLACEHOLDER_MARK = "YOUR-"


@dataclass(frozen=True)
class DonateLink:
    id: str
    label: str  # button text
    url: str
    description: str  # one line under the button: who it suits


LINKS: tuple[DonateLink, ...] = (
    DonateLink(
        "github",
        "GitHub Sponsors",
        "https://github.com/sponsors/a-saadallah",
        "Monthly or one-time, from your GitHub account.",
    ),
    DonateLink(
        "kofi",
        "Ko-fi",
        "https://ko-fi.com/ahmedsaadallah",
        "A quick one-off donation, no account needed.",
    ),
)

TITLE = "Support QNodes"
MESSAGE = (
    "QNodes is free and open source, and it stays that way. "
    "If it saves you time, a donation helps keep it maintained for new QGIS versions "
    "and pays for new nodes and tool packs."
)
OTHER_WAYS = "You can also help by reporting problems, translating the help or sharing graphs you made."


def enabled(links: tuple[DonateLink, ...] | None = None) -> bool:
    """Show Support QNodes at all? Not when there are no links."""
    return bool(LINKS if links is None else links)


def placeholders(links: tuple[DonateLink, ...] = LINKS) -> list[DonateLink]:
    """Links whose URL has not been filled in yet."""
    return [link for link in links if PLACEHOLDER_MARK in link.url]
