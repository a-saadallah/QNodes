"""Support links in Help › Support QNodes."""

from qnodes.core import support


def test_links_are_https_and_unique():
    assert len({link.id for link in support.LINKS}) == len(support.LINKS)
    for link in support.LINKS:
        assert link.url.startswith("https://"), link.url
        assert link.label and link.description


def test_placeholders_are_found():
    fake = (
        support.SupportLink("a", "A", "https://example.org/YOUR-NAME", "x"),
        support.SupportLink("b", "B", "https://example.org/real", "y"),
    )
    assert [link.id for link in support.placeholders(fake)] == ["a"]


def test_no_links_means_no_button():
    # the company edition sets LINKS = (): no toolbar button, no menu entry
    assert support.enabled(()) is False
    assert support.enabled() is bool(support.LINKS)
