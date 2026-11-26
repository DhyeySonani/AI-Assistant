"""
MTP Device Storage Browser & GUI.
Enables interactive visual browsing of Android / Portable device storage
(Internal Shared Storage, SD Card, subfolders) and viewing existing files.
"""

import sys
import os
import json
import time
import threading
import subprocess
from pathlib import Path
from typing import Optional, List, Dict, Any

import shutil

_MTP_LOCK = threading.Lock()
_MTP_PS_FLAGS = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if sys.platform == "win32" else 0
_MTP_STORAGES_CACHE = {}  # device_name -> (ts, list)
_MTP_DEVS_CACHE = {"ts": 0.0, "devs": []}

try:
    from PySide6.QtCore import Qt, QThread, Signal, Slot, QSize
    from PySide6.QtWidgets import (
        QDialog, QVBoxLayout, QHBoxLayout, QLabel, QComboBox,
        QPushButton, QTableWidget, QTableWidgetItem, QHeaderView,
        QLineEdit, QFrame, QMessageBox, QApplication, QSplitter,
        QTreeWidget, QTreeWidgetItem, QProgressBar, QInputDialog, QFileDialog
    )
    from PySide6.QtGui import QFont, QColor, QIcon, QPainter, QPixmap
    HAS_PYSIDE6 = True
except Exception:
    HAS_PYSIDE6 = False
    Qt = QSize = None  # type: ignore[assignment]
    QThread = QDialog = QVBoxLayout = QHBoxLayout = QLabel = QComboBox = object  # type: ignore[assignment,misc]
    QPushButton = QTableWidget = QTableWidgetItem = QHeaderView = object  # type: ignore[assignment,misc]
    QLineEdit = QFrame = QMessageBox = QApplication = QSplitter = object  # type: ignore[assignment,misc]
    QTreeWidget = QTreeWidgetItem = QProgressBar = QInputDialog = QFileDialog = object  # type: ignore[assignment,misc]
    QFont = QColor = QIcon = QPainter = QPixmap = object  # type: ignore[assignment,misc]
    def Signal(*_a, **_kw): return None  # type: ignore[misc]
    def Slot(*_a, **_kw): return lambda f: f  # type: ignore[misc]

SCRIPT_DIR = Path(__file__).resolve().parent
MTP_BROWSER_PS1 = SCRIPT_DIR / "mtp_browser.ps1"


class MTPBackend:
    """Cross-platform helper to query MTP / ADB / mounted USB storage across Windows, macOS, Linux, ChromeOS, and Android."""

    @staticmethod
    def _adb_bin() -> str:
        try:
            from device_manager.transports.usb_transport import UsbTransport
            return UsbTransport()._find_adb_path()
        except Exception:
            return "adb"

    @staticmethod
    def _find_nonwin_device_mount(device_name: str) -> Optional[Path]:
        try:
            from platform_utils import discover_usb_mounted_devices
            mounts = discover_usb_mounted_devices()
            dn = (device_name or "").lower().strip()
            for m in mounts:
                if dn and (dn in m["Name"].lower() or m["Name"].lower() in dn):
                    return Path(m["Path"])
            if len(mounts) == 1:
                return Path(mounts[0]["Path"])
        except Exception:
            pass
        return None

    @staticmethod
    def _find_adb_serial(device_name: str = "") -> Optional[str]:
        try:
            adb = MTPBackend._adb_bin()
            res = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True, timeout=2.0)
            lines = [l.strip() for l in res.stdout.splitlines()[1:] if l.strip()]
            first = None
            for line in lines:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "device":
                    serial = parts[0]
                    if first is None:
                        first = serial
                    if not device_name or device_name.lower() in line.lower():
                        return serial
            return first
        except Exception:
            return None

    @staticmethod
    def get_connected_devices() -> List[str]:
        """Returns list of friendly names of connected portable/MTP/ADB devices."""
        now = time.time()
        if now - _MTP_DEVS_CACHE["ts"] <= 4.0 and _MTP_DEVS_CACHE["devs"]:
            return list(_MTP_DEVS_CACHE["devs"])
        devs = []
        if sys.platform == "win32":
            try:
                cmd = "Get-PnpDevice -Class WPD | Where-Object {$_.Present -eq $true} | Select-Object -ExpandProperty FriendlyName"
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    creationflags=_MTP_PS_FLAGS
                )
                for line in res.stdout.splitlines():
                    name = line.strip()
                    if name and "MTP" not in name.upper() and name not in devs:
                        devs.append(name)
            except Exception:
                pass
            if not devs and MTP_BROWSER_PS1.exists():
                try:
                    storages = MTPBackend.get_storages()
                    if storages and isinstance(storages, list):
                        for s in storages:
                            dname = s.get("device_name") or s.get("device")
                            if dname and dname not in devs:
                                devs.append(dname)
                except Exception:
                    pass
        else:
            try:
                from platform_utils import discover_usb_mounted_devices
                for m in discover_usb_mounted_devices():
                    if m["Name"] not in devs:
                        devs.append(m["Name"])
            except Exception:
                pass
            try:
                import re as _re
                res = subprocess.run([MTPBackend._adb_bin(), "devices", "-l"], capture_output=True, text=True, timeout=2.0)
                for line in res.stdout.splitlines()[1:]:
                    parts = line.strip().split()
                    if len(parts) >= 2 and parts[1] == "device":
                        mm = _re.search(r"model:(\S+)", line)
                        nm = mm.group(1).replace("_", " ") if mm else parts[0]
                        if nm not in devs:
                            devs.append(nm)
            except Exception:
                pass
        _MTP_DEVS_CACHE["ts"] = now
        _MTP_DEVS_CACHE["devs"] = list(devs)
        return devs

    @staticmethod
    def _build_ps_cmd(action: str, device_name: str = "", storage_name: str = "", folder_path: str = "", **extra) -> list:
        """Build mtp_browser.ps1 command omitting empty strings so PowerShell -File never fails binding."""
        cmd = [
            "powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
            "-File", str(MTP_BROWSER_PS1),
            "-Action", action,
        ]
        for flag, val in (("-DeviceName", device_name), ("-StorageName", storage_name), ("-FolderPath", folder_path)):
            if val:
                cmd.extend([flag, str(val)])
        for key, val in extra.items():
            if isinstance(val, bool):
                if val:
                    cmd.append(f"-{key}")
            elif val:
                cmd.extend([f"-{key}", str(val)])
        return cmd

    @staticmethod
    def get_storages(device_name: str = "") -> List[Dict[str, Any]]:
        now = time.time()
        cached = _MTP_STORAGES_CACHE.get(device_name)
        if cached and (now - cached[0] <= 5.0):
            return list(cached[1])
        if sys.platform != "win32":
            storages: List[Dict[str, Any]] = []
            mount = MTPBackend._find_nonwin_device_mount(device_name)
            if mount and mount.exists():
                subs = [d for d in mount.iterdir() if d.is_dir()] if any(mount.iterdir()) else []
                if subs and any("storage" in s.name.lower() or "card" in s.name.lower() for s in subs):
                    for s in subs:
                        storages.append({"device_name": device_name or mount.name, "storage_name": s.name, "path": str(s)})
                else:
                    storages.append({"device_name": device_name or mount.name, "storage_name": mount.name, "path": str(mount)})
            elif MTPBackend._find_adb_serial(device_name):
                storages.append({"device_name": device_name or "Android USB (ADB)", "storage_name": "Internal Shared Storage", "path": "/sdcard"})
            _MTP_STORAGES_CACHE[device_name] = (now, list(storages))
            return storages
        if not MTP_BROWSER_PS1.exists():
            return []
        try:
            cmd = MTPBackend._build_ps_cmd("list_storages", device_name=device_name)
            with _MTP_LOCK:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                    creationflags=_MTP_PS_FLAGS
                )
            out = res.stdout.strip()
            if out.startswith("[") or out.startswith("{"):
                data = json.loads(out)
                if isinstance(data, dict):
                    if "error" in data:
                        return []
                    data = [data]
                _MTP_STORAGES_CACHE[device_name] = (time.time(), list(data))
                return data
        except Exception as e:
            print(f"[MTP Backend] Error listing storages: {e}")
        return []

    @staticmethod
    def list_folder(device_name: str, storage_name: str, folder_path: str = "", proc_holder: Optional[dict] = None) -> List[Dict[str, Any]]:
        if sys.platform != "win32":
            items: List[Dict[str, Any]] = []
            mount = MTPBackend._find_nonwin_device_mount(device_name)
            if mount and mount.exists():
                base = (mount / storage_name) if (storage_name and (mount / storage_name).is_dir()) else mount
                target = base / folder_path.strip("/\\") if folder_path else base
                try:
                    for entry in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
                        items.append({
                            "name": entry.name,
                            "is_folder": entry.is_dir(),
                            "size": entry.stat().st_size if entry.is_file() else 0,
                        })
                    return items
                except Exception:
                    return []
            serial = MTPBackend._find_adb_serial(device_name)
            if serial:
                remote = "/sdcard/" + folder_path.strip("/") if folder_path else "/sdcard"
                try:
                    res = subprocess.run([MTPBackend._adb_bin(), "-s", serial, "shell", "ls", "-la", remote], capture_output=True, text=True, timeout=6.0)
                    for line in res.stdout.splitlines()[1:]:
                        parts = line.split(maxsplit=7)
                        if len(parts) >= 8 and parts[7] not in (".", ".."):
                            items.append({"name": parts[7], "is_folder": line.startswith("d"), "size": int(parts[4]) if parts[4].isdigit() else 0})
                except Exception:
                    pass
            return items
        if not MTP_BROWSER_PS1.exists():
            return []
        try:
            cmd = MTPBackend._build_ps_cmd(
                "list_folder", device_name=device_name, storage_name=storage_name, folder_path=folder_path
            )
            with _MTP_LOCK:
                if proc_holder is not None:
                    proc = subprocess.Popen(
                        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                        creationflags=_MTP_PS_FLAGS
                    )
                    proc_holder["proc"] = proc
                    stdout, _ = proc.communicate(timeout=20)
                    out = (stdout or "").strip()
                else:
                    res = subprocess.run(
                        cmd, capture_output=True, text=True, timeout=20,
                        creationflags=_MTP_PS_FLAGS
                    )
                    out = res.stdout.strip()

            if out.startswith("["):
                return json.loads(out)
            elif out.startswith("{"):
                data = json.loads(out)
                if "error" in data:
                    return []
                return [data]
        except Exception as e:
            print(f"[MTP Backend] Error listing folder: {e}")
        return []

    @staticmethod
    def _run_ps_with_progress(cmd: list, timeout: float = 90.0, progress_cb=None) -> tuple:
        """Execute mtp_browser.ps1 serialized under _MTP_LOCK at below-normal CPU priority."""
        with _MTP_LOCK:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                creationflags=_MTP_PS_FLAGS
            )
        stdout_lines = []
        deadline = time.time() + timeout
        last_pct = -1
        while True:
            if time.time() > deadline:
                proc.kill()
                raise subprocess.TimeoutExpired(cmd, timeout)
            line = proc.stdout.readline() if proc.stdout else ""
            if not line:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            s = line.strip()
            if not s:
                continue
            stdout_lines.append(s)
            if s.startswith("PROGRESS:"):
                payload = s[len("PROGRESS:"):].strip()
                parts = payload.split("|", 1)
                try:
                    pct = int(parts[0].strip())
                except Exception:
                    pct = max(0, last_pct)
                msg = parts[1].strip() if len(parts) > 1 else "Processing..."
                last_pct = pct
                if progress_cb:
                    try:
                        progress_cb(pct, msg)
                    except Exception:
                        pass
        stderr_out = proc.stderr.read() if proc.stderr else ""
        rc = proc.wait(timeout=5)
        full_stdout = "\n".join(stdout_lines)
        ok = False
        for s in reversed(stdout_lines):
            if s.startswith("{"):
                try:
                    data = json.loads(s)
                    ok = (data.get("status") == "SUCCESS")
                except Exception:
                    ok = ("SUCCESS" in s)
                break
        else:
            ok = (rc == 0 and "SUCCESS" in full_stdout)
        return ok, (stderr_out.strip() or full_stdout.strip())

    @staticmethod
    def transfer_to_folder(device_name: str, storage_name: str, folder_path: str, file_path: Path, progress_cb=None) -> bool:
        if sys.platform != "win32":
            if not file_path.exists():
                return False
            mount = MTPBackend._find_nonwin_device_mount(device_name)
            if mount and mount.exists():
                base = (mount / storage_name) if (storage_name and (mount / storage_name).is_dir()) else mount
                dest_dir = base / folder_path.strip("/\\") if folder_path else base
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = dest_dir / file_path.name
                if file_path.is_dir():
                    shutil.copytree(file_path, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(file_path, dest)
                if progress_cb:
                    progress_cb(100, f"Copied {file_path.name}")
                return True
            serial = MTPBackend._find_adb_serial(device_name)
            if serial:
                remote = "/sdcard/" + folder_path.strip("/") if folder_path else "/sdcard/Download"
                res = subprocess.run([MTPBackend._adb_bin(), "-s", serial, "push", str(file_path), remote], capture_output=True, timeout=60)
                if res.returncode == 0 and progress_cb:
                    progress_cb(100, f"Pushed {file_path.name}")
                return res.returncode == 0
            return False
        if not MTP_BROWSER_PS1.exists() or not file_path.exists():
            return False
        try:
            if file_path.is_dir():
                try:
                    total_bytes = sum(f.stat().st_size for f in file_path.rglob('*') if f.is_file())
                    total_items = sum(1 for _ in file_path.rglob('*'))
                    calc_timeout = max(60, int(total_bytes / 1_000_000) + (total_items * 2) + 30)
                except Exception:
                    calc_timeout = 90
            else:
                try:
                    calc_timeout = max(35, int(file_path.stat().st_size / 2_000_000) + 25)
                except Exception:
                    calc_timeout = 35

            cmd = MTPBackend._build_ps_cmd(
                "transfer", device_name=device_name, storage_name=storage_name, folder_path=folder_path,
                SourceFilePath=str(file_path)
            )
            ok, _ = MTPBackend._run_ps_with_progress(cmd, timeout=calc_timeout, progress_cb=progress_cb)
            return ok
        except Exception as e:
            print(f"[MTP Backend] Error transferring file: {e}")
            return False

    @staticmethod
    def create_folder(device_name: str, storage_name: str, folder_path: str, new_folder_name: str) -> bool:
        if not MTP_BROWSER_PS1.exists() or not new_folder_name.strip():
            return False
        try:
            cmd = MTPBackend._build_ps_cmd(
                "new_folder", device_name=device_name, storage_name=storage_name, folder_path=folder_path,
                NewFolderName=new_folder_name.strip()
            )
            ok, _ = MTPBackend._run_ps_with_progress(cmd, timeout=25.0)
            return ok
        except Exception as e:
            print(f"[MTP Backend] Error creating folder: {e}")
            return False

    @staticmethod
    def delete_item(device_name: str, storage_name: str, folder_path: str, target_name: str) -> bool:
        if not MTP_BROWSER_PS1.exists() or not target_name:
            return False
        try:
            cmd = MTPBackend._build_ps_cmd(
                "delete_item", device_name=device_name, storage_name=storage_name, folder_path=folder_path,
                TargetName=target_name
            )
            ok, _ = MTPBackend._run_ps_with_progress(cmd, timeout=30.0)
            return ok
        except Exception as e:
            print(f"[MTP Backend] Error deleting item: {e}")
            return False

    @staticmethod
    def move_item(device_name: str, storage_name: str, folder_path: str, target_name: str, dest_storage_name: str, dest_folder_path: str, progress_cb=None) -> bool:
        if not MTP_BROWSER_PS1.exists() or not target_name:
            return False
        try:
            cmd = MTPBackend._build_ps_cmd(
                "move_item", device_name=device_name, storage_name=storage_name, folder_path=folder_path,
                TargetName=target_name, DestStorageName=dest_storage_name, DestFolderPath=dest_folder_path
            )
            ok, _ = MTPBackend._run_ps_with_progress(cmd, timeout=180.0, progress_cb=progress_cb)
            return ok
        except Exception as e:
            print(f"[MTP Backend] Error moving item: {e}")
            return False

    @staticmethod
    def pull_to_pc(device_name: str, storage_name: str, folder_path: str, target_name: str, local_dest_path: str, move_to_pc: bool = False, progress_cb=None) -> bool:
        if not MTP_BROWSER_PS1.exists() or not target_name or not local_dest_path:
            return False
        try:
            cmd = MTPBackend._build_ps_cmd(
                "pull_to_pc", device_name=device_name, storage_name=storage_name, folder_path=folder_path,
                TargetName=target_name, LocalDestPath=local_dest_path, MoveToPC=move_to_pc
            )
            ok, _ = MTPBackend._run_ps_with_progress(cmd, timeout=180.0, progress_cb=progress_cb)
            return ok
        except Exception as e:
            print(f"[MTP Backend] Error pulling item to PC: {e}")
            return False


_active_workers = set()


class FolderLoadWorker(QThread):
    """Asynchronous worker to load folder contents without blocking Qt main thread."""
    loaded = Signal(list)
    error = Signal(str)

    def __init__(self, device_name: str, storage_name: str, folder_path: str):
        super().__init__()
        self.setObjectName(f"FolderLoadWorker_{storage_name}")
        self.device_name = device_name
        self.storage_name = storage_name
        self.folder_path = folder_path
        self._proc_holder = {"proc": None}
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True
        proc = self._proc_holder.get("proc")
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass

    def run(self):
        try:
            items = MTPBackend.list_folder(self.device_name, self.storage_name, self.folder_path, proc_holder=self._proc_holder)
            if not self._is_cancelled:
                self.loaded.emit(items)
        except Exception as e:
            if not self._is_cancelled:
                self.error.emit(str(e))


class AllStorageScanWorker(QThread):
    """Background worker that scans root folders/files across ALL storages on a USB MTP device."""
    storage_scanned = Signal(str, list)
    all_done = Signal()

    def __init__(self, device_name: str, storages: list):
        super().__init__()
        self.device_name = device_name
        self.storages = list(storages or [])
        self._is_cancelled = False
        self._proc_holder = {"proc": None}

    def cancel(self):
        self._is_cancelled = True
        proc = self._proc_holder.get("proc")
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass

    def run(self):
        for s in self.storages:
            if self._is_cancelled:
                break
            sname = s.get("name", "")
            if not sname:
                continue
            try:
                items = MTPBackend.list_folder(self.device_name, sname, "", proc_holder=self._proc_holder)
                if not self._is_cancelled:
                    self.storage_scanned.emit(sname, items)
            except Exception:
                if not self._is_cancelled:
                    self.storage_scanned.emit(sname, [])
        if not self._is_cancelled:
            self.all_done.emit()


class TransferWorker(QThread):
    """Non-blocking background worker for USB MTP file/folder copy operations."""
    progress_updated = Signal(int, str)
    finished_transfer = Signal(bool)

    def __init__(self, device_name: str, storage_name: str, folder_path: str, file_path: Path):
        super().__init__()
        self.device_name = device_name
        self.storage_name = storage_name
        self.folder_path = folder_path
        self.file_path = file_path

    def run(self):
        ok = False
        try:
            ok = MTPBackend.transfer_to_folder(
                self.device_name,
                self.storage_name,
                self.folder_path,
                self.file_path,
                progress_cb=lambda pct, msg: self.progress_updated.emit(pct, msg)
            )
        except Exception:
            ok = False
        self.finished_transfer.emit(bool(ok))


class DeviceFileOpWorker(QThread):
    """Non-blocking background worker for MTP move-in-device and pull-to-PC operations."""
    progress_updated = Signal(int, str)
    finished_op = Signal(bool, str)

    def __init__(self, op_kind: str, device_name: str, storage_name: str, folder_path: str, target_name: str, **kwargs):
        super().__init__()
        self.op_kind = op_kind
        self.device_name = device_name
        self.storage_name = storage_name
        self.folder_path = folder_path
        self.target_name = target_name
        self.kwargs = kwargs

    def run(self):
        ok = False
        try:
            cb = lambda pct, msg: self.progress_updated.emit(pct, msg)
            if self.op_kind == "move_item":
                ok = MTPBackend.move_item(
                    self.device_name,
                    self.storage_name,
                    self.folder_path,
                    self.target_name,
                    self.kwargs.get("dest_storage_name", self.storage_name),
                    self.kwargs.get("dest_folder_path", ""),
                    progress_cb=cb
                )
            elif self.op_kind == "pull_to_pc":
                ok = MTPBackend.pull_to_pc(
                    self.device_name,
                    self.storage_name,
                    self.folder_path,
                    self.target_name,
                    self.kwargs.get("local_dest_path", ""),
                    move_to_pc=bool(self.kwargs.get("move_to_pc", False)),
                    progress_cb=cb
                )
        except Exception:
            ok = False
        self.finished_op.emit(bool(ok), self.target_name)


class MTPDestinationPickerDialog(QDialog):
    """Compact folder picker across storages on the connected MTP device for Move operations."""
    def __init__(self, device_name: str, storages: list, initial_storage: str, initial_cache: dict, parent=None):
        super().__init__(parent)
        self.device_name = device_name
        self.selected_storage = initial_storage
        self.selected_folder = ""
        self.setWindowTitle(f"Choose Destination Folder on {device_name}")
        self.resize(460, 400)
        self.setStyleSheet("""
            QDialog { background-color: #0f172a; color: #e2e8f0; }
            QLabel { color: #e2e8f0; font-size: 13px; }
            QTreeWidget { background-color: #1e293b; color: #f8fafc; border: 1px solid #334155; border-radius: 8px; }
            QPushButton { background-color: #334155; color: #f8fafc; border-radius: 6px; padding: 6px 14px; font-weight: 600; }
            QPushButton#OkBtn { background-color: #0284c7; color: #ffffff; }
        """)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<b>Select target storage or folder on device:</b>"))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Device Storages & Folders")
        for sname in storages:
            root = QTreeWidgetItem([f"💾 {sname}"])
            root.setData(0, Qt.UserRole, (sname, ""))
            for item in initial_cache.get(sname, []):
                if item.get("is_folder"):
                    ch = QTreeWidgetItem([f"📁 {item['name']}"])
                    ch.setData(0, Qt.UserRole, (sname, item["name"]))
                    ch.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                    root.addChild(ch)
            self.tree.addTopLevelItem(root)
            root.setExpanded(True)
        self.tree.itemExpanded.connect(self._on_expand)
        self.tree.itemClicked.connect(self._on_click)
        layout.addWidget(self.tree, stretch=1)

        self.sel_lbl = QLabel(f"Destination: {self.selected_storage} (Root)")
        self.sel_lbl.setStyleSheet("color: #38bdf8; font-size: 12px;")
        layout.addWidget(self.sel_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_b = QPushButton("Cancel")
        cancel_b.clicked.connect(self.reject)
        btns.addWidget(cancel_b)
        ok_b = QPushButton("Move Here")
        ok_b.setObjectName("OkBtn")
        ok_b.clicked.connect(self.accept)
        btns.addWidget(ok_b)
        layout.addLayout(btns)

    def _on_expand(self, item: QTreeWidgetItem):
        if item.childCount() > 0:
            return
        meta = item.data(0, Qt.UserRole)
        if not meta:
            return
        sname, fpath = meta
        if not fpath:
            return
        children = MTPBackend.list_folder(self.device_name, sname, fpath)
        for ch_meta in children:
            if ch_meta.get("is_folder"):
                sub_path = f"{fpath}\\{ch_meta['name']}"
                ch_item = QTreeWidgetItem([f"📁 {ch_meta['name']}"])
                ch_item.setData(0, Qt.UserRole, (sname, sub_path))
                ch_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                item.addChild(ch_item)

    def _on_click(self, item: QTreeWidgetItem):
        meta = item.data(0, Qt.UserRole)
        if meta:
            self.selected_storage, self.selected_folder = meta
            disp = f"{self.selected_storage} / {self.selected_folder.replace(chr(92), ' / ')}" if self.selected_folder else f"{self.selected_storage} (Root)"
            self.sel_lbl.setText(f"Destination: {disp}")


class MTPStorageBrowserDialog(QDialog):
    """
    Rich interactive GUI for USB MTP File Sharing.
    Allows user to:
    1. Scan and inspect all available device storages (Internal Storage, SD Card, etc.).
    2. Navigate through folders and subfolders across any storage.
    3. View existing files (names, sizes, types).
    4. Choose a destination folder and transfer files/folders cleanly.
    """
    file_transferred = Signal(str, str) # (filename, destination_path)

    def __init__(self, device_name: str = "Connected Device", file_to_send: Optional[Path] = None, on_done: Optional[object] = None, storages: Optional[list] = None, parent=None):
        super().__init__(parent)
        self.device_name = device_name
        self.file_to_send = file_to_send
        self.on_done = on_done
        self._initial_storages = storages
        self.current_storage = ""
        self.current_path = ""
        self.selected_subfolder = ""
        self.history = []
        self.current_items = []
        self.scanned_storage_cache = {}
        self.worker = None
        self.scan_worker = None
        self.transfer_worker = None

        self.setWindowTitle(f"USB File Sharing - {self.device_name}")
        self.setMinimumSize(860, 560)
        self.resize(940, 600)
        self.setWindowFlags(self.windowFlags() | Qt.Window | Qt.WindowStaysOnTopHint)
        self.setStyleSheet("""
            QDialog {
                background-color: #0f172a;
                color: #e2e8f0;
                font-family: 'Segoe UI', system-ui, sans-serif;
            }
            QLabel {
                color: #e2e8f0;
                font-size: 13px;
            }
            QComboBox {
                background-color: #1e293b;
                color: #f8fafc;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 6px 12px;
                font-size: 13px;
                font-weight: 600;
            }
            QComboBox::drop-down {
                border: none;
            }
            QLineEdit {
                background-color: #1e293b;
                color: #cbd5e1;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 6px 10px;
                font-size: 13px;
            }
            QPushButton {
                background-color: #334155;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 6px;
                padding: 6px 14px;
                font-size: 13px;
                font-weight: 500;
            }
            QPushButton:hover {
                background-color: #475569;
            }
            QPushButton#PrimaryBtn {
                background-color: #0284c7;
                border-color: #0369a1;
                color: #ffffff;
                font-weight: 600;
            }
            QPushButton#PrimaryBtn:hover {
                background-color: #0369a1;
            }
            QTreeWidget, QTableWidget {
                background-color: #1e293b;
                color: #f1f5f9;
                border: 1px solid #334155;
                border-radius: 8px;
                gridline-color: #334155;
                selection-background-color: #0369a1;
                selection-color: #ffffff;
                font-size: 13px;
            }
            QHeaderView::section {
                background-color: #0f172a;
                color: #94a3b8;
                font-weight: 600;
                font-size: 12px;
                border: none;
                border-bottom: 1px solid #334155;
                padding: 6px 8px;
            }
        """)

        self._build_ui()
        self._load_storages()

    def showEvent(self, event):
        super().showEvent(event)
        self.raise_()
        self.activateWindow()

    def _compute_send_size_str(self) -> str:
        if not self.file_to_send or not self.file_to_send.exists():
            return "0 B"
        try:
            if self.file_to_send.is_dir():
                total_bytes = sum(f.stat().st_size for f in self.file_to_send.rglob('*') if f.is_file())
            else:
                total_bytes = self.file_to_send.stat().st_size
        except Exception:
            total_bytes = 0
        if total_bytes >= 1024 * 1024:
            return f"{total_bytes / (1024 * 1024):.1f} MB"
        elif total_bytes >= 1024:
            return f"{total_bytes / 1024:.1f} KB"
        return f"{total_bytes} B"

    def _build_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(12)

        # Header Info Banner
        header_frame = QFrame()
        header_frame.setStyleSheet("background-color: #1e293b; border-radius: 8px; padding: 6px;")
        h_box = QHBoxLayout(header_frame)
        h_box.setContentsMargins(8, 4, 8, 4)

        dev_icon_label = QLabel("📱")
        dev_icon_label.setStyleSheet("font-size: 18px;")
        h_box.addWidget(dev_icon_label)

        dev_title = QLabel(f"<b>Connected Device:</b> {self.device_name} (USB MTP)")
        dev_title.setStyleSheet("font-size: 14px; color: #38bdf8;")
        h_box.addWidget(dev_title)

        h_box.addStretch()

        if self.file_to_send:
            size_str = self._compute_send_size_str()
            item_kind = "Folder" if self.file_to_send.is_dir() else "File"
            file_label = QLabel(f"📦 <b>{item_kind} to send:</b> {self.file_to_send.name} ({size_str})")
            file_label.setStyleSheet("color: #4ade80; font-size: 13px;")
            h_box.addWidget(file_label)

        main_layout.addWidget(header_frame)

        # Storage Selector & Navigation Toolbar
        nav_layout = QHBoxLayout()
        nav_layout.setSpacing(8)

        nav_layout.addWidget(QLabel("<b>Storage:</b>"))
        self.storage_combo = QComboBox()
        self.storage_combo.currentIndexChanged.connect(self._on_storage_changed)
        nav_layout.addWidget(self.storage_combo)

        self.btn_back = QPushButton("◀ Back")
        self.btn_back.clicked.connect(self._on_back_clicked)
        nav_layout.addWidget(self.btn_back)

        self.btn_up = QPushButton("▲ Up")
        self.btn_up.clicked.connect(self._on_up_clicked)
        nav_layout.addWidget(self.btn_up)

        self.btn_open = QPushButton("📂 Open")
        self.btn_open.clicked.connect(self._on_open_clicked)
        nav_layout.addWidget(self.btn_open)

        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText("Current folder...")
        nav_layout.addWidget(self.path_edit, stretch=1)

        self.btn_refresh = QPushButton("🔄 Rescan")
        self.btn_refresh.clicked.connect(self._refresh_current_folder)
        nav_layout.addWidget(self.btn_refresh)

        main_layout.addLayout(nav_layout)

        # Device & PC File Management Bar
        ops_layout = QHBoxLayout()
        ops_layout.setSpacing(6)

        self.btn_new_folder = QPushButton("📁+ New Folder")
        self.btn_new_folder.clicked.connect(self._on_new_folder_clicked)
        ops_layout.addWidget(self.btn_new_folder)

        self.btn_delete_item = QPushButton("🗑 Delete")
        self.btn_delete_item.clicked.connect(self._on_delete_clicked)
        ops_layout.addWidget(self.btn_delete_item)

        self.btn_move_in_device = QPushButton("⇄ Move in Device")
        self.btn_move_in_device.clicked.connect(self._on_move_in_device_clicked)
        ops_layout.addWidget(self.btn_move_in_device)

        ops_layout.addStretch()

        self.btn_copy_to_pc = QPushButton("⬇ Copy to Assistant PC")
        self.btn_copy_to_pc.clicked.connect(lambda: self._on_pull_to_pc_clicked(move=False))
        ops_layout.addWidget(self.btn_copy_to_pc)

        self.btn_move_to_pc = QPushButton("✂ Move to Assistant PC")
        self.btn_move_to_pc.clicked.connect(lambda: self._on_pull_to_pc_clicked(move=True))
        ops_layout.addWidget(self.btn_move_to_pc)

        main_layout.addLayout(ops_layout)

        # Split View: Left = All Scanned Storages Tree | Right = Folder/File Contents
        splitter = QSplitter(Qt.Horizontal)

        self.storage_tree = QTreeWidget()
        self.storage_tree.setHeaderLabel("Scanned Device Storages")
        self.storage_tree.setMinimumWidth(240)
        self.storage_tree.setMaximumWidth(360)
        self.storage_tree.itemClicked.connect(self._on_tree_item_clicked)
        splitter.addWidget(self.storage_tree)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Type", "Size"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.table.setShowGrid(False)
        splitter.addWidget(self.table)
        splitter.setSizes([260, 620])

        main_layout.addWidget(splitter, stretch=1)

        # Selected Destination Preview Bar & Progress Bar
        self.dest_banner = QLabel("🎯 <b>Destination Folder:</b> Select a storage and folder to save into")
        self.dest_banner.setStyleSheet("background-color: #1e293b; border: 1px solid #334155; border-radius: 6px; padding: 6px 10px; color: #38bdf8; font-size: 12px;")
        main_layout.addWidget(self.dest_banner)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                background-color: #1e293b;
                border: 1px solid #334155;
                border-radius: 6px;
                height: 18px;
                text-align: center;
                color: #ffffff;
                font-weight: 700;
            }
            QProgressBar::chunk {
                background-color: #0284c7;
                border-radius: 5px;
            }
        """)
        main_layout.addWidget(self.progress_bar)

        # Status & Action Footer
        footer_layout = QHBoxLayout()
        self.status_label = QLabel("Scanning all storages on device...")
        self.status_label.setStyleSheet("color: #94a3b8; font-size: 12px;")
        footer_layout.addWidget(self.status_label, stretch=1)

        self.btn_cancel = QPushButton("Close")
        self.btn_cancel.clicked.connect(self.reject)
        footer_layout.addWidget(self.btn_cancel)

        if self.file_to_send:
            self.btn_send = QPushButton(f"🚀 Send {self.file_to_send.name} Here")
            self.btn_send.setObjectName("PrimaryBtn")
            self.btn_send.clicked.connect(self._on_send_clicked)
            footer_layout.addWidget(self.btn_send)
        else:
            self.btn_send = QPushButton("Select Folder")
            self.btn_send.setObjectName("PrimaryBtn")
            self.btn_send.clicked.connect(self.accept)
            footer_layout.addWidget(self.btn_send)

        main_layout.addLayout(footer_layout)

    def _effective_destination_folder(self) -> str:
        if self.selected_subfolder:
            return f"{self.current_path}\\{self.selected_subfolder}" if self.current_path else self.selected_subfolder
        return self.current_path

    def _update_destination_banner(self):
        dest_folder = self._effective_destination_folder()
        storage_display = self.current_storage or "Device Storage"
        if dest_folder:
            full_disp = f"{storage_display} / {dest_folder.replace(chr(92), ' / ')}"
        else:
            full_disp = f"{storage_display} (Root)"
        self.dest_banner.setText(f"🎯 <b>Selected Destination:</b> {full_disp}")
        if self.file_to_send:
            short_dest = dest_folder.split("\\")[-1] if dest_folder else storage_display
            self.btn_send.setText(f"🚀 Send {self.file_to_send.name} to '{short_dest}'")

    def _load_storages(self):
        storages = self._initial_storages if self._initial_storages is not None else MTPBackend.get_storages(self.device_name)
        self.storage_combo.blockSignals(True)
        self.storage_combo.clear()
        self.storage_tree.clear()
        self.scanned_storage_cache.clear()

        if not storages:
            self.storage_combo.blockSignals(False)
            self.status_label.setText("No accessible storage found (phone locked or in charging mode).")
            return

        for s in storages:
            name = s.get("name", "Internal Storage")
            is_sd = s.get("is_sd", False)
            label = f"💾 SD Card ({name})" if is_sd else f"📱 Internal Shared Storage ({name})"
            self.storage_combo.addItem(label, name)

            tree_root = QTreeWidgetItem([f"{label} — scanning..."])
            tree_root.setData(0, Qt.UserRole, {"storage": name, "folder": "", "is_storage": True})
            self.storage_tree.addTopLevelItem(tree_root)
            tree_root.setExpanded(True)

        self.storage_combo.blockSignals(False)

        # Scan ALL detected storages in the background and display their folders in the tree
        self.scan_worker = AllStorageScanWorker(self.device_name, storages)
        _active_workers.add(self.scan_worker)
        self.scan_worker.finished.connect(lambda w=self.scan_worker: _active_workers.discard(w))
        self.scan_worker.storage_scanned.connect(self._on_storage_scanned)
        self.scan_worker.all_done.connect(self._on_all_storages_scanned)
        self.scan_worker.start()

        if self.storage_combo.count() > 0:
            self.current_storage = self.storage_combo.currentData()
            self.selected_subfolder = ""
            self._update_destination_banner()
            self.current_path = ""
            self.path_edit.setText(f"{self.current_storage} (Root)")
            self.status_label.setText(f"Scanning {self.current_storage} via USB MTP...")

    @Slot(str, list)
    def _on_storage_scanned(self, storage_name: str, items: list):
        self.scanned_storage_cache[storage_name] = items
        folders = [it for it in items if it.get("is_folder")]
        files_count = len(items) - len(folders)

        for idx in range(self.storage_tree.topLevelItemCount()):
            top = self.storage_tree.topLevelItem(idx)
            meta = top.data(0, Qt.UserRole) or {}
            if meta.get("storage") == storage_name:
                icon = "💾" if ("sd" in storage_name.lower() or "card" in storage_name.lower()) else "📱"
                top.setText(0, f"{icon} {storage_name} ({len(folders)} folders, {files_count} files)")
                top.takeChildren()
                for f in folders:
                    fname = f.get("name", "")
                    if not fname:
                        continue
                    child = QTreeWidgetItem([f"📁 {fname}"])
                    child.setData(0, Qt.UserRole, {"storage": storage_name, "folder": fname, "is_storage": False})
                    top.addChild(child)
                top.setExpanded(True)
                break

        if storage_name == self.current_storage and self.current_path == "":
            self._on_folder_loaded(items)

    @Slot()
    def _on_all_storages_scanned(self):
        total_storages = len(self.scanned_storage_cache)
        self.status_label.setText(f"Scanned {total_storages} storage volume(s). Select any destination folder to send.")

    def _on_tree_item_clicked(self, item: QTreeWidgetItem, col: int):
        meta = item.data(0, Qt.UserRole)
        if not meta:
            return
        target_storage = meta.get("storage", "")
        target_folder = meta.get("folder", "")
        if target_storage:
            idx = self.storage_combo.findData(target_storage)
            if idx >= 0 and idx != self.storage_combo.currentIndex():
                self.storage_combo.blockSignals(True)
                self.storage_combo.setCurrentIndex(idx)
                self.storage_combo.blockSignals(False)
            self.current_storage = target_storage
            self.history.clear()
            self.selected_subfolder = ""
            self._load_folder(target_folder)

    def _on_storage_changed(self, idx):
        if idx >= 0:
            chosen = self.storage_combo.currentData()
            self.current_storage = chosen
            self.selected_subfolder = ""
            self.history.clear()
            cached = self.scanned_storage_cache.get(chosen)
            if cached is not None:
                self.current_path = ""
                self.path_edit.setText(f"{self.current_storage} (Root)")
                self._on_folder_loaded(cached)
            else:
                self._load_folder("")

    def _cleanup_worker(self):
        for w in (self.worker, self.scan_worker):
            if w is not None and w.isRunning():
                if hasattr(w, "cancel"):
                    w.cancel()
                w.quit()
                w.wait(1500)
                if w.isRunning():
                    w.terminate()
                    w.wait(500)

    def _load_folder(self, folder_path: str):
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel()
            self.worker.quit()
            self.worker.wait(1200)

        self.current_path = folder_path
        self.selected_subfolder = ""
        if folder_path:
            self.path_edit.setText(f"{self.current_storage} / {folder_path.replace(chr(92), ' / ')}")
        else:
            self.path_edit.setText(f"{self.current_storage} (Root)")

        self._update_destination_banner()

        if folder_path == "" and self.current_storage in self.scanned_storage_cache:
            self._on_folder_loaded(self.scanned_storage_cache[self.current_storage])
            return

        self.status_label.setText(f"Loading {self.path_edit.text()}...")
        self.table.setRowCount(0)
        self.btn_refresh.setEnabled(False)

        new_worker = FolderLoadWorker(self.device_name, self.current_storage, folder_path)
        self.worker = new_worker
        _active_workers.add(new_worker)
        new_worker.finished.connect(lambda w=new_worker: _active_workers.discard(w))
        new_worker.loaded.connect(self._on_folder_loaded)
        new_worker.error.connect(self._on_folder_error)
        new_worker.start()

    def done(self, r):
        self._cleanup_worker()
        super().done(r)

    def closeEvent(self, event):
        self._cleanup_worker()
        super().closeEvent(event)

    @Slot(list)
    def _on_folder_loaded(self, items: list):
        self.btn_refresh.setEnabled(True)
        self.current_items = items
        self.table.setRowCount(0)

        folder_count = sum(1 for it in items if it.get("is_folder"))
        file_count = len(items) - folder_count
        self.status_label.setText(f"{folder_count} folders, {file_count} files in this directory.")

        for row, it in enumerate(items):
            self.table.insertRow(row)
            is_folder = it.get("is_folder", False)
            name = it.get("name", "")
            size_str = it.get("size_str", "")

            icon_str = "📁 " if is_folder else "📄 "
            name_item = QTableWidgetItem(f"{icon_str}{name}")
            name_item.setData(Qt.UserRole, it)

            type_item = QTableWidgetItem("Folder" if is_folder else "File")
            type_item.setForeground(QColor("#38bdf8" if is_folder else "#94a3b8"))

            size_item = QTableWidgetItem(size_str if not is_folder else "")
            size_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            size_item.setForeground(QColor("#a855f7" if not is_folder else "#64748b"))

            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, type_item)
            self.table.setItem(row, 2, size_item)

    @Slot(str)
    def _on_folder_error(self, err: str):
        self.btn_refresh.setEnabled(True)
        self.status_label.setText(f"Failed to load folder: {err}")

    def _on_cell_double_clicked(self, row, col):
        item = self.table.item(row, 0)
        if not item:
            return
        data = item.data(Qt.UserRole)
        if data and data.get("is_folder"):
            sub_name = data.get("name")
            self.history.append(self.current_path)
            new_path = f"{self.current_path}\\{sub_name}" if self.current_path else sub_name
            self._load_folder(new_path)

    def _on_open_clicked(self):
        row = self.table.currentRow()
        if row >= 0:
            self._on_cell_double_clicked(row, 0)

    def _on_table_selection_changed(self):
        row = self.table.currentRow()
        if row >= 0:
            item = self.table.item(row, 0)
            if item:
                data = item.data(Qt.UserRole)
                if data:
                    name = data.get("name", "")
                    if data.get("is_folder"):
                        self.selected_subfolder = name
                        self.status_label.setText(f"📁 Selected destination folder: {name} (Double-click or click 'Open' to enter)")
                    else:
                        self.selected_subfolder = ""
                        sz = data.get("size_str", "")
                        self.status_label.setText(f"📄 File: {name} ({sz})")
                    self._update_destination_banner()
                    return
        self.selected_subfolder = ""
        self._update_destination_banner()

    def _on_back_clicked(self):
        if self.history:
            prev = self.history.pop()
            self._load_folder(prev)

    def _on_up_clicked(self):
        if not self.current_path:
            return
        parts = self.current_path.split("\\")
        if len(parts) > 1:
            parent_path = "\\".join(parts[:-1])
        else:
            parent_path = ""
        self.history.append(self.current_path)
        self._load_folder(parent_path)

    def _refresh_current_folder(self):
        if self.current_path == "" and self.current_storage in self.scanned_storage_cache:
            del self.scanned_storage_cache[self.current_storage]
        self._load_folder(self.current_path)

    def _get_selected_row_item(self) -> Optional[dict]:
        row = self.table.currentRow()
        if row < 0:
            return None
        cell = self.table.item(row, 0)
        return cell.data(Qt.UserRole) if cell else None

    def _set_ops_enabled(self, enabled: bool):
        for btn_name in ("btn_new_folder", "btn_delete_item", "btn_move_in_device", "btn_copy_to_pc", "btn_move_to_pc", "btn_send", "btn_cancel"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.setEnabled(enabled)

    def _on_progress_update(self, pct: int, msg: str):
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(max(0, min(100, int(pct))))
        if msg:
            self.status_label.setText(msg)

    def _on_new_folder_clicked(self):
        if not self.current_storage:
            QMessageBox.warning(self, "No Storage", "Please select a storage volume first.")
            return
        name, ok = QInputDialog.getText(self, "Create Folder", "Enter new folder name:")
        if not ok or not name.strip():
            return
        self.status_label.setText(f"Creating folder '{name.strip()}'...")
        QApplication.processEvents()
        created = MTPBackend.create_folder(self.device_name, self.current_storage, self.current_path, name.strip())
        if created:
            self._refresh_current_folder()
            self.status_label.setText(f"Created folder '{name.strip()}'.")
        else:
            QMessageBox.critical(self, "Error", f"Could not create folder '{name.strip()}'.")

    def _on_delete_clicked(self):
        data = self._get_selected_row_item()
        if not data or not data.get("name"):
            QMessageBox.information(self, "No Selection", "Please select a file or folder in the list first.")
            return
        name = data["name"]
        kind = "folder" if data.get("is_folder") else "file"
        ans = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Delete {kind} '{name}' from {self.device_name}?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        if ans != QMessageBox.Yes:
            return
        self.status_label.setText(f"Deleting '{name}'...")
        QApplication.processEvents()
        ok = MTPBackend.delete_item(self.device_name, self.current_storage, self.current_path, name)
        if ok:
            self._refresh_current_folder()
            self.status_label.setText(f"Deleted '{name}'.")
        else:
            QMessageBox.critical(self, "Delete Failed", f"Could not delete '{name}' from device.")

    def _on_move_in_device_clicked(self):
        data = self._get_selected_row_item()
        if not data or not data.get("name"):
            QMessageBox.information(self, "No Selection", "Please select a file or folder to move.")
            return
        storages = [self.storage_combo.itemText(i) for i in range(self.storage_combo.count())]
        if not storages:
            storages = [self.current_storage] if self.current_storage else []
        picker = MTPDestinationPickerDialog(
            self.device_name, storages, self.current_storage, self.scanned_storage_cache, parent=self
        )
        if picker.exec() != QDialog.Accepted:
            return
        dest_storage = picker.selected_storage or self.current_storage
        dest_folder = picker.selected_folder or ""
        target_name = data["name"]
        if dest_storage == self.current_storage and dest_folder == self.current_path:
            QMessageBox.information(self, "Same Location", "Source and destination folders are the same.")
            return

        self._set_ops_enabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"Moving '{target_name}'...")

        self.op_worker = DeviceFileOpWorker(
            "move_item",
            self.device_name,
            self.current_storage,
            self.current_path,
            target_name,
            dest_storage_name=dest_storage,
            dest_folder_path=dest_folder
        )
        _active_workers.add(self.op_worker)
        self.op_worker.finished.connect(lambda w=self.op_worker: _active_workers.discard(w))
        self.op_worker.progress_updated.connect(self._on_progress_update)
        self.op_worker.finished_op.connect(lambda ok, n: self._on_device_op_finished("Move in Device", ok, n, dest_storage))
        self.op_worker.start()

    def _on_pull_to_pc_clicked(self, move: bool = False):
        data = self._get_selected_row_item()
        if not data or not data.get("name"):
            QMessageBox.information(self, "No Selection", "Please select a file or folder on the device first.")
            return
        action_word = "Move" if move else "Copy"
        local_dest = QFileDialog.getExistingDirectory(
            self,
            f"Select Destination Folder on Assistant PC ({action_word} '{data['name']}')",
            str(Path.home() / "Downloads")
        )
        if not local_dest:
            return

        target_name = data["name"]
        self._set_ops_enabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"{action_word}ing '{target_name}' to Assistant PC...")

        self.op_worker = DeviceFileOpWorker(
            "pull_to_pc",
            self.device_name,
            self.current_storage,
            self.current_path,
            target_name,
            local_dest_path=local_dest,
            move_to_pc=move
        )
        _active_workers.add(self.op_worker)
        self.op_worker.finished.connect(lambda w=self.op_worker: _active_workers.discard(w))
        self.op_worker.progress_updated.connect(self._on_progress_update)
        self.op_worker.finished_op.connect(lambda ok, n: self._on_device_op_finished(f"{action_word} to Assistant PC", ok, n, local_dest))
        self.op_worker.start()

    @Slot(bool, str)
    def _on_device_op_finished(self, op_label: str, success: bool, target_name: str, dest_desc: str):
        self._set_ops_enabled(True)
        self.progress_bar.setValue(100 if success else self.progress_bar.value())
        if success:
            self._refresh_current_folder()
            self.status_label.setText(f"{op_label} completed: {target_name}")
            QMessageBox.information(self, f"{op_label} Succeeded", f"'{target_name}' completed ->\n{dest_desc}")
        else:
            QMessageBox.critical(self, f"{op_label} Failed", f"Could not complete {op_label.lower()} for '{target_name}'.")

    def _on_send_clicked(self):
        if not self.file_to_send or not self.file_to_send.exists():
            QMessageBox.warning(self, "File Not Found", "Source item to send does not exist.")
            return

        target_folder_path = self._effective_destination_folder()
        dest_name = f"{self.current_storage} / {target_folder_path}" if target_folder_path else self.current_storage
        self.status_label.setText(f"Transferring {self.file_to_send.name} to {dest_name}...")
        self._set_ops_enabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)

        self.transfer_worker = TransferWorker(self.device_name, self.current_storage, target_folder_path, self.file_to_send)
        _active_workers.add(self.transfer_worker)
        self.transfer_worker.finished.connect(lambda w=self.transfer_worker: _active_workers.discard(w))
        self.transfer_worker.progress_updated.connect(self._on_progress_update)
        self.transfer_worker.finished_transfer.connect(lambda ok: self._on_transfer_finished(ok, dest_name, target_folder_path))
        self.transfer_worker.start()

    @Slot(bool)
    def _on_transfer_finished(self, success: bool, dest_name: str, target_folder_path: str):
        self._set_ops_enabled(True)
        if success:
            self.progress_bar.setValue(100)
            QMessageBox.information(
                self, "Transfer Succeeded",
                f"Successfully transferred '{self.file_to_send.name}' to:\n{dest_name}"
            )
            self.file_transferred.emit(self.file_to_send.name, dest_name)
            if hasattr(self, "on_done") and self.on_done:
                try:
                    self.on_done({
                        "success": True,
                        "transferred": True,
                        "storage": self.current_storage,
                        "folder": target_folder_path,
                        "filename": self.file_to_send.name
                    })
                except Exception:
                    pass
            if self.current_path == "" and self.current_storage in self.scanned_storage_cache:
                del self.scanned_storage_cache[self.current_storage]
            self.accept()
        else:
            QMessageBox.critical(
                self, "Transfer Failed",
                f"Could not transfer item to {dest_name}.\nPlease select a writable destination folder (e.g. Download or Documents) and ensure your phone is unlocked in File Transfer mode."
            )

    def reject(self):
        if hasattr(self, "on_done") and self.on_done:
            try:
                self.on_done({
                    "success": False,
                    "transferred": False,
                    "storage": self.current_storage,
                    "folder": self.current_path
                })
            except Exception:
                pass
        super().reject()


def open_mtp_browser_dialog(device_name: str = "Connected Device", file_to_send: Optional[Path] = None) -> Optional[str]:
    """Launch the MTP browser dialog directly from Qt application or create a temporary one."""
    app = QApplication.instance()
    owns_app = False
    if app is None:
        app = QApplication(sys.argv)
        owns_app = True

    dialog = MTPStorageBrowserDialog(device_name=device_name, file_to_send=file_to_send)
    res = dialog.exec()
    chosen_path = dialog.current_path if res == QDialog.Accepted else None

    return chosen_path
