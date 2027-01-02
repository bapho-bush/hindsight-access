"""Optional local browser check. Run from the checkout with Playwright and Chromium."""

import os
from pathlib import Path
from uuid import uuid4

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
    # Access must still render both fonts when the Control Plane assets change.
    page.route("**/_next/static/media/**", lambda route: route.abort())
    # A production asset optimizer may insert the module after the initial pageshow.
    page.route(URL, defer_script, times=1)
    page.goto(URL, wait_until="load")
    page.add_script_tag(url=URL + "app.js", type="module")
    login = page.locator("#signin a")
    expect(login).to_be_visible()
    page.evaluate("localStorage.setItem('theme', 'dark')")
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
    expect(page.locator("#mcp")).to_have_value("http://127.0.0.1:18888/mcp")
    expect(page.locator("#dashboard:not([inert]) #refresh")).to_be_visible()
    expect(page.locator("#error")).to_be_empty()
    expect(page.locator("#theme")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("html")).to_have_class("dark")
    expect(page.locator("header img")).to_have_js_property("complete", True)
    assert page.locator("header img").evaluate("img => img.naturalWidth > 0")
    for family in ("Inter", "JetBrains Mono"):
        assert page.evaluate(
            """async f => (await document.fonts.load('14px "' + f + '"')).length""",
            family,
        )
    page.locator("#theme").click()
    assert page.evaluate("localStorage.getItem('theme')") == "light"
    page.reload()
    expect(page.locator("#theme")).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#dashboard:not([inert]) #refresh")).to_be_visible()
    expect(page.locator("#error")).to_be_empty()
    name = "Dashboard-" + uuid4().hex[:8]
    page.locator("#create").click()
    page.locator("#name").fill(name)
    editor = page.locator("#editor")
    editor.locator("summary").filter(has_text="Workshop").click()
    editor.get_by_label("get_bank on Workshop", exact=True).check()
    editor.locator("button[type=submit]").click()
    expect(page.locator("#result")).to_be_visible()
    page.locator("#result [data-close]").click()
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_label("Edit permissions for " + name).click()
    editor.locator("summary").filter(has_text="Workshop").click()
    expect(editor.get_by_label("get_bank on Workshop", exact=True)).to_be_checked()
    expect(editor.locator("button[type=submit]")).to_be_in_viewport()
    editor.get_by_label("list_tags on Workshop", exact=True).check()
    editor.locator("button[type=submit]").click()
    row = page.locator("#keys tr").filter(has_text=name)
    expect(row).to_contain_text("list_tags")
    page.get_by_label("Revoke " + name).click()
    page.locator("#confirm").click()
    expect(row).to_contain_text("Revoked")
    page.context.clear_cookies()
    page.locator("#refresh").click()
    expect(login).to_be_visible()
    browser.close()
