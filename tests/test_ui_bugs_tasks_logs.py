"""Regression tests for GW-02, GW-03, GW-05, GW-06, GW-08, GW-09, and GW-11."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from gitwarden import logs
from gitwarden.config import Config
from gitwarden.db import Store
from gitwarden.git import run
from gitwarden.i18n import LANG_COOKIE, render
from gitwarden.provision import format_webhook_summary, provision_target
from gitwarden.web import create_app
from tests.conftest import commit, make_source

PASSWORD = "pw-ui-bugs-test"


@pytest.fixture
def config(tmp_path):
    return Config(data_dir=tmp_path / "data", admin_password=PASSWORD)


@pytest.fixture
def client(config):
    app = create_app(config, start_scheduler=False)
    with TestClient(app) as test_client:
        yield test_client


def _login(client: TestClient) -> None:
    response = client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
    assert response.status_code == 303


def _csrf(client: TestClient, path: str = "/") -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', client.get(path).text)
    assert match, f"{path} missing csrf field"
    return match.group(1)


def _add_platform_access(store: Store, name: str = "Forgejo", kind: str = "forgejo") -> int:
    cred_id = store.add_cred(f"cred-{name}", "https", username="bot", secret="tok-secret")
    instance_id = store.add_instance(name, kind, f"https://{name.lower()}.example")
    return store.add_access(instance_id, "backup", cred_id)


def _add_healthy_target(store: Store, task_id: int, name: str = "NAS") -> int:
    target_id = store.add_target(
        task_id,
        name,
        "https://backup.example/main.git",
        "https://backup.example/history.git",
    )
    store.set_bound(target_id, True)
    store.set_target_status(target_id, "ok", "Sync completed")
    return target_id


# --- GW-02: Wizard step 2 and step 3 primary submit button is first in DOM ---


def test_gw02_wizard_step2_and_step3_primary_submit_first_in_dom(client, config):
    _login(client)
    source = make_source(config.data_dir.parent / "gw02-source")
    commit(source, "initial")
    main = config.data_dir.parent / "gw02-main.git"
    history = config.data_dir.parent / "gw02-history.git"
    run(None, "init", "--bare", str(main))
    run(None, "init", "--bare", str(history))

    source_data = {
        "name": "gw02-task",
        "source_url": str(source),
        "source_cred_id": "",
        "interval_minutes": "60",
        "enabled": "on",
    }

    step2 = client.post(
        "/tasks/new",
        data={"csrf": _csrf(client, "/tasks/new"), "step": "source", **source_data},
    )
    assert step2.status_code == 200
    assert ".wizard-actions{justify-content:space-between;flex-direction:row-reverse}" in step2.text
    step2_form = step2.text.split('action="/tasks/new"', 1)[1].split("</form>", 1)[0]
    step2_submits = re.findall(r'<button[^>]*type="submit"[^>]*>.*?</button>', step2_form)
    assert len(step2_submits) == 2
    assert 'name="back"' not in step2_submits[0]
    assert "Next: review" in step2_submits[0]
    assert 'name="back"' in step2_submits[1]

    step3 = client.post(
        "/tasks/new",
        data={
            "csrf": _csrf(client, "/tasks/new"),
            "step": "targets",
            "mode": "manual",
            "main_url": str(main),
            "history_url": str(history),
            "target_cred_id": "",
            **source_data,
        },
    )
    assert step3.status_code == 200
    step3_form = step3.text.split('action="/tasks/new"', 1)[1].split("</form>", 1)[0]
    step3_submits = re.findall(r'<button[^>]*type="submit"[^>]*>.*?</button>', step3_form)
    assert len(step3_submits) == 2
    assert 'name="back"' not in step3_submits[0]
    assert "Create and run" in step3_submits[0]
    assert 'name="back"' in step3_submits[1]


# --- GW-03: Provisioned target initial sync shows neutral collapsible notice, never raw JSON ---


def test_gw03_webhook_summary_is_human_readable_never_json():
    empty_hooks = {
        "demo": {"repository": [], "organization": [], "system": []},
        "demo-history": {"repository": [], "organization": [], "system": []},
    }
    en_empty = render(format_webhook_summary(empty_hooks, forgejo=True), "en")
    zh_empty = render(format_webhook_summary(empty_hooks, forgejo=True), "zh_CN")
    assert "{" not in en_empty and "}" not in en_empty
    assert "{" not in zh_empty and "}" not in zh_empty
    assert "No repository, organization, or system webhooks" in en_empty
    assert "未通过 API 检测到" in zh_empty

    non_empty_hooks = {
        "demo": {
            "repository": [{"id": 7, "type": "gitea", "active": True}],
            "organization": [],
            "system": [{"id": 2, "type": "slack", "active": False}],
        },
        "demo-history": {"repository": [], "organization": [], "system": []},
    }
    en_found = render(format_webhook_summary(non_empty_hooks, forgejo=False), "en")
    zh_found = render(format_webhook_summary(non_empty_hooks, forgejo=False), "zh_CN")
    assert "{" not in en_found and "}" not in en_found
    assert "demo (repository: #7 gitea, active)" in en_found
    assert "demo (system: #2 slack, inactive)" in en_found
    assert "demo (仓库: #7 gitea, 已启用)" in zh_found
    assert "demo (系统: #2 slack, 已停用)" in zh_found


def test_gw03_provisioned_target_initial_sync_shows_neutral_notice_not_error(
    client, config, monkeypatch
):
    _login(client)
    store = Store(config.data_dir)
    access_id = _add_platform_access(store, "Forgejo-UK", "forgejo")
    source = make_source(config.data_dir.parent / "gw03-source")
    commit(source, "initial")
    main_bare = config.data_dir.parent / "gw03-main.git"
    hist_bare = config.data_dir.parent / "gw03-history.git"
    run(None, "init", "--bare", str(main_bare))
    run(None, "init", "--bare", str(hist_bare))
    task_id = store.add_task("hello-world-trial", str(source))

    from gitwarden.platform import PlatformError

    created = set()

    def get_repo(owner, repo_name):
        if repo_name not in created:
            raise PlatformError("404", status=404)
        url = str(main_bare) if repo_name == "hello-world-trial" else str(hist_bare)
        return {"private": True, "mirror": False, "clone_url": url}

    def create_repo(owner, repo_name, private=True):
        created.add(repo_name)
        return {"name": repo_name}

    fake_client = SimpleNamespace(
        whoami=lambda: {"login": "bot"},
        get_repo=get_repo,
        create_repo=create_repo,
        harden=lambda *_: None,
        protect_tags=lambda *_: None,
        list_hooks=lambda *_: {"repository": [], "organization": [], "system": []},
    )
    monkeypatch.setattr("gitwarden.provision.client_from_store", lambda *_: fake_client)

    provision_target(store, config.data_dir, task_id, access_id, "gw-backup", "hello-world-trial")
    # Simulate initial backup currently running
    store.start_run(task_id, initial_backup=True)

    for lang, expected_summary, forbidden_alert in (
        ("en", "Webhook check (none found)", "Why paused"),
        ("zh_CN", "Webhook 检查（未检测到）", "为何暂停"),
    ):
        client.cookies.set(LANG_COOKIE, lang)
        page = client.get(f"/tasks/{task_id}")
        assert page.status_code == 200
        assert "notice error" not in page.text
        assert "target-attention" not in page.text
        assert forbidden_alert not in page.text
        assert '{"hello-world-trial"' not in page.text
        assert '<details class="notice info webhook-notice">' in page.text
        assert expected_summary in page.text


# --- GW-05: Wizard transitions do not pollute activity log + localized Details ---


def test_gw05_wizard_transitions_skip_activity_and_details_are_localized(client, config):
    _login(client)
    source = make_source(config.data_dir.parent / "gw05-source")
    commit(source, "initial")
    main = config.data_dir.parent / "gw05-main.git"
    history = config.data_dir.parent / "gw05-history.git"
    run(None, "init", "--bare", str(main))
    run(None, "init", "--bare", str(history))
    client.app.state.scheduler.trigger = lambda _tid: None

    source_data = {
        "name": "gw05-task",
        "source_url": str(source),
        "source_cred_id": "",
        "interval_minutes": "60",
        "enabled": "on",
    }
    target_data = {
        "mode": "manual",
        "main_url": str(main),
        "history_url": str(history),
        "target_cred_id": "",
    }
    csrf = _csrf(client, "/tasks/new")

    # Step 1 -> 2, Step 2 -> 3, Back, and failed Step 3 (missing prereqs)
    assert (
        client.post("/tasks/new", data={"csrf": csrf, "step": "source", **source_data}).status_code
        == 200
    )
    assert (
        client.post(
            "/tasks/new",
            data={"csrf": csrf, "step": "targets", **source_data, **target_data},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/tasks/new",
            data={"csrf": csrf, "step": "review", "back": "1", **source_data, **target_data},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/tasks/new",
            data={"csrf": csrf, "step": "review", **source_data, **target_data},
        ).status_code
        == 400
    )

    store = Store(config.data_dir)
    rows, _ = logs.query_activity(store, category="task")
    assert [r for r in rows if r["action"] == "task.create"] == []

    # Final submit creates the task -> writes exactly 1 task.create entry
    created = client.post(
        "/tasks/new",
        data={
            "csrf": csrf,
            "step": "review",
            **source_data,
            **target_data,
            "confirm_writer": "on",
            "confirm_private": "on",
            "confirm_no_ci": "on",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    rows, _ = logs.query_activity(store, category="task")
    assert len([r for r in rows if r["action"] == "task.create"]) == 1

    # Add a status=400 activity entry to check error detail localization too
    logs.add_activity(store, "task.update", "/tasks/1/edit", "status=400", "127.0.0.1")

    client.cookies.set(LANG_COOKIE, "zh_CN")
    zh_activity = client.get("/logs", params={"tab": "activity"}).text
    assert ">成功<" in zh_activity
    assert ">失败（HTTP 400）<" in zh_activity
    assert ">success<" not in zh_activity

    client.cookies.set(LANG_COOKIE, "en")
    en_activity = client.get("/logs", params={"tab": "activity"}).text
    assert ">Succeeded<" in en_activity
    assert ">Failed (HTTP 400)<" in en_activity


# --- GW-06: Overview Incomplete backups matches Needs attention for disabled tasks ---


def test_gw06_overview_incomplete_excludes_disabled_tasks(client, config):
    _login(client)
    store = Store(config.data_dir)
    healthy = store.add_task("healthy-one", "https://source.example/healthy.git")
    _add_healthy_target(store, healthy)
    store.add_task("disabled-unbound", "https://source.example/disabled.git", enabled=False)

    page = client.get("/").text
    stat_re = r'<div class="card stat[^"]*">.*?<strong[^>]*>(\d+)</strong>'
    stats_numbers = re.findall(stat_re, page, re.S)
    # Order: active, healthy, attention, incomplete
    assert stats_numbers == ["1", "1", "0", "0"]
    assert "No tasks need attention." in page
    # Disabled task row should show Disabled pill, not Incomplete backup pill
    disabled_row = page.split("disabled-unbound", 1)[1].split("</tr>", 1)[0]
    assert "Disabled" in disabled_row
    assert "Incomplete backup" not in disabled_row

    # Adding an enabled incomplete task increments both attention and incomplete
    store.add_task("enabled-unbound", "https://source.example/unbound.git", enabled=True)
    page2 = client.get("/").text
    stats_numbers2 = re.findall(stat_re, page2, re.S)
    assert stats_numbers2 == ["2", "1", "1", "1"]


# --- GW-08: Healthy target uses secondary "Sync now" & no duplicate entry points ---


def test_gw08_healthy_target_button_and_no_duplicate_entry_points(client, config):
    _login(client)
    store = Store(config.data_dir)
    task_id = store.add_task("gw08-task", "https://source.example/gw08.git")
    healthy_id = _add_healthy_target(store, task_id, "healthy-target")
    failed_id = store.add_target(
        task_id,
        "failed-target",
        "https://backup.example/f-main.git",
        "https://backup.example/f-history.git",
    )
    store.set_bound(failed_id, True)
    store.set_target_status(failed_id, "failed", "push failed")

    en_page = client.get(f"/tasks/{task_id}").text
    # No duplicate jump links
    assert 'href="#edit"' not in en_page
    assert 'href="#add-target"' not in en_page
    assert en_page.count('id="edit"') == 1
    assert en_page.count('id="add-target"') == 1

    # Healthy target has secondary "Sync now"
    assert (
        f'action="/targets/{healthy_id}/retry" class="inline">'
        f'<input type="hidden" name="csrf" value="' in en_page
    )
    healthy_marker = f'action="/targets/{healthy_id}/retry"'
    healthy_action = en_page.split(healthy_marker, 1)[1].split("</form>", 1)[0]
    assert 'class="secondary small"' in healthy_action
    assert ">Sync now</button>" in healthy_action

    # Failed target has primary "Retry"
    failed_marker = f'action="/targets/{failed_id}/retry"'
    failed_action = en_page.split(failed_marker, 1)[1].split("</form>", 1)[0]
    assert 'class="small"' in failed_action
    assert ">Retry</button>" in failed_action

    # Chinese localization
    client.cookies.set(LANG_COOKIE, "zh_CN")
    zh_page = client.get(f"/tasks/{task_id}").text
    zh_healthy = zh_page.split(f'action="/targets/{healthy_id}/retry"', 1)[1].split("</form>", 1)[0]
    assert ">立即同步</button>" in zh_healthy


# --- GW-09: Logs runs fallback label, timestamp nowrap, no stray +, 0 runs summary ---


def test_gw09_logs_runs_fallback_nowrap_no_plus_and_zero_runs(client, config):
    _login(client)
    store = Store(config.data_dir)

    # 0 runs -> "0 runs" / "共 0 条运行记录"
    en_empty = client.get("/logs").text
    assert "0 runs" in en_empty
    assert "0–0" not in en_empty
    assert "details.run>summary:after{content:none}" in en_empty
    assert ".run-time,.log-time{white-space:nowrap;flex:none}" in en_empty

    client.cookies.set(LANG_COOKIE, "zh_CN")
    zh_empty = client.get("/logs").text
    assert "共 0 条运行记录" in zh_empty
    assert "0–0" not in zh_empty

    # Empty message runs fall back to run type instead of "No message" / "无消息"
    task_id = store.add_task("gw09-task", "https://source.example/gw09.git")
    initial_run = store.start_run(task_id, initial_backup=True)
    store.finish_run(initial_run, "ok", "")
    sync_run = store.start_run(task_id, initial_backup=False)
    store.finish_run(sync_run, "ok", "")

    zh_runs = client.get("/logs").text
    assert "无消息" not in zh_runs
    assert "首次备份" in zh_runs
    assert "常规同步" in zh_runs

    client.cookies.set(LANG_COOKIE, "en")
    en_runs = client.get("/logs").text
    assert "No message" not in en_runs
    assert "Initial backup" in en_runs
    assert "Sync" in en_runs


# --- GW-11: Wizard copy, interval unit, single-platform default, field names, tasks pagination ---


def test_gw11_wizard_copy_defaults_field_names_and_tasks_pagination(client, config):
    _login(client)
    store = Store(config.data_dir)
    access_id = _add_platform_access(store, "Forgejo-One", "forgejo")

    # zh_CN wizard subtitle ends with Chinese period, interval label includes unit
    client.cookies.set(LANG_COOKIE, "zh_CN")
    zh_step1 = client.get("/tasks/new").text
    assert 'href="/platforms">连接平台</a>。' in zh_step1
    assert 'href="/platforms">连接平台</a>.' not in zh_step1
    assert "同步间隔（分钟）" in zh_step1
    # Single platform exists -> default mode is platform
    assert 'name="mode" value="platform"' in zh_step1

    # Step 2 auto-preselects the single platform access & separates Repository name vs Target name
    zh_step2 = client.get("/tasks/new", params={"step": "targets"}).text
    assert f'<option value="{access_id}" selected>' in zh_step2
    assert "仓库名称" in zh_step2
    assert "目标名称" in zh_step2

    client.cookies.set(LANG_COOKIE, "en")
    en_step1 = client.get("/tasks/new").text
    assert "Sync interval (minutes)" in en_step1
    en_step2 = client.get("/tasks/new", params={"step": "targets"}).text
    assert "Repository name" in en_step2
    assert "Target name" in en_step2

    # /tasks with 1 page hides Prev/Next buttons and includes CSS :has() bulk-bar styling
    store.add_task("single-page-task", "https://source.example/single.git")
    tasks_one_page = client.get("/tasks").text
    assert "Previous" not in tasks_one_page
    assert "Next" not in tasks_one_page
    assert ':not(:has(input[name="task_ids"]:checked)) .bulk-bar button' in tasks_one_page

    # /tasks with > 20 tasks shows Prev/Next buttons
    for idx in range(21):
        store.add_task(f"many-{idx:02d}", f"https://source.example/many-{idx:02d}.git")
    tasks_two_pages = client.get("/tasks").text
    assert "Previous" in tasks_two_pages
    assert "Next" in tasks_two_pages
