"""Audit A4: tests run under an isolated HOME and never touch the live profile."""

from __future__ import annotations

from pathlib import Path

from pentool.core import config as config_module


def test_default_config_dir_lives_under_the_test_home(live_profile_snapshot) -> None:
    cfg_dir = Path(config_module.DEFAULT_CONFIG_DIR)
    assert cfg_dir.is_absolute()
    assert str(cfg_dir).startswith(str(live_profile_snapshot["test_home"])), (
        f"DEFAULT_CONFIG_DIR {cfg_dir} is not isolated from the live profile"
    )


def test_home_is_redirected_for_the_whole_session(live_profile_snapshot) -> None:
    assert Path.home().resolve() == live_profile_snapshot["test_home"].resolve(), (
        f"Path.home()={Path.home()} must be the temp test home, not the live home"
    )


def test_live_config_dir_was_untouched(live_profile_snapshot) -> None:
    """Session-teardown guard `_live_profile_unchanged` re-checks this at exit."""
    live_dir: Path = live_profile_snapshot["dir"]
    state = (live_dir.exists(), live_dir.stat().st_mtime if live_dir.exists() else None)
    assert state == live_profile_snapshot["state"], f"live config dir {live_dir} changed during the session"
