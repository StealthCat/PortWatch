"""Exercise the actual pages on a non-localhost HTTP origin and capture both layouts."""
import os
import shutil
from pathlib import Path
from playwright.sync_api import sync_playwright

out = Path("screenshots")
out.mkdir(exist_ok=True)
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"),
        args=["--no-proxy-server","--host-resolver-rules=MAP setup.test 127.0.0.1"])
    page = browser.new_page()
    # Return to HTTP bootstrap via the localhost recovery listener.
    root = "http://127.0.0.1:8080"
    page.request.post(root+"/api/login",data=dict(name="ci-admin",password=os.environ["CI_PASS"]))
    assert page.request.post(root+"/api/tls",data=dict(enabled=False,hostname="",root="",directory="")).ok
    page.wait_for_timeout(3000)
    base = "http://setup.test:8080"
    page.goto(base+"/login")
    assert not page.evaluate("isSecureContext")
    page.get_by_label("Username").fill("ci-admin")
    page.get_by_label("Password").fill(os.environ["CI_PASS"])
    page.get_by_role("button",name="Sign in").click()
    page.wait_for_url(base+"/")
    # An incomplete endpoint must survive saving the controller and must never reach storage.
    page.get_by_role("link", name="Add an endpoint").click()
    page.get_by_label("Endpoint name").fill("Unfinished camera")
    page.get_by_role("button", name="UniFi & monitoring").click()
    replacement = page.get_by_label("Replacement API key")
    assert not replacement.is_visible()
    page.get_by_label("Controller IP or hostname").fill("127.0.0.1:1")
    page.get_by_label("API key action").select_option("Replace")
    replacement.fill("isolated-ci-key")
    page.get_by_role("button", name="Save controller settings").click()
    page.get_by_text("Controller settings saved.", exact=False).wait_for()
    assert not replacement.is_visible()
    page.get_by_role("button", name="Endpoints", exact=True).click()
    assert page.get_by_label("Endpoint name").input_value() == "Unfinished camera"
    page.get_by_role("button", name="Save endpoints").click()
    page.get_by_text("Choose a site for Unfinished camera", exact=False).wait_for()
    # Wait for the service to finish its post-save restart before the next write.
    page.get_by_role("button", name="UniFi & monitoring").click()
    page.locator("#health").filter(has_text="Connection refused").wait_for()
    page.get_by_label("Controller IP or hostname").fill("localhost:1")
    page.get_by_role("button", name="Save controller settings").click()
    page.get_by_text("Controller settings saved.", exact=False).wait_for()
    page.locator("#health").filter(has_text="Connection refused").wait_for()
    page.get_by_role("button", name="Test connection").click()
    page.wait_for_function("!document.getElementById('testController').disabled")
    persisted = page.request.get(base+"/api/settings").json()
    assert persisted["has_key"] and persisted["config"]["device"] == []
    assert persisted["config"]["api_base"] == "https://localhost:1"
    page.get_by_role("button", name="Endpoints", exact=True).click()
    page.get_by_label("Host",exact=True).fill("127.0.0.1")
    page.get_by_label("Service port").fill("1")
    page.get_by_role("button", name="Test grab").click()
    page.get_by_text("Test failed. Connection refused.", exact=False).wait_for()
    assert page.get_by_role("button", name="Use selected text").is_disabled()
    page.once("dialog", lambda dialog: dialog.accept())
    page.goto(base+"/")
    for name,path in [("overview","/"),("settings","/settings"),("accounts","/settings/accounts"),("certificates","/settings/tls"),("login","/login")]:
        for width in [1440,390]:
            page.set_viewport_size(dict(width=width,height=900))
            page.goto(base+path)
            if path=="/settings":
                page.get_by_role("button",name="Add endpoint").wait_for()
            if path=="/settings/tls":
                page.get_by_label("Certificate source").select_option("uploaded")
                page.get_by_label("Unencrypted private key").wait_for()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"),name
            page.screenshot(path=str(out/f"{name}-{width}.png"),full_page=True)
    browser.close()
