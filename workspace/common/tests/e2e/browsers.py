"""The browser the end-to-end tests run on.

Playwright starts the build it was released with and no other. A machine that
came with its browsers, for another version of Playwright, would download a
few hundred MB before its first browser test. Chromium changes little enough
between two builds for the tests to run on the one at hand.
"""

import os
from pathlib import Path


def launch(browser_type, **options):
    """Start the build Playwright asks for, or the Chromium the machine came
    with when that one is not installed."""
    from playwright.sync_api import Error

    try:
        return browser_type.launch(**options)
    except Error:
        executable = _preinstalled(browser_type, **options)
        if executable is None:
            raise
        return browser_type.launch(**options, executable_path=executable)


def is_installed(browser_type):
    """Whether :func:`launch` has a build of *browser_type* to start."""
    return (
        Path(browser_type.executable_path).exists()
        or _preinstalled(browser_type) is not None
    )


def _preinstalled(browser_type, *, headless=True, channel=None, **_options):
    """The Chromium linked by its bare name in the browsers' directory, where
    Playwright's own builds carry their number."""
    directory = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if browser_type.name != "chromium" or not directory:
        return None
    names = ["chromium"]
    if headless and channel is None:
        # What Playwright itself runs headless: half the CPU of the full build.
        names.insert(0, "chromium_headless_shell")
    paths = [Path(directory, name) for name in names]
    return next((str(path) for path in paths if path.is_file()), None)
