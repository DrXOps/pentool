"""Pentool — professional web security testing toolkit with Textual TUI."""

import importlib.metadata
from pathlib import Path

# Armed before anything heavy: every later `startup:` mark is measured from here,
# so the numbers in the log add up to "time since the package began importing".
# See `pentool/_startup_clock.py` for why the clock lives in its own module.
from pentool._startup_clock import mark as _startup_mark

# Single source of truth: version lives ONLY in pyproject.toml.
# In an installed package (wheel) we read it from the dist-info metadata.
# In a source checkout (pyproject.toml exists next to the package dir)
# we fall back to reading it from there so development versions are always
# current without manual stamping.
_PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
__version__: str = "0.0.0"  # type-safe init
try:
    __version__ = importlib.metadata.version("pentool")
except importlib.metadata.PackageNotFoundError:
    try:
        import tomllib

        with open(_PYPROJECT, "rb") as _f:
            __version__ = tomllib.load(_f)["project"]["version"]
    except Exception:
        import logging

        logging.getLogger("pentool").warning(
            "failed to read version from pyproject.toml, falling back to 0.0.0",
            exc_info=True,
        )
        __version__ = "0.0.0"  # last resort

__author__ = "pentool"

# First mark that costs nothing: the version read above is the last import-free
# step, and everything after this line (PRO bootstrap, `main`, the app module)
# is what the launch spends its seconds on.
_startup_mark("version read")


def _bootstrap_pro() -> None:
    """Add pentool/__path__ entries for dev (pro/ submodule) or installed (~/.pentool/pro/) PRO package.

    Skips installed PRO if version-mismatched with FREE (ABI mismatch can segfault).
    Adds PRO root to sys.path for codeenigma_runtime Cython extensions.
    """
    import sys
    from pathlib import Path

    _pkg_dir = Path(__file__).resolve().parent  # .../pentool/pentool/
    _repo_root = _pkg_dir.parent  # .../pentool/

    _installed_pro_pkg = Path.home() / ".pentool" / "pro" / "pentool"
    candidates: list[Path] = [
        _repo_root / "pro" / "pentool",  # dev submodule
        _installed_pro_pkg,  # installed PRO package
    ]

    import pentool as _self

    for _pro_pkg in candidates:
        if not _pro_pkg.exists():
            continue

        if _pro_pkg == _installed_pro_pkg:
            try:
                from pentool.core.license import is_pro_package_compatible

                _compatible, _warning = is_pro_package_compatible()
            except Exception:
                import logging

                logging.getLogger("pentool").debug(
                    "PRO compatibility check in bootstrap failed, assuming compatible",
                    exc_info=True,
                )
                _compatible, _warning = True, ""  # never block startup
            if not _compatible:
                print(f"[pentool] {_warning}", file=sys.stderr)
                continue
            if _warning:
                # Soft mismatch (e.g. free_version in meta is "0.0.0" from a
                # previous broken install or version skew) — warn but load PRO
                # anyway. The PRO package is pure Python, no ABI crash risk.
                print(f"[pentool] {_warning}", file=sys.stderr)

        # 1. Extend top-level pentool.__path__ so that sub-packages
        #    resolved via pkgutil.extend_path below will find pro/pentool/XXX.
        if str(_pro_pkg) not in _self.__path__:
            _self.__path__.append(str(_pro_pkg))

        # 2. If pentool.api is already imported, extend its __path__ too.
        #    `pentool/api/__init__.py` does call pkgutil.extend_path, but it may
        #    have been imported before this code ran (nothing guarantees the
        #    order for a package imported by a test harness), so the extension is
        #    made explicitly for the PRO overlay (`scanner_api.py` lives only in
        #    pro/, there is nothing to forward to from the public package).
        if "pentool.api" in sys.modules:
            _api = sys.modules["pentool.api"]
            _extra = str(_pro_pkg / "api")
            if _extra not in _api.__path__:
                _api.__path__.append(_extra)

        # 3. Extend pentool.tui.widgets.__path__ so ScannerDataTable in
        #    pro/pentool/tui/widgets/ becomes importable.
        #    We import it here if not already loaded (bootstrap runs before
        #    any screen is instantiated, so it's normally not loaded yet).
        try:
            import pentool.tui.widgets as _tw_mod

            _extra = str(_pro_pkg / "tui" / "widgets")
            if _extra not in _tw_mod.__path__:
                _tw_mod.__path__.append(_extra)
        except ImportError:
            pass

        # 4. Make codeenigma_runtime/ (sibling of pentool/, one level up from
        #    _pro_pkg) importable — see docstring above.
        _pro_root = _pro_pkg.parent
        if str(_pro_root) not in sys.path:
            sys.path.append(str(_pro_root))


_bootstrap_pro()
_startup_mark("pro bootstrap done")
