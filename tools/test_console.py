"""Exercise the actual pages on a non-localhost HTTP origin and capture both layouts."""
import os
import shutil
import ssl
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
    enabled = page.get_by_role("checkbox", name="Allow automatic PoE resets")
    assert enabled.is_checked()
    enabled.uncheck()
    assert "Monitor only" in page.locator("#endpointMenu").inner_text()
    page.get_by_role("button", name="UniFi & monitoring").click()
    replacement = page.get_by_label("Replacement API key")
    assert not replacement.is_visible()
    page.get_by_label("Controller IP or hostname").fill("127.0.0.1:1")
    page.get_by_label("API key action").select_option("Replace")
    replacement.fill("isolated-ci-key")
    pem = ssl.DER_cert_to_PEM_cert(ssl.create_default_context().get_ca_certs(binary_form=True)[0])
    page.get_by_label("Controller certificate trust").select_option("upload")
    page.get_by_label("Controller CA certificate (PEM)").set_input_files(
        dict(name="ci-ca.pem", mimeType="application/x-pem-file", buffer=pem.encode()))
    page.get_by_role("button", name="Save controller settings").click()
    page.get_by_text("Controller settings saved.", exact=False).wait_for()
    assert not replacement.is_visible()
    page.get_by_role("button", name="Endpoints", exact=True).click()
    assert page.get_by_label("Endpoint name").input_value() == "Unfinished camera"
    assert not enabled.is_checked()
    enabled.check()
    page.get_by_role("button", name="Save endpoints").click()
    page.get_by_text("Choose a site for Unfinished camera", exact=False).wait_for()
    # Wait for the service to finish its post-save restart before the next write.
    page.get_by_role("button", name="UniFi & monitoring").click()
    page.locator("#health").filter(has_text="Connection refused").wait_for()
    assert page.request.get(root+"/api/settings").json()["controller_ca_source"] == "upload"
    current_tls = page.request.get(root+"/api/tls").json()
    tls_update = {k: current_tls[k] for k in ("enabled", "hostname", "directory", "mode")}
    assert page.request.post(root+"/api/tls", data=dict(tls_update, root=pem)).ok
    page.get_by_label("Controller certificate trust").select_option("acme")
    page.get_by_label("Controller IP or hostname").fill("localhost:1")
    page.get_by_role("button", name="Save controller settings").click()
    page.get_by_text("Controller settings saved.", exact=False).wait_for()
    page.locator("#health").filter(has_text="Connection refused").wait_for()
    page.get_by_role("button", name="Test connection").click()
    page.wait_for_function("!document.getElementById('testController').disabled")
    persisted = page.request.get(root+"/api/settings").json()
    assert persisted["controller_ca_source"] == "acme"
    assert persisted["has_key"] and persisted["config"]["device"] == []
    assert persisted["config"]["api_base"] == "https://localhost:1"
    page.get_by_role("button", name="Endpoints", exact=True).click()
    page.locator("#invStatus").filter(has_text="Connection refused").wait_for()
    page.get_by_label("Host",exact=True).fill("127.0.0.1")
    page.get_by_label("Service port").fill("1")
    page.get_by_role("button", name="Test grab").click()
    page.get_by_text("Test failed. Connection refused.", exact=False).wait_for()
    assert page.get_by_role("button", name="Use selected text").is_disabled()
    # TLS presets switch the transport and leave the controller trust setting alone.
    for preset, method in (("HTTPS GET","GET"), ("HTTPS HEAD","HEAD")):
        page.get_by_role("combobox",name="Send preset").select_option(label=preset)
        assert page.get_by_role("combobox",name="Protocol").input_value()=="https"
        assert page.get_by_label("Request method").input_value()==method
        assert page.get_by_label("Service port").get_attribute("placeholder")=="443"
        policy = page.get_by_role("combobox",name="Certificate verification")
        assert policy.input_value()=="system"
        policy.select_option("unverified")
        page.get_by_text("This check accepts any server certificate",exact=False).wait_for()
        page.get_by_role("combobox",name="Protocol").select_option("tcp")
    # A DNS check asks the endpoint host a question; nothing listens on this port.
    page.get_by_role("combobox", name="Protocol").select_option("dns")
    page.get_by_label("Name to look up").fill("example.com")
    assert page.get_by_label("Record type").input_value() == "A"
    page.get_by_label("Service port").fill("1")
    page.get_by_role("button", name="Test grab").click()
    page.get_by_text("Test failed. Connection refused.", exact=False).wait_for()
    page.get_by_role("combobox", name="Protocol").select_option("http")
    # The endpoint's host is entered once; the check only names its port and path.
    page.get_by_label("Host",exact=True).fill("portwatch")
    page.get_by_label("Service port").fill("8080")
    page.get_by_label("Path",exact=True).fill("/login")
    page.get_by_role("button", name="Test grab").click()
    page.get_by_text("HTTP 200 · Check passed").wait_for()
    page.locator(".sample").evaluate("""el => {
        const text = el.firstChild;
        const start = text.textContent.indexOf("PortWatch");
        const range = new Range();
        range.setStart(text,start); range.setEnd(text,start+9);
        const selection = getSelection();
        selection.removeAllRanges(); selection.addRange(range);
    }""")
    page.get_by_role("button", name="Use selected text").click()
    assert page.get_by_label("Response match").input_value() == "some"
    assert page.get_by_label("Patterns (one per line, or one regex)").input_value() == "PortWatch"
    page.once("dialog", lambda dialog: dialog.accept())
    page.goto(base+"/")
    for name,path in [("overview","/"),("settings","/settings"),("accounts","/settings/accounts"),("certificates","/settings/tls"),("login","/login")]:
        for width in [1440,390]:
            page.set_viewport_size(dict(width=width,height=900))
            page.goto(base+path)
            if path=="/":
                page.get_by_role("link",name="Add an endpoint").wait_for()
                assert page.locator("#endpointNav").is_hidden()
                assert page.locator("header").evaluate("el => getComputedStyle(el).display") == "flex"
                assert page.locator("header").evaluate("el => getComputedStyle(el).backgroundColor") == "rgba(0, 0, 0, 0)"
            if path=="/settings":
                page.get_by_role("button",name="Add endpoint").wait_for()
            if path=="/settings/tls":
                page.get_by_label("Certificate source").select_option("uploaded")
                page.get_by_label("Unencrypted private key").wait_for()
                assert page.get_by_role("heading", name="Currently active").is_visible()
                assert page.get_by_text("Unsaved changes").is_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"),name
            page.screenshot(path=str(out/f"{name}-{width}.png"),full_page=True)
    # Exercise live dashboard transitions using local browser fixtures only.
    checks = [dict(name="TCP :22",label="TCP 22",expected="Connected",result="ok"),
              dict(name="DNS A resolver.example.test",label="DNS A",expected="Answered",result="timeout"),
              dict(name="HTTPS /health",label="HTTPS 443",expected="200",result="Pending")]
    device = dict(name="Lab switch",status="Failing",checks=checks,location="Lab / Port 1",
                  threshold=180,since=100,reserved=False,events=[])
    fixture = dict(admin=False,version="test",dry_run=True,now=101,unifi=dict(state="Up",checked=101),
                   devices=[device,dict(device,name="Spare",status="Healthy",checks=checks[:1]),
                        dict(device,name="Starting",status="Pending",checks=checks[2:]),
                        dict(device,name="Maintenance",resets_enabled=False,checks=[dict(checks[0],result="timeout")])])
    page.route("**/api/status", lambda route: route.fulfill(json=fixture))
    for width in (1440,390):
        page.set_viewport_size(dict(width=width,height=900))
        page.goto(base+"/")
        endpoint = page.get_by_role("button", name="Lab switch", exact=False)
        pills = page.locator(".hero").get_by_role("group",name="Individual check results").locator(".check-pill")
        pills.last.wait_for()
        assert pills.count()==3
        assert pills.evaluate_all("els => els.map(e => e.dataset.state)") == ["passed","failed","pending"]
        menu = page.get_by_role("navigation",name="Endpoints")
        assert menu.locator("button .check-label").all_text_contents()==["Fail","Pass","Pending","Fail"]
        assert pills.locator(".check-label").all_text_contents()==["TCP 22","DNS A","HTTPS 443"]
        assert endpoint.get_attribute("aria-pressed")=="true"
        assert page.locator("#checks").get_by_text("timeout").is_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(out/f"endpoint-checks-{width}.png"),full_page=True)
        menu.get_by_role("button",name="Maintenance",exact=False).click()
        assert page.locator("#checks .check-label").inner_text()=="Failed"
        assert page.locator("#checks .check-reason").inner_text()=="timeout"
        assert page.locator("#value").inner_text()=="Fail"
        assert page.get_by_text("Automatic PoE resets off",exact=True).is_visible()
        page.get_by_role("button", name="Spare", exact=False).click()
        assert pills.locator(".check-label").all_text_contents()==["TCP 22"]
        assert page.locator("#checks .check-pill").count()==1
    endpoint.focus()
    checks[1]["result"]="ok"
    checks[2]["result"]="ok"
    device["status"]="Healthy"
    endpoint.get_by_text("Pass",exact=True).wait_for()
    assert endpoint.evaluate("e => e === document.activeElement")
    assert page.locator("#title").inner_text()=="Spare"
    endpoint.click()
    assert pills.evaluate_all("els => els.map(e => e.dataset.state)")==["passed"]*3
    browser.close()
