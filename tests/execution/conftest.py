"""The execution tests run the factory's checks without the sandbox.

Delivered code in these tests is written by the tests themselves. The
sandbox path is tested on its own in test_check_sandbox.py, with Bubblewrap
on the integration runner (platform-skip env-01).
"""

import pytest


@pytest.fixture(autouse=True)
def _checks_without_sandbox(monkeypatch, request):
    if request.node.get_closest_marker("check_sandbox") is None:
        monkeypatch.setenv("DOR_CHECK_SANDBOX", "off")
