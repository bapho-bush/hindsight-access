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


def check_grid(page):
    # Distinct grants on two banks must not combine into a false match.
    common = dict(
        name="Runner",
        prefix="ha_example",
        description="",
        grants={"Workshop": ["get_bank"], "Archive": ["recall"]},
        create_tools=[],
        created_at="2026-01-01T00:00:00Z",
        expires_at=None,
        revoked_at=None,
        last_used_at=None,
        banks_valid=True,
    )
    keys = [dict(common, name=f"Runner {i}", id=str(i)) for i in range(1, 12)]
    keys[0].update(description="Synthetic entry", expires_at="2020-01-01T00:00:00Z")
    keys[1].update(last_used_at="2026-01-02T00:00:00Z")
    keys[2].update(banks_valid=False)
    keys[3].update(grants={}, create_tools=["create_bank"])
    tools = ["recall", "retain", "reflect", "get_bank", "list_tags"]
    keys[4].update(grants={"Workshop": tools})
    page.route(
        URL + "api/keys", lambda route: route.fulfill(json={"keys": keys}), times=1
    )
    page.locator("#refresh").click()
    rows = page.locator("#keys tbody tr")
    expect(page.locator("#count")).to_have_text("1–10 of 11 keys")
    group = rows.locator("details")
    group.locator("summary").click()
    expect(group.get_by_text("list_tags", exact=True)).to_be_visible()
    page.locator("#next").click()
    expect(rows).to_have_count(1)
    page.locator('[data-sort="name"]').click()
    expect(rows.first.locator("strong").first).to_have_text("Runner 1")
    page.locator('[data-sort="name"]').click()
    expect(rows.first.locator("strong").first).to_have_text("Runner 11")
    page.locator('[data-sort="last_used_at"]').click()
    expect(rows.first.locator("strong").first).to_have_text("Runner 2")
    page.locator("#query").fill("SYNTHETIC ha_ex")
    page.locator("#status").select_option("Expired")
    expect(rows).to_have_count(1)
    page.locator("#bank").select_option("Workshop")
    page.locator("#tool").select_option("recall")
    expect(page.locator("#no-match")).to_be_visible()
    page.locator("#bank").select_option("Archive")
    expect(rows).to_have_count(1)
    page.locator("#reset").click()
    expect(rows).to_have_count(10)
    page.locator("#tool").select_option("create_bank")
    expect(rows).to_have_count(1)
    page.locator("#reset").click()
    page.locator("#status").select_option("Invalid")
    expect(rows).to_have_count(1)
    page.locator("#reset").click()
    page.locator("#refresh").click()
    expect(page.locator("#dashboard:not([inert]) #refresh")).to_be_visible()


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
    expect(page.locator("#api, #mcp")).to_have_count(0)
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
    check_grid(page)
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
    page.locator("#query").fill(name.lower())
    page.locator("#status").select_option("Active")
    page.locator("#sort").select_option("name")
    page.locator("#direction").click()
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
    expect(page.locator("#no-match")).to_be_visible()
    page.locator("#status").select_option("Revoked")
    expect(row).to_contain_text("Revoked")
    page.context.clear_cookies()
    page.locator("#refresh").click()
    expect(login).to_be_visible()
    browser.close()
