"""Optional local browser check. Run from the checkout with Playwright and Chromium."""

import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

URL = "http://127.0.0.1:18888/ext/access/"
script = '<script type="module" src="app.js"></script>'


def defer_script(route):
    response = route.fetch()
    assert script in response.text()
    route.fulfill(response=response, body=response.text().replace(script, ""))


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
    page = browser.new_page()
    page.set_default_timeout(8000)
    # A production asset optimizer may insert the module after the initial pageshow.
    page.route(URL, defer_script, times=1)
    page.goto(URL, wait_until="load")
    page.add_script_tag(url=URL + "app.js", type="module")
    login = page.locator("#signin a")
    expect(login).to_be_visible()
    login.click()
    page.wait_for_url("**/login?**")
    assert page.url.startswith("http://127.0.0.1:18888/login?")
    config = dict(
        line.split("=", 1)
        for line in Path(".env").read_text().splitlines()
        if "=" in line
    )
    page.locator('input[type="password"]').fill(config["CP_ACCESS_KEY"])
    page.locator('input[type="password"]').press("Enter")
    page.wait_for_url(URL)
    expect(page.locator("#dashboard:not([inert]) #refresh")).to_be_visible()
    expect(page.locator("#error")).to_be_empty()
    page.reload()
    expect(page.locator("#dashboard:not([inert]) #refresh")).to_be_visible()
    expect(page.locator("#error")).to_be_empty()
    page.context.clear_cookies()
    page.locator("#refresh").click()
    expect(login).to_be_visible()
    browser.close()
