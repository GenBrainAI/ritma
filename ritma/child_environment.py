"""Credential-free environment and package-selected system tool paths.

No parent variables are read and no credentials are resolved. Provider/proxy
settings are deliberately absent pending a separately reviewed adapter/proxy.
This is not a jail: it cannot stop a child from reading files or Keychain. The
caller must create a fresh private home and enforce the approved OS boundary
before any harness code executes. Root/administrator compromise is out of scope.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat

from ritma.errors import ValidationError

# Package-owned, not a manifest or environment override. No install-tree bins.
TOOL_DIRS = ("/usr/bin", "/bin")


def _trusted_chain(path: Path) -> None:
    for item in (path, *path.parents):
        info = item.lstat()
        if info.st_uid != 0 or stat.S_ISLNK(info.st_mode) or info.st_mode & 0o022:
            raise ValueError("untrusted path")


def _tool_directories() -> tuple[Path, ...]:
    directories = []
    for value in TOOL_DIRS:
        path = Path(value)
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("invalid tool path")
        # /bin can be a root-owned alias on Linux/macOS. Verify the alias owner
        # and resolved chain; user-owned aliases cannot select a trusted target.
        if path.lstat().st_uid != 0:
            raise ValueError("untrusted alias")
        resolved = path.resolve(strict=True)
        _trusted_chain(resolved)
        if not resolved.is_dir():
            raise ValueError("not directory")
        if resolved not in directories:
            directories.append(resolved)
    if not directories:
        raise ValueError("no tools")
    return tuple(directories)


def child_environment(dsh_home: str | Path) -> tuple[dict[str, str], list[ValidationError]]:
    """Return only PATH/HOME/DSH_HOME/LANG, or refuse with no inherited fallback.

    Checks current ownership/mode, not freshness or protection from same-identity
    peers. The supervisor owns directory lifecycle and sandbox enforcement.
    """
    try:
        home = Path(dsh_home)
        if (not hasattr(os, "geteuid") or not home.is_absolute() or home.is_symlink()
                or any(c in str(home) for c in "\x00\r\n")):
            raise ValueError("invalid home")
        home = home.resolve(strict=True)
        info = home.stat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("nonprivate home")
    except (OSError, ValueError, RuntimeError, TypeError):
        return {}, [ValidationError("launcher.home", "fresh private launcher home required")]
    try:
        directories = _tool_directories()
    except (OSError, ValueError, RuntimeError):
        return {}, [ValidationError("launcher.tools", "vetted system tool directories required")]
    return {"PATH": os.pathsep.join(map(str, directories)), "HOME": str(home),
            "DSH_HOME": str(home), "LANG": "C.UTF-8"}, []


def vetted_executable(value: str | Path) -> tuple[Path | None, list[ValidationError]]:
    """Resolve an absolute executable under package-selected trusted tool dirs.

    This does not vet program behavior or libraries. It only prevents cwd/PATH
    substitution and ordinary-user modification of the selected executable path.
    """
    try:
        path = Path(value)
        if not path.is_absolute() or ".." in path.parts or path.parent not in map(Path, TOOL_DIRS):
            raise ValueError("unselected executable")
        directories = _tool_directories()
        if path.lstat().st_uid != 0:
            raise ValueError("untrusted executable alias")
        resolved = path.resolve(strict=True)
        if resolved.parent not in directories:
            raise ValueError("outside selected tools")
        _trusted_chain(resolved)
        info = resolved.stat()
        if (not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111
                or info.st_mode & (stat.S_ISUID | stat.S_ISGID)):
            raise ValueError("not an ordinary executable")
        return resolved, []
    except (OSError, ValueError, RuntimeError, TypeError):
        return None, [ValidationError("launcher.executable", "vetted absolute executable required")]
