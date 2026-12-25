import pickle

import pytest

from brother_label_wifi.secret import Secret


def test_secret_never_shows():
    s = Secret("hunter2hunter2")
    assert "hunter2" not in repr(s) and "hunter2" not in str(s) and "hunter2" not in f"{s}"
    assert s.reveal() == "hunter2hunter2" and len(s) == 14
    with pytest.raises(TypeError):
        pickle.dumps(s)


def test_secret_equals_only_secret():
    assert Secret("a") == Secret("a")
    assert Secret("a") != Secret("b")
    assert Secret("a") != "a"
