"""Admin backup flows and the existing theme, language and viewport controls."""
from playwright.sync_api import expect

from .test_players import login, register
from .test_preferences import set_preference


def test_system_backups_admin_only_with_responsive_details(actors, artifact_dir):
    admin, player = actors.admin, actors.alice
    register(player, "Alice")
    login(admin, "TestAdmin")
    admin.goto("/admin")
    panel = admin.locator("#admin-system")
    expect(panel.get_by_role("heading", name="System & Datensicherung")).to_be_visible()
    transfer = panel.get_by_role("region", name="Host-Übergabe")
    expect(transfer.get_by_role("checkbox")).not_to_be_checked()
    transfer.get_by_role("textbox").fill("invalid")
    transfer.get_by_role("button").click()
    expect(admin.get_by_text("Der öffentliche age-Schlüssel ist ungültig.")).to_be_visible()
    expect(admin.locator(".hub-build")).to_contain_text("ArchipeMANU · Build")
    assert player.goto("/admin").status == 403
    expect(player.locator("#admin-system")).to_have_count(0)
    expect(player.locator(".hub-build")).to_contain_text("ArchipeMANU · Build")
    assert player.request.get("/admin/backups/status").status == 403

    panel.get_by_role("button", name="Datensicherung erstellen").click()
    expect(panel.locator(".backup-job-status")).to_contain_text("Erfolgreich abgeschlossen", timeout=25000)
    expect(panel.get_by_role("cell", name="Geprüft")).to_be_visible()
    panel.get_by_role("link", name="Details", exact=True).click()
    expect(panel.get_by_role("heading", name="Backup-Details")).to_be_visible()
    expect(panel).to_contain_text("Für dieses Archiv ist kein Wiederherstellungstest hinterlegt.")
    panel.get_by_role("button", name="Integrität erneut prüfen").click()
    expect(panel.locator(".backup-job-status")).to_contain_text("Erfolgreich abgeschlossen", timeout=25000)
    panel.get_by_role("link", name="Details", exact=True).click()
    url = admin.url

    for language, theme, heading in (("de", "dark", "System & Datensicherung"), ("en", "light", "System & backups"),
                                     ("de", "light", "System & Datensicherung"), ("en", "dark", "System & backups")):
        admin.set_viewport_size({"width": 1365, "height": 950})
        set_preference(admin, "language", language)
        set_preference(admin, "theme", theme)
        admin.goto(url)
        expect(panel.get_by_role("heading", name=heading)).to_be_visible()
        panel.screenshot(path=str(artifact_dir / f"backup-{language}-{theme}-desktop.png"))
        admin.set_viewport_size({"width": 390, "height": 844})
        assert panel.bounding_box()["width"] <= 390
        assert panel.locator(".table-wrap").evaluate("(el) => el.scrollWidth <= el.clientWidth")
        panel.screenshot(path=str(artifact_dir / f"backup-{language}-{theme}-mobile.png"))

    panel.get_by_role("checkbox", name="Confirm deletion").check()
    panel.get_by_role("button", name="Delete backup").click()
    expect(panel.get_by_role("table")).to_have_count(0)
