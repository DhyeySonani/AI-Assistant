import os
import sys
import shutil
import tempfile
from pathlib import Path
from typing import Optional


ASSISTANT_TEMP_ROOT = Path(__file__).resolve().parent.parent.parent / ".assistant_temp"


def cleanup_assistant_temp_files() -> None:
    """Permanently delete temporary transfer directories inside the assistant folder and legacy stage dirs."""
    targets = [ASSISTANT_TEMP_ROOT]
    try:
        import psutil
        for part in psutil.disk_partitions(all=False):
            if part.mountpoint:
                targets.append(Path(part.mountpoint) / ".assistant_transfer_stage")
    except Exception:
        pass
    for d in targets:
        try:
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass


def _dir_is_writable(target_dir: Path) -> bool:
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        probe = target_dir / f".write_probe_{os.getpid()}"
        with open(probe, "wb") as f:
            f.write(b"1")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def get_max_disk_allocation_root(min_required_bytes: int = 0) -> Path:
    """
    Return the temporary staging directory inside the Assistant folder when its drive can
    hold min_required_bytes (preferring largest free drive when fallback is needed).
    """
    try:
        asst_free = shutil.disk_usage(ASSISTANT_TEMP_ROOT.parent).free
    except Exception:
        asst_free = 0

    needed = max(0, int(min_required_bytes or 0))
    if asst_free >= needed and (asst_free >= 512 * 1024 * 1024 or needed > 0):
        if _dir_is_writable(ASSISTANT_TEMP_ROOT):
            return ASSISTANT_TEMP_ROOT

    candidates: list[tuple[int, Path]] = []
    seen_roots: set[str] = set()

    try:
        import psutil
        for part in psutil.disk_partitions(all=False):
            opts = (part.opts or "").lower()
            fstype = (part.fstype or "").lower()
            if "cdrom" in opts or "ro" in opts.split(",") or not part.mountpoint:
                continue
            if sys.platform == "win32" and not fstype:
                continue
            try:
                free_b = shutil.disk_usage(part.mountpoint).free
                root = Path(part.mountpoint)
                key = str(root).lower()
                if key not in seen_roots:
                    seen_roots.add(key)
                    candidates.append((int(free_b), root / ".assistant_transfer_stage"))
            except Exception:
                continue
    except Exception:
        pass

    candidates.append((int(asst_free), ASSISTANT_TEMP_ROOT))

    # Prefer largest free drive if Assistant's own folder drive is too small or unwriteable
    candidates.sort(key=lambda item: item[0], reverse=True)

    for free_b, candidate_dir in candidates:
        if needed > 0 and free_b < needed:
            continue
        if _dir_is_writable(candidate_dir):
            return candidate_dir

    for _, candidate_dir in candidates:
        if _dir_is_writable(candidate_dir):
            return candidate_dir

    ASSISTANT_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
    return ASSISTANT_TEMP_ROOT


def make_staging_dir(prefix: str = "stage_", required_bytes: int = 0) -> Path:
    """Create a unique staging directory on the drive with maximum free disk space."""
    base = get_max_disk_allocation_root(min_required_bytes=required_bytes)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))


def get_default_receive_directory(required_bytes: int = 0) -> Path:
    """Return Downloads if comfortable, otherwise a folder on the maximum-free-space drive."""
    downloads = Path.home() / "Downloads"
    reserve_margin = 512 * 1024 * 1024  # keep at least 512 MB buffer on OS drive
    try:
        downloads.mkdir(parents=True, exist_ok=True)
        dl_free = shutil.disk_usage(downloads).free
        needed = max(0, int(required_bytes or 0)) + reserve_margin
        if dl_free >= needed and _dir_is_writable(downloads):
            return downloads
    except Exception:
        pass

    max_root = get_max_disk_allocation_root(min_required_bytes=required_bytes)
    alt = max_root.parent / "Assistant_Received"
    if _dir_is_writable(alt):
        return alt
    downloads.mkdir(parents=True, exist_ok=True)
    return downloads


def preallocate_file_space(file_obj, expected_bytes: int) -> bool:
    """Reserve contiguous disk blocks upfront when incoming file size is known."""
    if not expected_bytes or expected_bytes <= 0:
        return False
    try:
        fd = file_obj.fileno()
        if sys.platform == "win32":
            import ctypes
            import msvcrt
            from ctypes import wintypes

            handle = msvcrt.get_osfhandle(fd)
            k32 = ctypes.windll.kernel32
            k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_int64, ctypes.POINTER(ctypes.c_int64), wintypes.DWORD]
            k32.SetFilePointerEx.restype = wintypes.BOOL
            k32.SetEndOfFile.argtypes = [wintypes.HANDLE]
            k32.SetEndOfFile.restype = wintypes.BOOL

            if k32.SetFilePointerEx(handle, int(expected_bytes), None, 0) and k32.SetEndOfFile(handle):
                k32.SetFilePointerEx(handle, 0, None, 0)
                return True
        elif hasattr(os, "posix_fallocate"):
            os.posix_fallocate(fd, 0, int(expected_bytes))
            return True
    except Exception:
        try:
            file_obj.seek(0)
        except Exception:
            pass
    return False


def move_or_copy_staged_items(temp_items: list, dest_dir: Path) -> list:
    """Move received items (or copy across drives) to destination directory without wasting disk space."""
    saved_paths: list[str] = []
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    for tf in temp_items:
        tp = Path(tf)
        if not tp.exists():
            continue
        target_file = dest / tp.name
        try:
            if not target_file.exists():
                shutil.move(str(tp), str(target_file))
            elif tp.is_dir():
                shutil.copytree(tp, target_file, dirs_exist_ok=True)
                shutil.rmtree(tp, ignore_errors=True)
            else:
                shutil.copy2(tp, target_file)
                tp.unlink(missing_ok=True)
            saved_paths.append(str(target_file))
        except Exception:
            try:
                if tp.is_dir():
                    shutil.copytree(tp, target_file, dirs_exist_ok=True)
                else:
                    shutil.copy2(tp, target_file)
                saved_paths.append(str(target_file))
            except Exception:
                pass
    return saved_paths


class BaseTransportAdapter:
    def can_handle(self, target_device: dict) -> bool:
        """Return True if this adapter can handle the target device."""
        raise NotImplementedError()

    def transfer_file(self, file_path: Path, target_device: dict, assistant, assistant_available: bool) -> bool:
        """Perform file transfer. Returns True on success, False otherwise."""
        raise NotImplementedError()
