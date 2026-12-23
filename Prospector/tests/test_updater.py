"""Pruebas unitarias para detección y aplicación segura de actualizaciones."""
from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path

from prospector.panel import updater


class _FakeResponse:
    def __init__(self, body: dict) -> None:
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


def _make_git_runner(responses: dict[tuple[str, ...], tuple[int, str, str]], calls=None):
    def runner(cmd: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        if calls is not None:
            calls.append((cmd, cwd, timeout))
        key = tuple(cmd)
        if key in responses:
            return responses[key]
        raise AssertionError(f"Comando inesperado: {cmd}")

    return runner


def _base_git_map(tmp_path: Path, overrides: dict | None = None) -> dict[tuple[str, ...], tuple[int, str, str]]:
    mapping: dict[tuple[str, ...], tuple[int, str, str]] = {
        ("git", "rev-parse", "--show-toplevel"): (0, str(tmp_path), ""),
        ("git", "rev-parse", "--short", "HEAD"): (0, "aaa1111", ""),
        ("git", "rev-parse", "--abbrev-ref", "HEAD"): (0, "master", ""),
        ("git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"): (0, "origin/master", ""),
        ("git", "fetch", "--quiet", "origin", "master"): (0, "", ""),
        ("git", "rev-list", "--count", "HEAD..origin/master"): (0, "0", ""),
        ("git", "rev-list", "--count", "origin/master..HEAD"): (0, "0", ""),
        ("git", "rev-parse", "--short", "origin/master"): (0, "aaa1111", ""),
        ("git", "status", "--porcelain", "--untracked-files=no"): (0, "", ""),
    }
    if overrides:
        mapping.update(overrides)
    return mapping


def test_check_updates_up_to_date(tmp_path):
    runner = _make_git_runner(_base_git_map(tmp_path))
    res = updater.check_updates(start_dir=tmp_path, runner=runner)
    assert res["ok"] is True
    assert res["mode"] == "git"
    assert res["local_sha"] == "aaa1111"
    assert res["remote_sha"] == "aaa1111"
    assert res["has_update"] is False
    assert res["can_update"] is False
    assert res["block_reason"] is None


def test_check_updates_with_commits_available(tmp_path):
    runner = _make_git_runner(
        _base_git_map(
            tmp_path,
            {
                ("git", "rev-list", "--count", "HEAD..origin/master"): (0, "2", ""),
                ("git", "rev-parse", "--short", "origin/master"): (0, "bbb2222", ""),
                ("git", "log", "--format=%h%x09%s", "-n", "5", "HEAD..origin/master"): (
                    0,
                    "bbb2222\tMejora cotizador\nccc3333\tCorrige proxy\n",
                    "",
                ),
            },
        )
    )
    res = updater.check_updates(start_dir=tmp_path, runner=runner)
    assert res["ok"] is True
    assert res["has_update"] is True
    assert res["can_update"] is True
    assert res["behind"] == 2
    assert res["block_reason"] is None
    assert res["commits"] == [
        {"sha": "bbb2222", "message": "Mejora cotizador"},
        {"sha": "ccc3333", "message": "Corrige proxy"},
    ]


def test_check_updates_blocks_when_dirty_or_ahead(tmp_path):
    dirty_runner = _make_git_runner(
        _base_git_map(
            tmp_path,
            {
                ("git", "rev-list", "--count", "HEAD..origin/master"): (0, "1", ""),
                ("git", "status", "--porcelain", "--untracked-files=no"): (0, " M prospector/panel/index.html\n", ""),
                ("git", "log", "--format=%h%x09%s", "-n", "5", "HEAD..origin/master"): (0, "bbb2222\tCambio\n", ""),
            },
        )
    )
    dirty_res = updater.check_updates(start_dir=tmp_path, runner=dirty_runner)
    assert dirty_res["has_update"] is True
    assert dirty_res["dirty"] is True
    assert dirty_res["can_update"] is False
    assert "cambios locales" in dirty_res["block_reason"].lower()

    ahead_runner = _make_git_runner(
        _base_git_map(
            tmp_path,
            {
                ("git", "rev-list", "--count", "HEAD..origin/master"): (0, "1", ""),
                ("git", "rev-list", "--count", "origin/master..HEAD"): (0, "1", ""),
                ("git", "log", "--format=%h%x09%s", "-n", "5", "HEAD..origin/master"): (0, "bbb2222\tCambio\n", ""),
            },
        )
    )
    ahead_res = updater.check_updates(start_dir=tmp_path, runner=ahead_runner)
    assert ahead_res["has_update"] is True
    assert ahead_res["ahead"] == 1
    assert ahead_res["can_update"] is False
    assert "commits locales" in ahead_res["block_reason"].lower()


def test_check_updates_offline_and_non_git_modes(tmp_path):
    offline_runner = _make_git_runner(
        _base_git_map(
            tmp_path,
            {
                ("git", "fetch", "--quiet", "origin", "master"): (1, "", "Could not resolve host"),
            },
        )
    )
    off_res = updater.check_updates(start_dir=tmp_path, runner=offline_runner)
    assert off_res["ok"] is False
    assert off_res["offline"] is True
    assert off_res["has_update"] is False

    no_git_runner = _make_git_runner({("git", "rev-parse", "--show-toplevel"): (128, "", "not a git repo")})
    gh_res = updater.check_updates(
        start_dir=tmp_path,
        runner=no_git_runner,
        opener=lambda req, timeout: _FakeResponse({"sha": "deadbeef1234", "commit": {"message": "Release\nDetalle"}}),
    )
    assert gh_res["ok"] is True
    assert gh_res["mode"] == "github_readonly"
    assert gh_res["remote_sha"] == "deadbee"
    assert gh_res["can_update"] is False
    assert gh_res["commits"] == [{"sha": "deadbee", "message": "Release"}]

    gh_off = updater.check_updates(
        start_dir=tmp_path,
        runner=no_git_runner,
        opener=lambda req, timeout: (_ for _ in ()).throw(urllib.error.URLError("offline")),
    )
    assert gh_off["ok"] is False
    assert gh_off["offline"] is True


def test_apply_update_guards_busy_dirty_and_pull_failure(tmp_path):
    st_busy, res_busy = updater.apply_update(start_dir=tmp_path, busy_check=lambda: True)
    assert st_busy == 409
    assert "búsqueda en curso" in res_busy["error"].lower()

    dirty_runner = _make_git_runner(
        _base_git_map(
            tmp_path,
            {("git", "status", "--porcelain", "--untracked-files=no"): (0, " M file.py\n", "")},
        )
    )
    st_dirty, res_dirty = updater.apply_update(start_dir=tmp_path, runner=dirty_runner)
    assert st_dirty == 409
    assert "cambios locales" in res_dirty["error"].lower()

    fail_pull_runner = _make_git_runner(
        {
            **_base_git_map(tmp_path),
            ("git", "rev-parse", "HEAD"): (0, "aaa1111000000", ""),
            ("git", "pull", "--ff-only", "origin", "master"): (1, "", "Not possible to fast-forward"),
        }
    )
    st_fail, res_fail = updater.apply_update(start_dir=tmp_path, runner=fail_pull_runner)
    assert st_fail == 409
    assert "fast-forward" in res_fail["error"].lower()


def test_apply_update_html_only_vs_python_and_requirements(tmp_path):
    calls_html: list[tuple] = []

    def html_runner(cmd: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        calls_html.append(tuple(cmd))
        if cmd == ["git", "rev-parse", "--show-toplevel"]:
            return 0, str(tmp_path), ""
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return 0, "master", ""
        if cmd == ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]:
            return 0, "origin/master", ""
        if cmd == ["git", "status", "--porcelain", "--untracked-files=no"]:
            return 0, "", ""
        if cmd == ["git", "rev-parse", "HEAD"]:
            pull_done = any(c[:2] == ("git", "pull") for c in calls_html)
            return 0, ("bbb2222000000" if pull_done else "aaa1111000000"), ""
        if cmd[:2] == ["git", "fetch"] or cmd[:2] == ["git", "pull"]:
            return 0, "", ""
        if cmd[:3] == ["git", "diff", "--name-only"]:
            return 0, "Prospector/prospector/panel/index.html\n", ""
        raise AssertionError(cmd)

    st_html, res_html = updater.apply_update(start_dir=tmp_path, runner=html_runner)
    assert st_html == 200
    assert res_html["ok"] is True
    assert res_html["updated"] is True
    assert res_html["before_sha"] == "aaa1111"
    assert res_html["after_sha"] == "bbb2222"
    assert res_html["needs_restart"] is False
    assert res_html["deps_installed"] is False

    req_file = tmp_path / "scripts" / "requirements.txt"
    req_file.parent.mkdir(parents=True)
    req_file.write_text("pytest\n", encoding="utf-8")

    calls_py: list[tuple] = []

    def py_runner(cmd: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        calls_py.append(tuple(cmd))
        if cmd == ["git", "rev-parse", "--show-toplevel"]:
            return 0, str(tmp_path), ""
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return 0, "master", ""
        if cmd == ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]:
            return 0, "origin/master", ""
        if cmd == ["git", "status", "--porcelain", "--untracked-files=no"]:
            return 0, "", ""
        if cmd == ["git", "rev-parse", "HEAD"]:
            pull_done = any(c[:2] == ("git", "pull") for c in calls_py)
            return 0, ("ccc3333000000" if pull_done else "aaa1111000000"), ""
        if cmd[:2] == ["git", "fetch"] or cmd[:2] == ["git", "pull"]:
            return 0, "", ""
        if cmd[:3] == ["git", "diff", "--name-only"]:
            return 0, "Prospector/prospector/panel/__init__.py\nProspector/scripts/requirements.txt\n", ""
        if len(cmd) >= 4 and cmd[1:4] == ["-m", "pip", "install"]:
            return 0, "", ""
        raise AssertionError(cmd)

    st_py, res_py = updater.apply_update(start_dir=tmp_path, runner=py_runner)
    assert st_py == 200
    assert res_py["updated"] is True
    assert res_py["needs_restart"] is True
    assert res_py["deps_installed"] is True
    assert any(len(c) >= 4 and c[1:4] == ("-m", "pip", "install") for c in calls_py)
