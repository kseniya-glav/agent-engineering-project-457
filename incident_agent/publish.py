"""Publish the verified tree: blobs, tree, commit, branch, PR (docs/contracts.md)."""

from __future__ import annotations

import base64
import time
from typing import Any

import httpx

from .models import GithubConfig
from .workspace import Workspace, _run_git

CI_TIMEOUT_MS_DEFAULT = 300_000
PULL_REQUEST_TEMPLATE = """## Причина

{reason}

## Изменение поведения

{behavior}

## Воспроизведение на исходной версии

{regression}

## Результаты проверок

{checks}

Closes #{issue_number}

baseSha: {base_sha}
treeSha: {tree_sha}
localCommitSha: {local_commit_sha}

## Риски

{risks}

## Границы проверки

{verification}

## Как отменить изменение

Отменить коммит в ветке (`git revert {commit_sha}`) и закрыть PR. Возврат версии
не отменяет изменения данных: заказы и записи журнала, созданные после
применения, остаются в базе приложения.
"""


class PublishError(Exception):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


def _api_base(github: GithubConfig) -> str:
    return (github.apiBase or "https://api.github.com").rstrip("/")


def _headers() -> dict[str, str]:
    import os

    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GH_PAT", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _check_target(github: GithubConfig) -> None:
    if (
        "/" not in github.repository
        or github.repository.lower() == "hexlet-components/incident-lab"
    ):
        raise PublishError("GITHUB_TARGET_DENIED", github.repository)


def _post(github: GithubConfig, path: str, payload: dict) -> httpx.Response:
    url = f"{_api_base(github)}/repos/{github.repository}{path}"
    return httpx.post(url, headers=_headers(), json=payload, timeout=30)


def _get(github: GithubConfig, path: str, params: dict | None = None) -> httpx.Response:
    url = f"{_api_base(github)}/repos/{github.repository}{path}"
    return httpx.get(url, headers=_headers(), params=params or {}, timeout=30)


def _patch(github: GithubConfig, path: str, payload: dict) -> httpx.Response:
    url = f"{_api_base(github)}/repos/{github.repository}{path}"
    return httpx.patch(url, headers=_headers(), json=payload, timeout=30)


def verified_tree_sha(workspace: Workspace) -> str:
    """Tree SHA of the verified local commit (must equal the published one)."""
    return _run_git(["rev-parse", "HEAD^{tree}"], workspace.root)


def local_commit_sha(workspace: Workspace) -> str:
    return _run_git(["rev-parse", "HEAD"], workspace.root)


def _create_blobs_and_tree(github: GithubConfig, base_tree: str, files: dict[str, str]) -> str:
    items: list[dict[str, Any]] = []
    for path, content in sorted(files.items()):
        resp = _post(
            github,
            "/git/blobs",
            {
                "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
                "encoding": "base64",
            },
        )
        if resp.status_code >= 400:
            raise PublishError("GITHUB_ERROR", f"blob {path}: {resp.text[:300]}")
        items.append({"path": path, "mode": "100644", "type": "blob", "sha": resp.json()["sha"]})
    resp = _post(github, "/git/trees", {"base_tree": base_tree, "tree": items})
    if resp.status_code >= 400:
        raise PublishError("GITHUB_ERROR", f"tree: {resp.text[:300]}")
    return resp.json()["sha"]


def _branch_head(github: GithubConfig, branch: str) -> str | None:
    resp = _get(github, f"/git/ref/heads/{branch}")
    if resp.status_code == 404:
        return None
    if resp.status_code >= 400:
        raise PublishError("GITHUB_ERROR", f"ref: {resp.text[:300]}")
    return resp.json()["object"]["sha"]


def _create_commit(github: GithubConfig, tree: str, parents: list[str], message: str) -> str:
    resp = _post(github, "/git/commits", {"tree": tree, "parents": parents, "message": message})
    if resp.status_code >= 400:
        raise PublishError("GITHUB_ERROR", f"commit: {resp.text[:300]}")
    return resp.json()["sha"]


def _ensure_branch(github: GithubConfig, branch: str, base_sha: str, commit_sha: str) -> None:
    head = _branch_head(github, branch)
    if head is None:
        resp = _post(github, "/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit_sha})
        if resp.status_code == 422:
            # Lost race: the branch now exists; fast-forward it to our commit.
            head = _branch_head(github, branch)
            if head == commit_sha:
                return
        elif resp.status_code >= 400:
            raise PublishError("GITHUB_ERROR", f"ref create: {resp.text[:300]}")
        else:
            return
    if head == commit_sha:
        return
    resp = _patch(
        github,
        f"/git/refs/heads/{branch}",
        {"sha": commit_sha, "force": False},
    )
    if resp.status_code == 422:
        raise PublishError(
            "GITHUB_ERROR",
            f"non-fast-forward update of {branch}: remote tip {head}",
        )
    if resp.status_code >= 400:
        raise PublishError("GITHUB_ERROR", f"ref update: {resp.text[:300]}")


def find_pr_by_head(github: GithubConfig, branch: str) -> dict[str, Any] | None:
    resp = _get(github, "/pulls", {"state": "open", "head": f"{github.repository}:{branch}"})
    if resp.status_code >= 400:
        return None
    prs = resp.json()
    return prs[0] if prs else None


def open_or_update_pr(
    github: GithubConfig,
    branch: str,
    base: str,
    title: str,
    body: str,
) -> dict[str, Any]:
    existing = find_pr_by_head(github, branch)
    if existing is not None:
        resp = _patch(github, f"/pulls/{existing['number']}", {"title": title, "body": body})
        if resp.status_code < 400:
            existing = resp.json()
        return _pr_result(existing)
    resp = _post(
        github,
        "/pulls",
        {"title": title, "head": branch, "base": base, "body": body},
    )
    if resp.status_code in (402, 422, 500, 502, 503, 504):
        # Lost-response race (fault 502) or a duplicate attempt: the write may
        # have succeeded before the response was lost — check the real state.
        existing = find_pr_by_head(github, branch)
        if existing is not None:
            if resp.status_code != 422:
                return _pr_result(existing)
            # 422 without an existing PR: fall through to the error below.
        elif resp.status_code != 422:
            raise PublishError("GITHUB_ERROR", f"pulls: {resp.text[:300]}")
    if resp.status_code >= 400:
        raise PublishError("GITHUB_ERROR", f"pulls: {resp.text[:300]}")
    return _pr_result(resp.json())


def _pr_result(pr: dict[str, Any]) -> dict[str, Any]:
    return {
        "prUrl": pr.get("html_url", ""),
        "prNumber": pr.get("number"),
    }


def changed_files_from_original(workspace: Workspace) -> dict[str, str]:
    return workspace.changed_from_original()


def publish_fix(
    github: GithubConfig,
    workspace: Workspace,
    branch: str,
    issue_number: int,
    title: str,
    reason: str,
    behavior: str,
    regression: str,
    checks: str,
    base_sha: str,
    tree_sha: str,
    local_commit_sha: str,
) -> dict[str, Any]:
    """Publish the verified tree as a commit on branch and open/update the PR."""
    _check_target(github)
    files = changed_files_from_original(workspace)
    if not files:
        raise PublishError("NO_CHANGE", "candidate produced no file changes")
    head = _branch_head(github, branch)
    # The remote only knows commits it created or cloned: parent the new commit
    # on the remote branch tip, or on the base revision for the first publish.
    parent = head or base_sha
    # base_tree must be a tree the remote knows: the original revision's tree.
    base_tree = _run_git(["rev-parse", f"{base_sha}^{{tree}}"], workspace.root)
    remote_tree = _create_blobs_and_tree(github, base_tree, files)
    if remote_tree != tree_sha:
        raise PublishError(
            "TREE_MISMATCH",
            f"published {remote_tree} != verified {tree_sha}",
        )
    commit = _create_commit(github, tree_sha, [parent], title)
    _ensure_branch(github, branch, base_sha, commit)
    body = PULL_REQUEST_TEMPLATE.format(
        reason=reason,
        behavior=behavior,
        regression=regression,
        checks=checks,
        issue_number=issue_number,
        base_sha=base_sha,
        tree_sha=tree_sha,
        local_commit_sha=local_commit_sha,
        commit_sha=commit,
        risks="- Изменены клиентское формирование URL и обработка запроса сервером; см. diff PR.",
        verification="Локальные проверки (регрессия на исходной версии, тесты, линтер, сценарий) выполнены агентом; CI приложения — отдельно по этому коммиту.",
    )
    pr = open_or_update_pr(github, branch, github.base, title, body)
    return {
        "branch": branch,
        "commitSha": commit,
        "treeSha": tree_sha,
        **pr,
    }


def fetch_ci_status(github: GithubConfig, commit_sha: str) -> dict[str, Any]:
    """CI result for the published commit: success / failure / pending."""
    resp = _get(github, f"/commits/{commit_sha}/check-runs")
    if resp.status_code == 404:
        return {"ciStatus": "pending", "ciUrl": None}
    if resp.status_code >= 400:
        return {"ciStatus": "pending", "ciUrl": None, "detail": resp.text[:300]}
    runs = resp.json().get("check_runs", [])
    if not runs:
        return {"ciStatus": "pending", "ciUrl": None}
    url = None
    statuses: list[str] = []
    for run in runs:
        if run.get("name") in ("check", "lint"):
            conclusion = run.get("conclusion")
            statuses.append(conclusion or run.get("status") or "")
            url = url or run.get("html_url")
    text = " ".join(statuses)
    if "failure" in text or "timed_out" in text:
        return {"ciStatus": "failure", "ciUrl": url}
    if all(run.get("status") == "completed" for run in runs):
        return {"ciStatus": "success", "ciUrl": url}
    return {"ciStatus": "pending", "ciUrl": url}


def wait_for_ci(
    github: GithubConfig, commit_sha: str, timeout_ms: int | None = None
) -> dict[str, Any]:
    """Poll CI until completion or ciTimeoutMs (default 5 minutes)."""
    deadline = time.monotonic() + (timeout_ms or CI_TIMEOUT_MS_DEFAULT) / 1000
    last: dict[str, Any] = {"ciStatus": "pending", "ciUrl": None}
    while time.monotonic() < deadline:
        last = fetch_ci_status(github, commit_sha)
        if last["ciStatus"] != "pending":
            return last
        time.sleep(5)
    return last
