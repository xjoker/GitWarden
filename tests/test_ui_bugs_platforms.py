"""Regression tests for GW-01, GW-04, GW-07, and GW-10 (platforms & layout)."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from gitwarden.config import Config
from gitwarden.db import Store
from gitwarden.discovery import discover, preview
from gitwarden.scheduler import Scheduler
from gitwarden.web import create_app

PASSWORD = "pw-ui-bugs-platforms"


@pytest.fixture
def config(tmp_path):
    return Config(data_dir=tmp_path / "data", admin_password=PASSWORD)


@pytest.fixture
def client(config):
    app = create_app(config, start_scheduler=False)
    with TestClient(app) as test_client:
        yield test_client


def login(client):
    response = client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
    assert response.status_code == 303


def csrf_of(client, path):
    match = re.search(r'name="csrf" value="([^"]+)"', client.get(path).text)
    assert match, f"{path} missing csrf input"
    return match.group(1)


def bootstrap(config, *, discover_enabled: bool = True):
    store = Store(config.data_dir)
    cred_id = store.add_cred("forgejo-uk", "https", username="backup", secret="top-secret")
    instance_id = store.add_instance("Forgejo-UK", "forgejo", "https://git.uk.example")
    access_id = store.add_access(
        instance_id,
        "uk-access",
        cred_id,
        discover_enabled=discover_enabled,
    )
    return store, cred_id, instance_id, access_id


def test_gw01_add_instance_outside_page_header_and_flex_start(client, config):
    bootstrap(config)
    login(client)

    response = client.get("/platforms")
    assert response.status_code == 200
    html = response.text

    # .page-header uses align-items:flex-start instead of flex-end
    assert "main>header,.page-header{display:flex;flex-wrap:wrap;align-items:flex-start;" in html
    assert "align-items:flex-end;justify-content:space-between" not in html

    # <details class="card instance-add"> is placed AFTER </header>, not inside .page-header
    header_end = html.index("</header>")
    instance_add_pos = html.index('<details class="card instance-add"')
    assert instance_add_pos > header_end

    # Expanded card has ample width (>= 340px)
    assert ".instance-add[open]{width:min(100%,520px);min-width:min(100%,340px);" in html
    assert "<script" not in html


def test_gw04_defaults_targets_only_mode_and_button_order(client, config, monkeypatch):
    store, cred_id, instance_id, access_id = bootstrap(config)
    login(client)

    # New access defaults to auto_enable=0, discover_enabled=1
    access = store.get_access(access_id)
    assert access["auto_enable"] == 0
    assert access["discover_enabled"] == 1

    page = client.get(f"/platforms?access_id={access_id}")
    assert page.status_code == 200
    html = page.text

    # Add-access form has auto_enable unchecked by default
    add_form_match = re.search(
        r'<form method="post" action="/accesses".*?</form>', html, flags=re.S
    )
    assert add_form_match
    auto_enable_input = re.search(
        r'<input type="checkbox" name="auto_enable" value="1"[^>]*>', add_form_match.group(0)
    )
    assert auto_enable_input
    assert "checked" not in auto_enable_input.group(0)

    # In access editor, "Preview with these rules" appears BEFORE "Save and apply"
    preview_pos = html.index(f'formaction="/accesses/{access_id}/preview"')
    save_pos = html.index(f'formaction="/accesses/{access_id}"')
    assert preview_pos < save_pos

    # Creating a targets-only access via POST /accesses
    resp = client.post(
        "/accesses",
        data={
            "csrf": csrf_of(client, "/platforms"),
            "instance_id": str(instance_id),
            "name": "uk-targets-only",
            "cred_id": str(cred_id),
            "discover_enabled": "0",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    targets_only = next(a for a in store.list_accesses() if a["name"] == "uk-targets-only")
    assert targets_only["discover_enabled"] == 0
    assert targets_only["auto_enable"] == 0

    # Targets-only access page hides Discover now button and shows targets-only indicator
    to_page = client.get(f"/platforms?access_id={targets_only['id']}")
    assert to_page.status_code == 200
    assert f'action="/accesses/{targets_only["id"]}/discover"' not in to_page.text
    assert "Backup targets only" in to_page.text

    # POST /accesses/<id>/discover on targets-only access returns 400 and does not trigger discovery
    triggered: list[int] = []
    monkeypatch.setattr(
        client.app.state.scheduler,
        "trigger_discovery",
        lambda aid: triggered.append(aid),
    )
    disc_resp = client.post(
        f"/accesses/{targets_only['id']}/discover",
        data={"csrf": csrf_of(client, f"/platforms?access_id={targets_only['id']}")},
    )
    assert disc_resp.status_code == 400
    assert "Source discovery is disabled" in disc_resp.text
    assert triggered == []

    # Saving a targets-only access does NOT trigger discovery
    save_resp = client.post(
        f"/accesses/{targets_only['id']}",
        data={
            "csrf": csrf_of(client, f"/platforms?access_id={targets_only['id']}"),
            "name": "uk-targets-only",
            "cred_id": str(cred_id),
            "discover_enabled": "0",
        },
        follow_redirects=False,
    )
    assert save_resp.status_code == 303
    assert triggered == []

    # Targets-only access is STILL usable for provisioning backup targets on /tasks/<id>
    task_id = store.add_task("demo", "https://source.example/demo.git")
    task_html = client.get(f"/tasks/{task_id}").text
    assert "uk-targets-only" in task_html


def test_gw04_discovery_and_scheduler_skip_targets_only_access(tmp_path, monkeypatch):
    store = Store(tmp_path / "data")
    cred_id = store.add_cred("tok", "https", username="bot", secret="secret-val")
    instance_id = store.add_instance("Forgejo", "forgejo", "https://git.example.test")
    targets_only_id = store.add_access(instance_id, "targets-only", cred_id, discover_enabled=False)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("client_from_store must not be called for targets-only access")

    monkeypatch.setattr("gitwarden.discovery.client_from_store", fail_if_called)

    disc_result = discover(store, targets_only_id)
    assert disc_result.created == []
    assert disc_result.items == []
    assert store.list_tasks() == []

    prev_result = preview(store, targets_only_id)
    assert prev_result.created == []
    assert prev_result.items == []

    scheduler = Scheduler(store, tmp_path / "data")
    assert scheduler._due_items(datetime.now(UTC)) == []
    assert scheduler._most_overdue_seconds() == 0.0


def test_gw04_db_migration_adds_discover_enabled_column(tmp_path):
    data_dir = tmp_path / "legacy"
    data_dir.mkdir()
    db_path = data_dir / "gitwarden.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE creds(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
            kind TEXT NOT NULL, username TEXT, secret TEXT, private_key TEXT, known_hosts TEXT);
        CREATE TABLE instances(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
            kind TEXT NOT NULL, base_url TEXT NOT NULL);
        CREATE TABLE accesses(id INTEGER PRIMARY KEY, instance_id INTEGER NOT NULL,
            name TEXT NOT NULL, cred_id INTEGER NOT NULL,
            scope_mode TEXT NOT NULL DEFAULT 'all', owners TEXT NOT NULL DEFAULT '[]',
            include_forks INTEGER NOT NULL DEFAULT 0, include_archived INTEGER NOT NULL DEFAULT 1,
            include_public INTEGER NOT NULL DEFAULT 1, include_private INTEGER NOT NULL DEFAULT 1,
            rule_mode TEXT NOT NULL DEFAULT 'exclude', patterns TEXT NOT NULL DEFAULT '[]',
            auto_enable INTEGER NOT NULL DEFAULT 1, detailed_default INTEGER NOT NULL DEFAULT 0,
            default_sync_interval_minutes INTEGER NOT NULL DEFAULT 60,
            discover_interval_minutes INTEGER NOT NULL DEFAULT 60,
            next_discovery_at TEXT, consecutive_failures INTEGER NOT NULL DEFAULT 0,
            recent_durations TEXT NOT NULL DEFAULT '[]',
            last_discovery_at TEXT, last_discovery_summary TEXT);
        INSERT INTO creds(id,name,kind,username,secret) VALUES(1,'c','https','u','s');
        INSERT INTO instances(id,name,kind,base_url) VALUES(1,'i','gitea','https://g.example');
        INSERT INTO accesses(id,instance_id,name,cred_id) VALUES(1,1,'legacy',1);
        """
    )
    conn.commit()
    conn.close()

    store = Store(data_dir)
    migrated = store.get_access(1)
    assert migrated is not None
    assert migrated["discover_enabled"] == 1


def test_gw07_access_editor_spacing_and_css_has_hides_owners_on_all_scope(client, config):
    _, _, _, access_id = bootstrap(config)
    login(client)

    response = client.get(f"/platforms?access_id={access_id}")
    assert response.status_code == 200
    html = response.text

    assert "#access-editor{margin-top:16px}" in html
    assert (
        ".platform-fieldset:has(input[name=scope_mode][value=all]:checked) "
        ".owners-field{display:none}" in html
    )
    assert '<label class="field owners-field">' in html
    assert "<script" not in html
    assert "script-src 'none'" in response.headers.get("content-security-policy", "")


def test_gw10_one_click_language_buttons_narrow_sidebar_and_nowrap_tables(client, config):
    bootstrap(config)
    login(client)

    page = client.get("/creds")
    assert page.status_code == 200
    html = page.text

    # Zero-JS one-click EN | 中文 language submit buttons instead of select dropdown
    assert '<select name="lang"' not in html
    assert 'type="submit" name="lang" value="en"' in html
    assert 'type="submit" name="lang" value="zh_CN"' in html
    assert ">EN</button>" in html
    assert ">中文</button>" in html

    # Compact narrow-viewport sidebar rules and nowrap on buttons/table actions/status cells
    assert ".sidebar{width:100%;padding:10px 14px;" in html
    assert ".scheduler{display:none}" in html
    assert "td .actions{flex-wrap:nowrap}" in html
    assert ".cred-secret{color:var(--muted);white-space:nowrap}" in html
    assert "white-space:nowrap" in html
    assert "<script" not in html
    assert "script-src 'none'" in page.headers.get("content-security-policy", "")

    # Clicking 中文 submits directly to /lang with CSRF and switches locale
    lang_csrf_match = re.search(
        r'action="/lang"[^>]*>\s*<input type="hidden" name="csrf" value="([^"]+)"', html
    )
    assert lang_csrf_match
    switched = client.post(
        "/lang",
        data={"csrf": lang_csrf_match.group(1), "lang": "zh_CN", "next": "/creds"},
        follow_redirects=False,
    )
    assert switched.status_code == 303
    assert switched.headers["location"] == "/creds"
    zh_html = client.get("/creds").text
    assert "凭据" in zh_html
