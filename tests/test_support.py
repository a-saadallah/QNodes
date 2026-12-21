"""Donation links in Help › Support QNodes."""

from qnodes.core import support


def test_links_are_https_and_unique():
    assert support.LINKS
    assert len({link.id for link in support.LINKS}) == len(support.LINKS)
    for link in support.LINKS:
        assert link.url.startswith("https://"), link.url
        assert link.label and link.description


def test_placeholders_are_found():
    fake = (
        support.DonateLink("a", "A", "https://example.org/YOUR-NAME", "x"),
        support.DonateLink("b", "B", "https://example.org/real", "y"),
    )
    assert [link.id for link in support.placeholders(fake)] == ["a"]
