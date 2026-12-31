"""Exercise the real login and recovery scripts using synthetic, intercepted requests."""

import shutil
from pathlib import Path
from urllib.parse import urlsplit

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "https://console.invalid"
STATIC = {
    "/": "enterprise.html",
    "/console.js": "enterprise.js",
    "/console.css": "console.css",
    "/registration.js": "registration.js",
}


@pytest.fixture(scope="module")
def browser():
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as playwright:
        executable = next(
            (
                path
                for path in (
                    playwright.chromium.executable_path,
                    shutil.which("chromium"),
                    shutil.which("google-chrome"),
                    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                )
                if path and Path(path).is_file()
            ),
            None,
        )
        if not executable:
            pytest.skip("Requires a locally installed Chrome or Chromium")
        engine = playwright.chromium.launch(
            executable_path=executable,
            headless=True,
            args=["--disable-background-networking", "--disable-component-update"],
        )
        try:
            yield engine
        finally:
            engine.close()


@pytest.fixture
def console(browser):
    page = browser.new_page(service_workers="block")
    page.set_default_timeout(4000)
    calls, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    options = {"private_password_login": True, "registration_enabled": True}
    responses = {
        "/api/login-options": options,
        "/api/login": {"token": "synthetic-session"},
        "/api/me": {
            "id": "test",
            "username": "demo",
            "role": "superadmin",
            "name": "测试账号",
        },
        "/api/status": {"realm": "internal"},
        "/api/documents": [],
        "/api/categories": [],
        "/api/api-keys": [],
        "/api/recovery/sender": {"mode": "environment"},
        "/api/recovery/info": {
            "configured": True,
            "has_password": True,
            "email_masked": "",
        },
    }

    def respond(route):
        req = route.request
        path = urlsplit(req.url).path
        if not req.url.startswith(ORIGIN + "/"):
            errors.append("Unexpected external request")
            route.abort()
        elif path in STATIC:
            route.fulfill(path=WEB / STATIC[path])
        elif path.startswith("/api/"):
            calls.append((path, req.post_data_json if req.method == "POST" else None))
            if path == "/api/recovery/bind-confirm":
                responses["/api/recovery/info"]["email_masked"] = "d***@example.org"
            value = responses.get(path, {"ok": True})
            route.fulfill(
                status=503 if value is None else 200,
                json=value if value is not None else {"error": "unavailable"},
            )
        else:
            route.fulfill(status=204)

    page.route("**/*", respond)
    yield page, calls, responses
    page.close()
    assert not errors


def test_private_recovery_needs_no_bootstrap_control(console):
    page, calls, _ = console
    page.goto(ORIGIN)
    page.get_by_text("首次登录后", exact=False).wait_for()
    assert not page.locator("#bootstrap-token, #connect, #open-registration").count()
    assert "凭据" not in page.locator("#login-view").text_content()
    login = page.locator("#login-form")
    assert not login.locator("[name=password]").input_value()
    assert not login.locator("[name=username]").input_value()
    login.locator("[name=username]").fill("demo")
    login.locator("[name=password]").fill("synthetic")
    page.locator("#open-recovery").click()
    recovery = page.locator("#recovery-form")
    assert not login.locator("[name=password]").input_value()
    assert recovery.locator("[name=username]").input_value() == "demo"
    recovery.locator("[name=email]").fill("demo@example.org")
    page.locator("#recovery-send").click()
    page.get_by_text("如果账号与已绑定的邮箱匹配", exact=False).wait_for()
    page.locator("#recovery-code").fill("11112222")
    recovery.locator("[name=password]").fill("synthetic-new")
    recovery.locator("[name=confirm]").fill("synthetic-new")
    page.locator("#recovery-submit").click()
    page.locator("#login-success").wait_for()
    assert not login.locator("[name=password]").input_value()
    assert [path for path, _ in calls] == [
        "/api/login-options",
        "/api/recovery/request",
        "/api/recovery/reset",
    ]


def test_private_bind_then_change_password(console):
    page, calls, _ = console
    page.goto(ORIGIN)
    page.get_by_text("首次登录后", exact=False).wait_for()
    page.locator("#login-form [name=username]").fill("demo")
    page.locator("#login-form [name=password]").fill("synthetic")
    page.locator("#login-form button.primary").click()
    page.locator("#file-filter").wait_for()
    page.locator("nav [data-page=settings]").click()
    page.locator("[data-action=bind-email]").click()
    assert "邮箱改密" in page.locator("nav [data-page=settings]").inner_text()
    assert "/api/login" in [path for path, _ in calls]
    form = page.locator("#bind-email-form")
    form.locator("[name=email]").fill("demo@example.org")
    form.locator("[name=current_password]").fill("synthetic")
    page.locator("#bind-email-send").click()
    page.locator("#bind-email-message:not(:empty)").wait_for()
    assert not form.locator("[name=current_password]").input_value()
    page.locator("#bind-email-code").fill("11112222")
    page.locator("#bind-email-submit").click()
    page.locator("[data-action=email-password]").click()
    change = page.locator("#change-email-form")
    assert not change.locator("[name=current_password]").count()
    change.locator("[name=email]").fill("demo@example.org")
    page.locator("#change-email-send").click()
    page.locator("#change-email-message:not(:empty)").wait_for()
    page.locator("#change-email-code").fill("33334444")
    change.locator("[name=password]").fill("synthetic-new")
    change.locator("[name=confirm]").fill("synthetic-new")
    page.locator("#change-email-submit").click()
    page.locator("#login-success").wait_for()
    assert not page.locator("#login-form [name=password]").input_value()
    assert not page.locator("#bootstrap-token").count()
    assert [path for path, body in calls if body] == [
        "/api/login",
        "/api/recovery/bind-request",
        "/api/recovery/bind-confirm",
        "/api/recovery/change-request",
        "/api/recovery/change-confirm",
    ]


def test_private_username_and_password_can_change_before_email_setup(console):
    page, calls, responses = console
    responses["/api/recovery/info"]["configured"] = False
    page.goto(ORIGIN + "/#settings")
    page.get_by_text("首次登录后", exact=False).wait_for()
    page.locator("#login-form [name=username]").fill("demo")
    page.locator("#login-form [name=password]").fill("synthetic")
    page.locator("#login-form button.primary").click()
    page.locator("[data-action=self-password]").click()
    form = page.locator("#detail-form")
    form.locator("[name=username]").fill("new-demo")
    form.locator("[name=current_password]").fill("synthetic")
    form.locator("[name=password]").fill("synthetic-new")
    form.locator("[name=confirm]").fill("synthetic-new")
    form.locator("button.primary").click()
    page.locator("#login-success").wait_for()
    assert page.locator("#login-form [name=username]").input_value() == "new-demo"
    assert not page.locator("#login-form [name=password]").input_value()
    assert [path for path, body in calls if body] == ["/api/login", "/api/password"]


def test_legacy_instance_keeps_credential_login_and_registration(console):
    page, calls, responses = console
    responses["/api/login-options"] = {"registration_enabled": True}
    page.goto(ORIGIN + "/#settings")
    page.locator("#open-registration").click()
    page.locator("#registration-form button.secondary").click()
    page.locator("#credential-login summary").click()
    page.locator("#bootstrap-token").fill("synthetic-credential")
    page.locator("#connect").click()
    page.locator("#account-security").wait_for()
    assert "/api/login" not in [path for path, _ in calls]
    assert not page.locator("#bootstrap-token").input_value()
    assert page.locator("nav [data-page=settings]").inner_text() == "账号设置"


def test_failed_options_keep_password_login_and_hide_credential_form(console):
    page, _, responses = console
    responses["/api/login-options"] = None
    page.goto(ORIGIN)
    page.get_by_text("登录选项加载失败", exact=False).wait_for()
    assert page.locator("#credential-login").is_hidden()
    assert page.locator("#login-form button.primary").is_enabled()
    assert page.locator("#open-recovery").is_visible()
