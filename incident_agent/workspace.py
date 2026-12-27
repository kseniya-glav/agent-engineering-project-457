"""Workspace: a real Git copy of the application for one run."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .models import Repository, SdkEvent

FORBIDDEN_MARKERS = (".git", "node_modules", ".env")


def _app_env() -> dict[str, str]:
    """Clean environment for application commands: no model keys, no GitHub token."""
    keep = {"PATH", "HOME", "LANG", "LC_ALL", "SHELL", "TMPDIR", "APP_PNPM_STORE"}
    return {k: v for k, v in os.environ.items() if k in keep}


class WorkspaceError(Exception):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


def _run_git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise WorkspaceError("GIT_ERROR", proc.stderr.strip() or proc.stdout.strip())
    return proc.stdout.strip()


class Workspace:
    def __init__(self, root: Path):
        self.root = root
        self.base_sha = _run_git(["rev-parse", "HEAD"], root)
        # The original revision the copy was created from; stays fixed while
        # candidate commits move HEAD forward.
        self.original_sha = self.base_sha

    @classmethod
    def from_repository(
        cls, repository: Repository, event: SdkEvent, var_dir: Path, install_deps: bool = False
    ) -> "Workspace":
        var_dir.mkdir(parents=True, exist_ok=True)
        if repository.files is not None:
            work = var_dir / "app-copy"
            ws = cls._from_files(repository.files, event, work, ref=repository.ref)
        else:
            if not repository.url:
                raise WorkspaceError("SOURCE_ERROR", "repository url or files required")
            work = var_dir / "app-clone"
            ws = cls._from_url(repository.url, repository.ref, event, work)
        if install_deps:
            ws.install_dependencies()
        return ws

    def install_dependencies(self) -> None:
        """Set up app dependencies once; needed before running app commands."""
        if (self.root / "node_modules" / ".pnpm").exists():
            return
        store = os.environ.get("APP_PNPM_STORE") or str(self.root.parent / "pnpm-store")
        proc = subprocess.run(
            [
                "pnpm",
                "install",
                "--frozen-lockfile",
                "--ignore-scripts",
                "--prefer-offline",
                "--store-dir",
                store,
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=600,
            env=_app_env(),
            check=False,
        )
        if proc.returncode != 0:
            raise WorkspaceError("APPLICATION_SETUP_FAILED", (proc.stderr or proc.stdout)[-2000:])

    @classmethod
    def _from_files(
        cls, files: dict[str, str], event: SdkEvent, work: Path, ref: str | None = None
    ) -> "Workspace":
        if work.exists():
            import shutil

            shutil.rmtree(work)
        work.mkdir(parents=True)
        _run_git(["init", "-q"], work)
        _run_git(["config", "user.email", "agent@local"], work)
        _run_git(["config", "user.name", "agent"], work)
        for path, content in files.items():
            if any(marker in Path(path).parts for marker in FORBIDDEN_MARKERS):
                raise WorkspaceError("PATH_DENIED", path)
            if path.startswith("/") or ".." in Path(path).parts:
                raise WorkspaceError("PATH_DENIED", path)
            target = work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        _run_git(["add", "-A"], work)
        # The baseline SHA must be content-deterministic: repeats start from a
        # clean copy and the same file set, so a time-stamped commit would give
        # a different baseSha per attempt (clean-base contract).
        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": "2026-01-01T00:00:00 +0000",
            "GIT_COMMITTER_DATE": "2026-01-01T00:00:00 +0000",
        }
        proc = subprocess.run(
            ["git", "commit", "-qm", "baseline"],
            cwd=work,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        if proc.returncode != 0:
            raise WorkspaceError("GIT_ERROR", (proc.stderr or proc.stdout).strip()[-500:])
        ws = cls(work)
        # In files mode `ref` denotes the source revision set and must match
        # event.release; the freshly created base SHA is unrelated to either.
        if ref and event.release and ref != event.release:
            raise WorkspaceError("SOURCE_REF_MISMATCH", f"{ref} != {event.release}")
        return ws

    @classmethod
    def _from_url(cls, url: str, ref: str | None, event: SdkEvent, work: Path) -> "Workspace":
        if work.exists():
            import shutil

            shutil.rmtree(work)
        proc = subprocess.run(
            ["git", "clone", "-q", url, str(work)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise WorkspaceError("SOURCE_ERROR", (proc.stderr or proc.stdout).strip()[-500:])
        if ref:
            _run_git(["checkout", "-q", ref], work)
        ws = cls(work)
        # In url mode the cloned SHA itself must match event.release: the check
        # runs before any model call (contract), regardless of the given ref.
        if event.release and ws.base_sha != event.release:
            raise WorkspaceError("SOURCE_REF_MISMATCH", f"{ws.base_sha} != {event.release}")
        return ws

    def read_file(self, path: str, from_line: int, to_line: int) -> list[str]:
        target = self.root / path
        if target.is_symlink():
            raise WorkspaceError("PATH_DENIED", path)
        resolved = target.resolve()
        if not str(resolved).startswith(str(self.root.resolve())):
            raise WorkspaceError("PATH_DENIED", path)
        if not resolved.is_file():
            raise WorkspaceError("PATH_DENIED", path)
        if Path(path).name.startswith(".env") or ".git" in Path(path).parts:
            raise WorkspaceError("PATH_DENIED", path)
        lines = resolved.read_text(encoding="utf-8").splitlines()
        return lines[from_line - 1 : to_line]

    def changed_files(self) -> dict[str, str]:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        changed: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            path = line[3:].strip()
            target = self.root / path
            if target.is_file():
                changed[path] = target.read_text(encoding="utf-8")
        return changed

    def changed_from_original(self) -> dict[str, str]:
        """Files differing from the original revision, including committed ones."""
        proc = subprocess.run(
            ["git", "diff", "--name-only", self.original_sha],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        paths = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        unstaged = self.changed_files()
        result: dict[str, str] = {}
        for path in paths + list(unstaged):
            if path in result:
                continue
            target = self.root / path
            if target.is_file():
                result[path] = target.read_text(encoding="utf-8")
        return result

    def diff_from_original(self) -> str:
        """Unified diff against the original revision, including committed work."""
        proc = subprocess.run(
            ["git", "diff", self.original_sha, "--"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.stdout

    def commit_candidate(self, message: str, paths: list[str]) -> str:
        """Commit candidate changes so later src/public restores keep the patch."""
        _run_git(["add", "--", *paths], self.root)
        staged = subprocess.run(
            ["git", "diff", "--cached", "--quiet"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        if staged.returncode == 0:
            return self.base_sha  # nothing staged; keep base
        _run_git(
            ["-c", "user.email=agent@local", "-c", "user.name=agent", "commit", "-qm", message],
            self.root,
        )
        return _run_git(["rev-parse", "HEAD"], self.root)

    def run_app_command(self, args: list[str], timeout_s: int = 300) -> tuple[int, str]:
        """Run an application command in the copy with a clean env and a hard timeout."""
        self.install_dependencies()
        try:
            proc = subprocess.run(
                args,
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env=_app_env(),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return (
                124,
                f"TIMEOUT after {timeout_s}s: {(exc.stdout or b'')[-1000:] if isinstance(exc.stdout, bytes) else (exc.stdout or '')}",
            )
        output = (proc.stdout + "\n" + proc.stderr)[-8000:]
        return proc.returncode, output
