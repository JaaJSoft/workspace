"""Whether a page let an element go, for tests that pin down a memory leak.

The element is held through a ``WeakRef`` alone, then the browser collects
garbage: an element anything still reaches - a listener, a cache, a closure -
survives the collection, and the test sees it.
"""

from __future__ import annotations


def watch(page, selector, key):
    """Hold the element ``selector`` names weakly, under ``key``."""
    found = page.evaluate(
        """([selector, key]) => {
            const element = document.querySelector(selector);
            if (!element) return false;
            (window.__watched ||= {})[key] = new WeakRef(element);
            return true;
        }""",
        [selector, key],
    )
    assert found, f"nothing matches {selector}"


def released(page, key, attempts=10):
    """Collect garbage until the element watched under ``key`` is gone.

    A few rounds, spaced out: a timer or a microtask still in flight may hold
    the element for a moment without leaking it.
    """
    # The Alpine focus plugin keeps the last two elements that had the focus,
    # for $focus.previous(): a link clicked inside the watched element would
    # hold it until the focus moves twice. That is not a leak, so the focus
    # moves twice here, onto elements that leave with it.
    page.evaluate(
        """() => {
            for (let i = 0; i < 2; i++) {
                const button = document.body.appendChild(document.createElement('button'));
                button.focus();
                button.remove();
            }
        }"""
    )
    cdp = page.context.new_cdp_session(page)
    try:
        for _ in range(attempts):
            cdp.send("HeapProfiler.collectGarbage")
            cdp.send("HeapProfiler.collectGarbage")
            if page.evaluate(
                "(key) => window.__watched[key].deref() === undefined", key
            ):
                return True
            page.wait_for_timeout(200)
        return False
    finally:
        cdp.detach()
