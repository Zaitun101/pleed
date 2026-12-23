"""Local-only browser acceptance for Telemost's mixed-receiver handover.

Run with the e2e project's Playwright environment and an installed Chrome. The
call page and signaling are synthetic. No external room, profile or daemon is used.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import Route, sync_playwright

HERE = Path(__file__).parent
BUNDLE = HERE.parent.parent / "daemon/src/pleed/extension_dist/chrome/page.js"
ROOM = "https://telemost.yandex.ru/private-join/00000000000000000000000000000001"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=BUNDLE, help="page.js to exercise")
    args = parser.parse_args()

    def local_page(route: Route) -> None:
        if route.request.url == ROOM:
            route.fulfill(content_type="text/html", body="<!doctype html><title>Synthetic WebRTC</title>")
        else:
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", headless=True,
            args=["--disable-background-networking", "--autoplay-policy=no-user-gesture-required"],
        )
        try:
            context = browser.new_context(service_workers="block")
            context.route("**/*", local_page)
            page = context.new_page()
            page.add_init_script(path=HERE / "telemost_mix.js")
            page.goto(ROOM)
            page.add_script_tag(path=args.bundle)
            result = page.evaluate("window.syntheticMix()")
        finally:
            browser.close()
    print(json.dumps(result, indent=2))
    if result["failures"]:
        raise SystemExit("Synthetic mix regression: " + ", ".join(result["failures"]))


if __name__ == "__main__":
    main()
