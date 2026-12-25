"""Smoke test for the package version."""

import brother_label_wifi


def test_version() -> None:
    assert brother_label_wifi.__version__ == "0.1.0"
