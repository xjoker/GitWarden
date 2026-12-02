"""创建并加固一对全新目标仓；失败时保留已创建的仓库供管理员处理。"""

from pathlib import Path

from gitwarden import runner
from gitwarden.db import Store
from gitwarden.i18n import msg
from gitwarden.platform import PlatformError, client_from_store


def format_webhook_summary(
    hooks: dict[str, dict[str, list[dict[str, object]]]],
    *,
    forgejo: bool = False,
) -> str:
    """Format webhook inspection results as human-readable localized text (never raw JSON)."""
    entries: list[str] = []
    for repo_name, scopes in hooks.items():
        for scope, rows in scopes.items():
            if not rows:
                continue
            scope_label = (
                msg(f"provision.scope.{scope}")
                if scope in ("repository", "organization", "system")
                else scope
            )
            for hook in rows:
                hook_type = str(hook.get("type") or "webhook")
                hook_id = hook.get("id")
                ident = f"#{hook_id} {hook_type}" if hook_id is not None else hook_type
                state = msg(
                    "provision.webhook_active"
                    if hook.get("active")
                    else "provision.webhook_inactive"
                )
                entries.append(f"{repo_name} (" + scope_label + f": {ident}, " + state + ")")
    if not entries:
        return msg("provision.webhook_none_forgejo" if forgejo else "provision.webhook_none")
    prefix = msg("provision.webhook_notice_forgejo") if forgejo else ""
    return prefix + msg("provision.webhook_found", count=len(entries)) + "; ".join(entries)


def provision_target(
    store: Store, data_dir: Path, task_id: int, access_id: int, owner: str, name: str
) -> int:
    if store.get_task(task_id) is None:
        raise ValueError(msg("error.task_missing"))
    owner, name = owner.strip(), name.strip()
    if not owner or not name:
        raise ValueError(msg("provision.owner_name_required"))
    client = client_from_store(store, access_id)
    access = store.get_access(access_id)
    if not access:
        raise ValueError(msg("error.access_missing"))
    instance = store.get_instance(access["instance_id"])
    if not instance:
        raise ValueError(msg("error.instance_missing"))
    names = (name, f"{name}-history")
    for repo_name in names:
        try:
            client.get_repo(owner, repo_name)
        except PlatformError as exc:
            if exc.status != 404:
                raise
        else:
            raise PlatformError(msg("provision.exists", repo=f"{owner}/{repo_name}"))

    created = []
    try:
        username = client.whoami()["login"]
        for repo_name in names:
            client.create_repo(owner, repo_name, private=True)
            created.append(f"{owner}/{repo_name}")
            client.harden(owner, repo_name)
        client.protect_tags(owner, names[1], "gw/*", username)
        repos = [client.get_repo(owner, repo_name) for repo_name in names]
        for repo_name, repo in zip(names, repos, strict=True):
            if repo["private"] is not True or repo["mirror"] is not False:
                raise PlatformError(msg("provision.check_failed", repo=f"{owner}/{repo_name}"))
        # webhook 配置可能含令牌；只保存管理员确认所需的身份、类型和启用状态。
        hooks = {
            repo_name: {
                scope: [{key: hook.get(key) for key in ("id", "type", "active")} for hook in rows]
                for scope, rows in client.list_hooks(owner, repo_name).items()
            }
            for repo_name in names
        }
        target_id = store.add_target(
            task_id,
            f"{instance['name']}/{owner}/{name}",
            repos[0]["clone_url"],
            repos[1]["clone_url"],
            access["cred_id"],
        )
        runner.bind_target(store, data_dir, target_id)
        summary = format_webhook_summary(hooks, forgejo=instance["kind"] == "forgejo")
        store.set_target_status(target_id, None, summary)
        return target_id
    except Exception as exc:
        detail = str(exc)
        for secret in sorted(set(store.secret_values()), key=len, reverse=True):
            detail = detail.replace(secret, "***")
        if created:
            detail += msg("provision.created_left", repos=", ".join(created))
        raise PlatformError(detail, status=getattr(exc, "status", None)) from None
