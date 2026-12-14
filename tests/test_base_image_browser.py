"""Browser-based test execution in the base image (DESIGN §6½ *Browser-based
test execution in the base image*; enricai/leerie#1199): in the image, as
the non-root `leerie` user every worker runs as, headless Chromium renders a
page with no sandbox flag given by the caller — the image's own
`/etc/chromium.d/leerie-container-flags` supplies them — and chromedriver is
the browser's own version.

Its subject is the built image, so it runs in one: LEERIE_TEST_CONTAINER_IMAGE
names it (`nerdctl version` must answer), as `tests/conftest.py`'s container
route does; without one it skips naming why. HOME is a fresh directory, as a
confined process's home is its own (DESIGN §6 *Every confined process has its
own home*); nothing else is set.
"""
from __future__ import annotations

import re
import subprocess

import pytest

from tests.conftest import (CAN_RUN_IN_CONTAINER, LANDLOCK_IMAGE,
                            _landlock_users_env)

pytestmark = pytest.mark.skipif(
    not CAN_RUN_IN_CONTAINER,
    reason="the subject is leerie's built image: set "
           "LEERIE_TEST_CONTAINER_IMAGE to a leerie image and start the "
           "container runtime (`nerdctl version` must answer)")

_PAGE = "<p id=probe>leerie-browser-probe</p>"


def _in_image(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["nerdctl", "run", "--rm", "--user", "leerie", "--entrypoint", "bash",
         LANDLOCK_IMAGE, "-c", "set -u; export HOME=$(mktemp -d); cd $HOME; "
         + script],
        capture_output=True, text=True, timeout=300,
        env=_landlock_users_env())


def test_headless_chromium_renders_a_page_as_the_leerie_user():
    r = _in_image(f"chromium --headless --dump-dom 'data:text/html,{_PAGE}'")
    assert r.returncode == 0, r.stderr[-2000:]
    assert "<p id=\"probe\">leerie-browser-probe</p>" in r.stdout, (
        r.stdout[-1000:], r.stderr[-2000:])


def test_chromedriver_is_the_browsers_own_version():
    r = _in_image("chromium --version; chromedriver --version")
    assert r.returncode == 0, r.stderr[-2000:]
    versions = re.findall(r"^(?:Chromium|ChromeDriver) (\d+(?:\.\d+)+)",
                          r.stdout, re.M)
    assert len(versions) == 2 and versions[0] == versions[1], r.stdout
