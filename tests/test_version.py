"""Smoke test for the package version."""

from importlib.metadata import version

import brother_label_wifi


def test_version_matches_the_package_metadata() -> None:
    assert brother_label_wifi.__version__ == version("brother-label-wifi")
