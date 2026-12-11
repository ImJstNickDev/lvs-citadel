"""What a person does in Citadel, in a real browser: every page loads without errors (wide and
narrow), global search, the new-license dialog, labels and actions on a selection of tablets,
ending another session, the first-steps checklist."""
import re

from playwright.sync_api import expect

PAGES = ["/", "/devices", "/licenses", "/images", "/apps", "/logs", "/account",
         "/admin/users", "/admin/instance", "/admin/backup"]


def test_every_page_loads(page, site):
    for path in PAGES + [f"/licenses/{site.tablet}", f"/licenses/{site.spare}"]:
        r = page.goto(path)
        assert r.ok, path
        expect(page.locator("main h1").first).to_be_visible()
    # the tabs of a tablet's page
    page.goto(f"/licenses/{site.tablet}")
    for tab in page.locator("[data-tab]").all():
        tab.click()
        expect(page.locator(f'[data-panel="{tab.get_attribute("data-tab")}"]')).to_be_visible()


def test_narrow_screen(page):
    page.set_viewport_size({"width": 400, "height": 820})
    page.goto("/devices")
    toggle = page.locator(".nav-toggle")
    expect(toggle).to_be_visible()
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    page.locator("#side").get_by_role("link", name="Licenses").click()
    page.wait_for_url("**/licenses")
    for path in PAGES:              # no page wider than the screen
        page.goto(path)
        assert not page.evaluate(WIDER), (path, page.evaluate(WIDER))


# the innermost elements that stick out on the right, as "tag.class" (empty: the page fits)
WIDER = """(() => {
  if (document.documentElement.scrollWidth <= innerWidth + 1) return [];
  const out = [...document.querySelectorAll('main *')].filter(e => {
    const r = e.getBoundingClientRect();
    return r.width && r.right > innerWidth + 1 && ![...e.children].some(c => c.getBoundingClientRect().right > innerWidth + 1);
  }).filter(e => !e.closest('.table-wrap, dialog, [hidden]'));
  return out.slice(0, 6).map(e => e.tagName.toLowerCase() + '.' + [...e.classList].join('.') + ' ' + Math.round(e.getBoundingClientRect().right));
})()"""


def test_global_search(page, site):
    page.goto("/")
    page.keyboard.press("ControlOrMeta+k")
    palette = page.locator("#palette")
    expect(palette).to_be_visible()
    expect(palette.locator(".palette-item").first).to_be_visible()
    palette.locator("input").fill("recep")
    first = palette.locator(".palette-item.on")
    expect(first).to_have_attribute("href", f"/licenses/{site.tablet}")
    expect(first.locator("mark").first).to_have_text(re.compile("recep", re.I))
    page.keyboard.press("Enter")
    page.wait_for_url(f"**/licenses/{site.tablet}")
    # the sidebar button: recently opened on top, arrows, Escape
    page.locator("[data-palette-open]").click()
    expect(palette.locator(".palette-h").first).to_have_text(re.compile("recently opened", re.I))
    expect(palette.locator(".palette-item.on")).to_have_attribute("id", "pi-0")
    page.keyboard.press("ArrowDown")
    expect(palette.locator(".palette-item.on")).to_have_attribute("id", "pi-1")
    page.keyboard.press("Escape")
    expect(palette).to_be_hidden()


def test_new_license(page, browser):
    label = f"Hall {browser.browser_type.name}"
    page.goto("/licenses")
    # open the dialog and click another field at once: the delayed autofocus must leave it alone
    page.evaluate("""() => { document.querySelector('[data-dialog=new]').click();
                             document.querySelector('dialog#new input[name=label]').focus(); }""")
    dlg = page.locator("dialog#new")
    expect(dlg).to_be_visible()
    page.wait_for_timeout(150)
    expect(page.locator("input[name=label]:focus")).to_have_count(1)
    dlg.locator("input[name=label]").fill(label)
    expect(dlg.locator("input[name=label]")).to_have_value(label)
    expect(dlg.locator("input[name=number]")).to_have_value(re.compile(r"^\d+$"))
    dlg.locator("button[type=submit]").click()
    page.wait_for_url(re.compile(r"/licenses/\d+"))
    expect(page.get_by_text(label).first).to_be_visible()
    # the search's "new license" action opens the same dialog
    page.goto("/licenses?new=1")
    expect(page.locator("dialog#new")).to_be_visible()


def _select_only(page, number):
    n = page.locator("[data-sel-n]")
    if n.inner_text() != "0":
        page.locator("[data-sel-clear]").click()
    page.locator(f'.tablet-pick[data-number="{number}"] [data-pick]').click()
    expect(n).to_have_text("1")


def test_labels_and_action_on_a_selection(page, site, browser):
    name = f"Floor {browser.browser_type.name}"
    page.goto("/devices")
    _select_only(page, site.tablet)
    bar = page.locator("[data-sel-bar]")
    expect(bar).to_be_visible()

    # a new label, put on the selection
    bar.locator("[data-dialog=dlg-fleet-tags]").click()
    tags = page.locator("#dlg-fleet-tags")
    expect(tags).to_be_visible()
    tags.locator("[data-step-to=new]").first.click()
    tags.locator("input[data-tag-name]").fill(name)
    expect(tags.locator("[data-tag-preview]")).to_have_text(name)
    tags.locator("form[data-tag-new] button[type=submit]").click()
    chip = page.locator(".tag-chip", has_text=name)
    expect(chip).to_be_visible()
    expect(page.locator(f'.tablet-pick[data-number="{site.tablet}"] .tag', has_text=name)).to_be_visible()
    chip.click()                    # filtering by it: only that tablet
    expect(page.locator(".tablet-pick:visible")).to_have_count(1)
    page.locator(".tag-chip.all").click()

    # an action on the selection: a message, then its progress page
    _select_only(page, site.tablet)
    bar.locator("[data-dialog=dlg-fleet]").click()
    fleet = page.locator("#dlg-fleet")
    expect(fleet).to_be_visible()
    fleet.locator("[data-step-to=message]").click()
    form = fleet.locator('form[data-step="message"]')
    expect(form).to_be_visible()
    form.locator("textarea[name=text]").fill("Test from the browser")
    form.locator("button[type=submit]").click()
    page.wait_for_url(re.compile(r"/devices/actions/\d+"))
    expect(page.locator("main")).to_contain_text("Test from the browser")


def test_end_another_session(page, another):
    other = another()
    theirs = other.login(other.page())
    page.goto("/account#sessions")
    rows = page.locator(".session-list li")
    n = rows.count()
    assert n >= 2
    page.locator(".session-list li:not(.current) form button").first.click()
    confirm = page.locator("#confirm-dialog")
    expect(confirm).to_be_visible()
    confirm.locator(".confirm-ok").click()
    page.wait_for_url("**notice=account.session_ended**")
    expect(rows).to_have_count(n - 1)
    # every session but this one: the other context is out
    if n - 1 > 1:
        page.locator("form[action='/account/sessions/end-others'] button").click()
        confirm.locator(".confirm-ok").click()
        expect(rows).to_have_count(1)
    theirs.goto("/")
    assert "/login" in theirs.url


def test_first_steps(page):
    page.goto("/")
    box = page.locator(".first-steps")
    expect(box).to_be_visible()
    expect(box.locator(".fs-ring span")).to_have_text(re.compile(r"\d/6"))
    nxt = box.locator("li.next a")
    path = nxt.get_attribute("href").split("#")[0].split("?")[0]
    nxt.click()
    page.wait_for_url("**" + path + "**")
