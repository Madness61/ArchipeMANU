"""Uploads exercise Flask extraction, browser retries and real login expiry."""
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect

from .test_players import create_lobby, register, start_world_upload

STATUS = "**/games/community/uploads/**"


def initial_status(route):
    # Always exercise polling even if schema publication outruns the first page render.
    response = route.fetch()
    html = response.text()
    html = re.sub(r'data-upload-status="(?:ready|queued|activating|reading)"',
                  'data-upload-status="reading"', html, count=1)
    html = re.sub(r'(data-current-upload-status[^>]*>)[^<]*',
                  r"\1Spieloptionen werden eingelesen …", html, count=1)
    route.fulfill(response=response, body=html)


def test_upload_status_recovers_after_service_and_network_errors(actors):
    page = actors.alice
    register(page, "Alice")
    lobby = urlsplit(create_lobby(page, "Upload-Kontext")).path.rsplit("/", 1)[-1]
    polls = []
    def respond(route):
        if route.request.headers.get("accept") != "application/json":
            if not polls:
                initial_status(route)
            else:
                route.continue_()
            return
        polls.append(route.request.url)
        if len(polls) == 1:
            route.fulfill(status=503, json={"error": "Service temporarily unavailable"})
        elif len(polls) == 2:
            route.abort("internetdisconnected")
        else:
            route.continue_()

    page.route(STATUS, respond)
    page.clock.install()
    start_world_upload(page, lobby)
    status = page.locator("[data-upload-status]")
    with page.expect_response(lambda response: "/uploads/" in response.url and response.status == 503):
        page.clock.run_for(2200)
    expect(status).to_contain_text("Letzter bekannter Status.")
    expect(status).to_contain_text("Spieloptionen werden eingelesen …")
    with page.expect_event("requestfailed", predicate=lambda request: "/uploads/" in request.url):
        page.clock.run_for(2200)
    with page.expect_response(lambda response: "/uploads/" in response.url and response.status == 200
                              and response.request.headers.get("accept") == "application/json"):
        page.clock.run_for(4200)
    expect(status).to_contain_text("Das Spiel kann ausgewählt werden.")
    assert 3 <= len(polls) <= 5
    completed_polls = len(polls)
    page.clock.fast_forward(60000)
    assert len(polls) == completed_polls
    assert all(f"session={lobby}" in url for url in polls)
    expect(status.get_by_role("link", name="Zurück zur Lobby")).to_have_attribute("href", re.compile(f"/sessions/{lobby}#"))


def test_upload_status_stops_after_backoff_and_resumes_with_a_new_login(actors):
    page = actors.alice
    register(page, "Alice")
    lobby = urlsplit(create_lobby(page, "Upload mit Anmeldung")).path.rsplit("/", 1)[-1]
    polls = []
    transient = True

    def respond(route):
        if route.request.headers.get("accept") != "application/json":
            if not polls:
                initial_status(route)
            else:
                route.continue_()
            return
        polls.append(route.request.url)
        if transient:
            route.fulfill(status=503, json={"error": "Service temporarily unavailable"})
        else:
            route.continue_()

    page.route(STATUS, respond)
    page.clock.install()
    start_world_upload(page, lobby)
    status = page.locator("[data-upload-status]")
    # May already have scheduled the first timer before the clock was installed.
    for index, milliseconds in enumerate((2200, 2200, 4200, 8200, 16200)):
        if len(polls) <= index:
            with page.expect_response(lambda response: "/uploads/" in response.url and response.status == 503):
                page.clock.run_for(milliseconds)
        expect(status.locator("[data-upload-status-feedback]")).to_be_visible()
    retry = status.get_by_role("button", name="Status erneut prüfen")
    expect(retry).to_be_visible()
    expect(status).to_contain_text("Der letzte bekannte Stand bleibt sichtbar.")
    page.clock.fast_forward(120000)
    assert len(polls) == 5

    transient = False
    page.context.clear_cookies()
    with page.expect_response(lambda response: "/uploads/" in response.url and response.status == 401):
        retry.click()
    expect(status).to_contain_text("Bitte melde dich erneut an, um den Upload-Status abzurufen.")
    target = page.locator("#auth-required-link")
    expect(target).to_be_visible()
    target.click()
    expect(page.get_by_role("heading", name="Anmelden", exact=True)).to_be_visible()
    page.get_by_label("Benutzername", exact=True).fill("Alice")
    from .fixtures import PASSWORD
    page.get_by_label("Persönliches Passwort", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Anmelden", exact=True).click()
    expect(status).to_contain_text("Das Spiel kann ausgewählt werden.")
    expect(status.get_by_role("link", name="Zurück zur Lobby")).to_have_attribute("href", re.compile(f"/sessions/{lobby}#"))
    assert len(polls) == 6
