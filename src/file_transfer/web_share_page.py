"""
Web Share Page for Wi-Fi Transfer across iOS, Android, Windows, Linux, macOS, and Chromebook.
Delegates storage & destination selection directly to each operating system's native file/folder wizards
(File System Access API showDirectoryPicker/showSaveFilePicker, Web Share API navigator.share,
OS native <input type="file"> / <input webkitdirectory> pickers, and browser download handlers).
"""

import os
import sys
import json
import urllib.parse
from pathlib import Path
from typing import List, Dict, Any, Optional


def get_available_storages() -> List[Dict[str, str]]:
    """Return available host storage locations exposed for explorer endpoints if queried."""
    storages = []
    home = Path.home()

    storages.append({
        "id": "downloads",
        "name": "📥 Downloads Folder",
        "path": str(home / "Downloads")
    })
    storages.append({
        "id": "documents",
        "name": "📄 Documents Folder",
        "path": str(home / "Documents")
    })
    storages.append({
        "id": "home",
        "name": "📱 User Home Directory",
        "path": str(home)
    })
    storages.append({
        "id": "desktop",
        "name": "🖥️ Desktop",
        "path": str(home / "Desktop")
    })

    workspace_dir = Path(__file__).resolve().parent.parent.parent
    if workspace_dir.exists():
        storages.append({
            "id": "workspace",
            "name": "💾 AI Assistant Workspace",
            "path": str(workspace_dir.resolve())
        })

    from platform_utils import get_os_profile
    prof = get_os_profile()
    if prof == "windows":
        for letter in ["D", "C", "E", "F"]:
            drive_root = Path(f"{letter}:/")
            if drive_root.exists():
                storages.append({
                    "id": f"drive_{letter.lower()}",
                    "name": f"💾 Drive ({letter}:)",
                    "path": f"{letter}:\\"
                })
    elif prof == "macos":
        vols = Path("/Volumes")
        if vols.exists():
            for v in sorted(vols.iterdir()):
                if v.is_dir() and v.name != "Macintosh HD":
                    storages.append({"id": f"vol_{v.name}", "name": f"💾 Volume ({v.name})", "path": str(v)})
    elif prof == "chromeos":
        for cid, cname, cp in [
            ("myfiles", "📁 ChromeOS MyFiles", Path("/mnt/chromeos/MyFiles")),
            ("gdrive", "☁️ Google Drive", Path("/mnt/chromeos/GoogleDrive")),
            ("removable", "🔌 ChromeOS USB/SD", Path("/mnt/chromeos/removable")),
        ]:
            if cp.exists():
                storages.append({"id": cid, "name": cname, "path": str(cp)})
    elif prof == "android":
        for aid, aname, ap in [
            ("sdcard", "📱 Android Internal Storage", Path("/sdcard")),
            ("termux_shared", "📱 Shared Storage", home / "storage" / "shared"),
        ]:
            if ap.exists():
                storages.append({"id": aid, "name": aname, "path": str(ap)})
    elif prof == "linux":
        for base in (Path(f"/media/{os.environ.get('USER', '')}"), Path("/media"), Path("/mnt")):
            if base.exists() and base.is_dir():
                for sub in sorted(base.iterdir()):
                    if sub.is_dir():
                        storages.append({"id": f"mnt_{sub.name}", "name": f"💾 {sub.name}", "path": str(sub)})

    return storages


def resolve_storage_path(storage_id: str, subpath: str = "") -> Optional[Path]:
    """Safely resolve requested storage ID and relative subfolder."""
    storages = {s["id"]: Path(s["path"]) for s in get_available_storages()}
    root = storages.get(storage_id)
    if not root or not root.exists():
        root = Path.home() / "Downloads"

    if not subpath:
        return root

    clean_parts = [p.strip() for p in subpath.replace("\\", "/").split("/") if p.strip() and p.strip() != ".."]
    target = root
    for part in clean_parts:
        target = target / part

    try:
        target = target.resolve()
        if target.exists():
            return target
    except Exception:
        pass
    return root


def list_directory_items(storage_id: str, subpath: str = "") -> List[Dict[str, Any]]:
    """List folders and files in the requested directory."""
    dir_path = resolve_storage_path(storage_id, subpath)
    if not dir_path or not dir_path.exists() or not dir_path.is_dir():
        return []

    items = []
    try:
        with os.scandir(dir_path) as entries:
            for entry in entries:
                try:
                    name = entry.name
                    if name.startswith(".") and name not in [".temp", ".download"]:
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                    size = 0
                    size_str = "Folder" if is_dir else "0 B"
                    if not is_dir:
                        try:
                            size = entry.stat().st_size
                            if size > 1048576:
                                size_str = f"{size / 1048576.0:.1f} MB"
                            elif size > 1024:
                                size_str = f"{size / 1024.0:.1f} KB"
                            else:
                                size_str = f"{size} B"
                        except Exception:
                            pass

                    items.append({
                        "name": name,
                        "is_folder": is_dir,
                        "size": size,
                        "size_str": size_str,
                        "subpath": f"{subpath}/{name}".strip("/") if subpath else name
                    })
                except Exception:
                    continue
    except Exception as e:
        print(f"[Web Share Explorer] Error listing {dir_path}: {e}")
        return []

    items.sort(key=lambda x: (not x["is_folder"], x["name"].lower()))
    return items


def render_web_share_html(
    file_path: Optional[Path] = None,
    host_ip: str = "127.0.0.1",
    port: int = 12345,
    is_directory: bool = False,
    request_device_name: str = "",
    source_name: str = ""
) -> str:
    """
    Generate the cross-OS Wi-Fi File Sharing Web App.
    Triggers the device OS native file/folder saving & selection wizards
    (iOS / Android / Windows / Linux / macOS / Chromebook).
    """
    if not request_device_name:
        import platform
        request_device_name = f"{platform.node()} ({platform.system()} PC)"

    has_file = file_path is not None and file_path.exists()
    download_filename = file_path.name if has_file else "file"
    if has_file and file_path.is_dir():
        is_directory = True
    display_name = (source_name or download_filename) if has_file else "None"

    fsize = 0
    if has_file:
        try:
            if is_directory or file_path.is_dir():
                fsize = sum(f.stat().st_size for f in file_path.rglob('*') if f.is_file())
            else:
                fsize = file_path.stat().st_size
        except Exception:
            fsize = 0

    if fsize > 1048576:
        size_str = f"{fsize / 1048576.0:.1f} MB"
    elif fsize > 1024:
        size_str = f"{fsize / 1024.0:.1f} KB"
    else:
        size_str = f"{fsize} B"

    item_type_label = "Folder" if is_directory else "File"
    item_icon = "📁" if is_directory else "📄"
    is_dir_js = "true" if is_directory else "false"
    primary_btn_label = "📁 Choose Destination Folder / Save Wizard" if is_directory else "💾 Save Using OS File Wizard"
    fallback_btn_text = "⬇️ Download Folder Archive (.zip)" if is_directory else "⬇️ Direct Browser Download"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>Wi-Fi File Sharing & Native Transfer Wizard</title>
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            background-color: #0b1120;
            color: #f8fafc;
            min-height: 100vh;
            padding: 16px;
            display: flex;
            flex-direction: column;
            align-items: center;
        }}
        .container {{
            width: 100%;
            max-width: 620px;
            display: flex;
            flex-direction: column;
            gap: 16px;
        }}
        header {{
            background: linear-gradient(135deg, #1e293b, #0f172a);
            border: 1px solid #334155;
            border-radius: 16px;
            padding: 16px 20px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.4);
        }}
        .brand {{
            display: flex;
            align-items: center;
            gap: 12px;
        }}
        .brand-icon {{
            font-size: 24px;
            background: rgba(6, 182, 212, 0.15);
            border: 1px solid rgba(6, 182, 212, 0.3);
            border-radius: 12px;
            width: 44px;
            height: 44px;
            display: flex;
            align-items: center;
            justify-content: center;
        }}
        .brand h1 {{
            font-size: 16px;
            font-weight: 700;
            color: #38bdf8;
        }}
        .brand p {{
            font-size: 12px;
            color: #94a3b8;
        }}
        .badge {{
            background: rgba(34, 197, 94, 0.15);
            border: 1px solid rgba(34, 197, 94, 0.35);
            color: #4ade80;
            padding: 5px 10px;
            border-radius: 9999px;
            font-size: 11px;
            font-weight: 600;
            display: flex;
            align-items: center;
            gap: 6px;
        }}
        .dot {{
            width: 8px;
            height: 8px;
            background: #22c55e;
            border-radius: 50%;
            box-shadow: 0 0 8px #22c55e;
        }}

        .transfer-card {{
            background: linear-gradient(135deg, rgba(2, 132, 199, 0.22), rgba(15, 23, 42, 0.98));
            border: 1.5px solid #0284c7;
            border-radius: 18px;
            padding: 22px;
            display: flex;
            flex-direction: column;
            gap: 16px;
            box-shadow: 0 15px 35px rgba(2, 132, 199, 0.25);
        }}
        .card-tag {{
            font-size: 11px;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: #38bdf8;
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 6px;
        }}
        .os-pill {{
            background: rgba(56, 189, 248, 0.15);
            border: 1px solid rgba(56, 189, 248, 0.3);
            color: #7dd3fc;
            border-radius: 999px;
            padding: 2px 8px;
            font-size: 10px;
        }}
        .file-info {{
            display: flex;
            align-items: center;
            gap: 16px;
        }}
        .file-icon {{
            font-size: 36px;
            background: rgba(15, 23, 42, 0.7);
            border: 1px solid #334155;
            border-radius: 12px;
            width: 58px;
            height: 58px;
            display: flex;
            align-items: center;
            justify-content: center;
        }}
        .file-name {{
            font-size: 17px;
            font-weight: 700;
            color: #ffffff;
            word-break: break-all;
        }}
        .file-details {{
            font-size: 13px;
            color: #94a3b8;
            margin-top: 3px;
        }}

        .btn-group {{
            display: flex;
            flex-direction: column;
            gap: 10px;
        }}
        .btn-save-native {{
            background: linear-gradient(135deg, #0284c7, #2563eb);
            color: #ffffff;
            border: none;
            padding: 15px 20px;
            border-radius: 14px;
            font-size: 15px;
            font-weight: 700;
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 10px;
            box-shadow: 0 6px 20px rgba(2, 132, 199, 0.4);
            cursor: pointer;
        }}
        .btn-save-native:hover, .btn-save-native:active {{
            background: linear-gradient(135deg, #0369a1, #1d4ed8);
        }}
        .btn-quick-download {{
            background: #1e293b;
            color: #cbd5e1;
            border: 1px solid #334155;
            text-decoration: none;
            padding: 12px 20px;
            border-radius: 12px;
            font-size: 13px;
            font-weight: 600;
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 8px;
            cursor: pointer;
            text-align: center;
        }}
        .btn-quick-download:hover {{
            background: #334155;
            color: #ffffff;
        }}
        .save-status-msg {{
            font-size: 12px;
            color: #38bdf8;
            text-align: center;
            display: none;
            padding: 6px;
            font-weight: 600;
        }}

        .manifest-card {{
            background: #111827;
            border: 1px solid #1f2937;
            border-radius: 16px;
            padding: 16px 18px;
            display: none;
            flex-direction: column;
            gap: 10px;
        }}
        .manifest-list {{
            max-height: 220px;
            overflow-y: auto;
            display: flex;
            flex-direction: column;
            gap: 6px;
        }}
        .manifest-row {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 10px;
            background: #0f172a;
            border: 1px solid #1e293b;
            border-radius: 8px;
            padding: 8px 10px;
            font-size: 12px;
        }}
        .manifest-row a {{
            color: #38bdf8;
            text-decoration: none;
            font-weight: 600;
            white-space: nowrap;
        }}

        .upload-card {{
            background: #111827;
            border: 1px solid #1f2937;
            border-radius: 18px;
            padding: 18px 20px;
            display: flex;
            flex-direction: column;
            gap: 14px;
        }}
        .section-title {{
            font-size: 14px;
            font-weight: 700;
            color: #f3f4f6;
            display: flex;
            align-items: center;
            gap: 8px;
        }}
        .upload-options {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
            gap: 8px;
        }}
        .upload-btn-label {{
            background: #1e293b;
            border: 1px solid #334155;
            border-radius: 10px;
            padding: 12px 10px;
            text-align: center;
            font-size: 12px;
            font-weight: 600;
            color: #cbd5e1;
            cursor: pointer;
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 6px;
        }}
        .upload-btn-label:hover {{
            background: #334155;
            border-color: #38bdf8;
        }}
        .upload-submit-btn {{
            background: #059669;
            color: #ffffff;
            border: none;
            border-radius: 10px;
            padding: 12px 18px;
            font-size: 13px;
            font-weight: 700;
            cursor: pointer;
            width: 100%;
        }}
        .upload-submit-btn:hover {{
            background: #047857;
        }}

        .done-card {{
            background: linear-gradient(135deg, rgba(16, 185, 129, 0.15), rgba(15, 23, 42, 0.95));
            border: 1px solid rgba(16, 185, 129, 0.35);
            border-radius: 18px;
            padding: 18px 20px;
            display: flex;
            flex-direction: column;
            gap: 10px;
            align-items: center;
            text-align: center;
        }}
        .btn-finish-transfer {{
            background: linear-gradient(135deg, #10b981, #059669);
            color: #ffffff;
            border: none;
            border-radius: 12px;
            padding: 14px 24px;
            font-size: 15px;
            font-weight: 700;
            cursor: pointer;
            width: 100%;
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 10px;
        }}
        .done-hint {{
            font-size: 11px;
            color: #94a3b8;
        }}
        .finished-overlay {{
            position: fixed;
            top: 0; left: 0; right: 0; bottom: 0;
            background: rgba(11, 17, 32, 0.95);
            display: flex;
            align-items: center;
            justify-content: center;
            z-index: 9999;
            padding: 20px;
        }}
        .finished-modal {{
            background: #0f172a;
            border: 1.5px solid #38bdf8;
            border-radius: 20px;
            padding: 30px;
            text-align: center;
            max-width: 420px;
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 14px;
        }}
    </style>
</head>
<body>
    <div class="container">
        <header>
            <div class="brand">
                <div class="brand-icon">⚡</div>
                <div>
                    <h1>Wi-Fi Native Transfer</h1>
                    <p>Connected to: <b style="color:#38bdf8;" id="requestDeviceName">{request_device_name}</b></p>
                </div>
            </div>
            <div class="badge" id="connStatusBadge">
                <div class="dot" id="connStatusDot"></div>
                <span id="connStatusText">Connected</span>
            </div>
        </header>

        <div class="transfer-card">
            <div class="card-tag">
                <span>⚡ INCOMING {item_type_label.upper()}</span>
                <span class="os-pill" id="detectedOsPill">OS Native Wizard</span>
            </div>
            <div class="file-info">
                <div class="file-icon">{item_icon}</div>
                <div>
                    <div class="file-name" id="incomingFileName">{display_name}</div>
                    <div class="file-details">{size_str} • High-Speed Local Wi-Fi</div>
                </div>
            </div>

            <div class="btn-group">
                <button type="button" class="btn-save-native" id="btnSaveNative">
                    <span>{primary_btn_label}</span>
                </button>
                <a href="/download" download="{download_filename}" class="btn-quick-download" id="btnQuickDownload">
                    <span>{fallback_btn_text}</span>
                </a>
            </div>
            <div class="save-status-msg" id="saveStatusMsg"></div>
        </div>

        <div class="manifest-card" id="manifestCard">
            <div class="section-title">
                <span>📂</span>
                <span>Files Inside Folder ({display_name})</span>
            </div>
            <div class="manifest-list" id="manifestList"></div>
        </div>

        <div class="upload-card">
            <div class="section-title">
                <span>📤</span>
                <span>Send Files or Folder to <span class="dest-device-name">{request_device_name}</span></span>
            </div>
            <form id="uploadForm" action="/api/upload" method="post" enctype="multipart/form-data">
                <div class="upload-options">
                    <label class="upload-btn-label">
                        <span style="font-size: 20px;">📄</span>
                        <span>Choose Files (OS Wizard)</span>
                        <input type="file" name="all_files" accept="*/*" multiple style="display:none;" class="file-input-trigger">
                    </label>
                    <label class="upload-btn-label">
                        <span style="font-size: 20px;">📁</span>
                        <span>Choose Folder (OS Wizard)</span>
                        <input type="file" name="folder" webkitdirectory directory multiple style="display:none;" class="file-input-trigger">
                    </label>
                    <label class="upload-btn-label">
                        <span style="font-size: 20px;">📷</span>
                        <span>Photos / Media</span>
                        <input type="file" name="photos" accept="image/*,video/*" multiple style="display:none;" class="file-input-trigger">
                    </label>
                </div>
                <div id="selectedFilesSummary" style="font-size: 12px; color: #94a3b8; margin: 10px 0; text-align: center;">No items selected yet</div>
                <div id="uploadProgressWrap" style="display:none; margin: 8px 0;">
                    <div style="background:#0f172a; border:1px solid #334155; border-radius:8px; height:14px; overflow:hidden;">
                        <div id="uploadProgressBar" style="width:0%; height:100%; background:linear-gradient(90deg, #06b6d4, #10b981); transition:width 0.15s;"></div>
                    </div>
                    <div id="uploadProgressPct" style="font-size:11px; color:#38bdf8; text-align:center; margin-top:4px;">0%</div>
                </div>
                <button type="submit" class="upload-submit-btn" id="btnSubmitUpload" style="display:none;">Send to <span class="dest-device-name">{request_device_name}</span></button>
            </form>
        </div>

        <div class="done-card">
            <button type="button" class="btn-finish-transfer" id="btnDone">
                <span>🏁 Done / Finish Transfer</span>
            </button>
            <p class="done-hint">Tap when finished to complete and close the transfer session.</p>
        </div>
    </div>

    <div id="finishedOverlay" class="finished-overlay" style="display:none;">
        <div class="finished-modal">
            <div style="font-size: 50px;">🏁</div>
            <h2 style="color:#38bdf8;">Transfer Complete</h2>
            <p style="color:#cbd5e1;">Session with <b id="finishedDeviceName" style="color:#38bdf8;">{request_device_name}</b> has completed.</p>
            <p style="font-size: 13px; color: #94a3b8;">You can safely close this browser tab.</p>
        </div>
    </div>

    <script>
        const incomingDownloadName = "{download_filename}";
        const incomingDisplayName = "{display_name}";
        const isDirectoryTransfer = {is_dir_js};

        function detectClientOS() {{
            const ua = navigator.userAgent || '';
            if (/iPad|iPhone|iPod/.test(ua)) return 'iOS Files Wizard';
            if (/Android/.test(ua)) return 'Android Files Wizard';
            if (/CrOS/.test(ua)) return 'Chromebook Files';
            if (/Windows/.test(ua)) return 'Windows Explorer';
            if (/Macintosh|Mac OS X/.test(ua)) return 'macOS Finder';
            if (/Linux/.test(ua)) return 'Linux Files Wizard';
            return 'OS Native Wizard';
        }}
        document.getElementById('detectedOsPill').textContent = detectClientOS();

        // Populate individual folder contents for preview/single-file download on any OS
        async function loadFolderManifest() {{
            if (!isDirectoryTransfer) return;
            try {{
                const resp = await fetch('/api/folder-manifest');
                if (!resp.ok) return;
                const data = await resp.json();
                if (data.files && data.files.length > 0) {{
                    const card = document.getElementById('manifestCard');
                    const list = document.getElementById('manifestList');
                    card.style.display = 'flex';
                    list.innerHTML = '';
                    data.files.forEach(item => {{
                        const row = document.createElement('div');
                        row.className = 'manifest-row';
                        const nameSpan = document.createElement('span');
                        nameSpan.textContent = item.rel_path;
                        nameSpan.style.wordBreak = 'break-all';
                        const link = document.createElement('a');
                        link.href = `/api/folder-file?path=${{encodeURIComponent(item.rel_path)}}`;
                        link.download = item.rel_path.split('/').pop();
                        link.textContent = 'Save';
                        row.appendChild(nameSpan);
                        row.appendChild(link);
                        list.appendChild(row);
                    }});
                }}
            }} catch (e) {{}}
        }}
        loadFolderManifest();

        const btnSaveNative = document.getElementById('btnSaveNative');
        const saveStatusMsg = document.getElementById('saveStatusMsg');

        btnSaveNative.addEventListener('click', async () => {{
            saveStatusMsg.style.display = 'block';
            saveStatusMsg.textContent = '⏳ Opening OS native saving wizard...';
            saveStatusMsg.style.color = '#38bdf8';

            try {{
                // 1. OS Native Folder Saving Wizard (Windows/macOS/Linux/Chromebook browsers in Secure Context)
                if (isDirectoryTransfer && 'showDirectoryPicker' in window) {{
                    const parentHandle = await window.showDirectoryPicker({{ mode: 'readwrite' }});
                    const manifestResp = await fetch('/api/folder-manifest');
                    if (!manifestResp.ok) throw new Error('Folder manifest unavailable');
                    const manifest = await manifestResp.json();
                    const rootFolderName = manifest.folder || incomingDisplayName || 'SharedFolder';
                    const targetRootHandle = await parentHandle.getDirectoryHandle(rootFolderName, {{ create: true }});

                    const files = manifest.files || [];
                    for (let idx = 0; idx < files.length; idx++) {{
                        const entry = files[idx];
                        saveStatusMsg.textContent = `📥 Saving ${{idx + 1}}/${{files.length}}: ${{entry.rel_path}}...`;
                        const parts = entry.rel_path.split('/');
                        let dirHandle = targetRootHandle;
                        for (let p = 0; p < parts.length - 1; p++) {{
                            dirHandle = await dirHandle.getDirectoryHandle(parts[p], {{ create: true }});
                        }}
                        const fileHandle = await dirHandle.getFileHandle(parts[parts.length - 1], {{ create: true }});
                        const fileResp = await fetch(`/api/folder-file?path=${{encodeURIComponent(entry.rel_path)}}`);
                        if (!fileResp.ok) throw new Error('File stream failed');
                        const writable = await fileHandle.createWritable();
                        await writable.write(await fileResp.blob());
                        await writable.close();
                    }}
                    saveStatusMsg.textContent = `✅ Saved folder '${{rootFolderName}}' (${{files.length}} files) into chosen folder!`;
                    saveStatusMsg.style.color = '#4ade80';
                    return;
                }}

                // 2. OS Native Save File Picker (Android Chrome 132+ / Windows / macOS / Linux / Chromebook)
                if ('showSaveFilePicker' in window) {{
                    const handle = await window.showSaveFilePicker({{ suggestedName: incomingDownloadName }});
                    saveStatusMsg.textContent = '📥 Saving to selected OS location...';
                    const resp = await fetch('/download');
                    if (!resp.ok) throw new Error('Download failed');
                    const writable = await handle.createWritable();
                    await writable.write(await resp.blob());
                    await writable.close();
                    saveStatusMsg.textContent = `✅ Saved ${{incomingDownloadName}} via OS file wizard!`;
                    saveStatusMsg.style.color = '#4ade80';
                    return;
                }}

                // 3. Mobile OS Native Share / Save to Files Sheet (iOS Safari / Android Chrome)
                if (navigator.share) {{
                    const resp = await fetch('/download');
                    if (!resp.ok) throw new Error('Download failed');
                    const blob = await resp.blob();
                    const file = new File([blob], incomingDownloadName, {{ type: blob.type || 'application/octet-stream' }});
                    if (navigator.canShare && navigator.canShare({{ files: [file] }})) {{
                        saveStatusMsg.textContent = '📱 Choose "Save to Files" or destination app in OS sheet...';
                        await navigator.share({{ files: [file], title: incomingDisplayName }});
                        saveStatusMsg.textContent = '✅ Handed over to OS Files wizard!';
                        saveStatusMsg.style.color = '#4ade80';
                        return;
                    }}
                }}

                // 4. Native Browser Download Trigger (universal fallback over LAN HTTP on all 6 OSes)
                saveStatusMsg.textContent = '📥 Triggering native OS download prompt...';
                const a = document.createElement('a');
                a.style.display = 'none';
                a.href = '/download';
                a.download = incomingDownloadName;
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                saveStatusMsg.textContent = `✅ Download started (${{incomingDownloadName}}).`;
                saveStatusMsg.style.color = '#4ade80';
            }} catch (err) {{
                if (err.name === 'AbortError') {{
                    saveStatusMsg.textContent = 'Save cancelled.';
                    saveStatusMsg.style.color = '#94a3b8';
                }} else {{
                    saveStatusMsg.textContent = '📥 Opening browser download...';
                    window.location.href = '/download';
                }}
            }}
        }});

        // Upload back using native OS pickers
        const fileTriggers = document.querySelectorAll('.file-input-trigger');
        const summary = document.getElementById('selectedFilesSummary');
        const submitBtn = document.getElementById('btnSubmitUpload');

        function getTargetDeviceName() {{
            const el = document.getElementById('requestDeviceName');
            return (el && el.textContent.trim()) ? el.textContent.trim() : '{request_device_name}';
        }}

        let chosenUploadFiles = [];

        fileTriggers.forEach(input => {{
            input.addEventListener('change', (e) => {{
                const files = e.target.files;
                if (files && files.length > 0) {{
                    chosenUploadFiles = Array.from(files);
                    let totalSize = 0;
                    for (let f of chosenUploadFiles) totalSize += f.size;
                    const sizeMB = (totalSize / (1024 * 1024)).toFixed(1);
                    const hasFolder = chosenUploadFiles.some(f => f.webkitRelativePath && f.webkitRelativePath.includes('/'));
                    const kindLabel = hasFolder ? 'folder items' : 'item(s)';
                    summary.textContent = `Selected: ${{chosenUploadFiles.length}} ${{kindLabel}} (${{sizeMB}} MB) ready to send to ${{getTargetDeviceName()}}.`;
                    summary.style.color = '#38bdf8';
                    submitBtn.style.display = 'block';
                }}
            }});
        }});

        // WebSocket keepalive & completion tracking
        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const wsUrl = `${{protocol}}//${{window.location.host}}/ws`;
        let ws = null;
        let isDone = false;

        function initWebSocket() {{
            try {{
                ws = new WebSocket(wsUrl);
                ws.onopen = () => {{
                    try {{
                        ws.send(JSON.stringify({{
                            type: 'client_info',
                            userAgent: navigator.userAgent || '',
                            platform: navigator.platform || '',
                            osLabel: detectClientOS()
                        }}));
                    }} catch (e) {{}}
                }};
                ws.onmessage = (event) => {{
                    try {{
                        const data = JSON.parse(event.data);
                        if (data.type === 'welcome' && data.deviceName) {{
                            document.querySelectorAll('.dest-device-name').forEach(el => el.textContent = data.deviceName);
                            const rdn = document.getElementById('requestDeviceName');
                            if (rdn) rdn.textContent = data.deviceName;
                            const fd = document.getElementById('finishedDeviceName');
                            if (fd) fd.textContent = data.deviceName;
                        }}
                    }} catch (e) {{}}
                }};
                ws.onclose = () => {{
                    const badge = document.getElementById('connStatusBadge');
                    const dot = document.getElementById('connStatusDot');
                    const text = document.getElementById('connStatusText');
                    if (badge && dot && text && !isDone) {{
                        badge.style.borderColor = 'rgba(239, 68, 68, 0.4)';
                        badge.style.color = '#f87171';
                        dot.style.background = '#ef4444';
                        text.textContent = 'Disconnected';
                    }}
                }};
                setInterval(() => {{
                    if (ws && ws.readyState === WebSocket.OPEN) {{
                        ws.send(JSON.stringify({{ type: 'ping' }}));
                    }}
                }}, 5000);
            }} catch (err) {{}}
        }}
        initWebSocket();

        document.getElementById('btnDone').addEventListener('click', () => {{
            isDone = true;
            if (ws && ws.readyState === WebSocket.OPEN) {{
                ws.send(JSON.stringify({{ type: 'done' }}));
                try {{ ws.close(); }} catch (e) {{}}
            }}
            document.getElementById('finishedOverlay').style.display = 'flex';
        }});

        window.addEventListener('beforeunload', () => {{
            if (ws && ws.readyState === WebSocket.OPEN) {{
                ws.send(JSON.stringify({{ type: 'close' }}));
                try {{ ws.close(); }} catch (e) {{}}
            }}
        }});

        const uploadForm = document.getElementById('uploadForm');
        const uploadProgressWrap = document.getElementById('uploadProgressWrap');
        const uploadProgressBar = document.getElementById('uploadProgressBar');
        const uploadProgressPct = document.getElementById('uploadProgressPct');

        uploadForm.addEventListener('submit', async (e) => {{
            e.preventDefault();
            if (!chosenUploadFiles || chosenUploadFiles.length === 0) {{
                summary.textContent = 'Please select files or a folder first.';
                return;
            }}
            const targetName = getTargetDeviceName();
            submitBtn.disabled = true;
            submitBtn.textContent = `⏳ Waiting for ${{targetName}} to Accept...`;
            summary.textContent = `Requesting approval on ${{targetName}}...`;
            summary.style.color = '#fbbf24';

            const relPaths = chosenUploadFiles.map(f => (f.webkitRelativePath || f.name || 'file'));
            const totalSize = chosenUploadFiles.reduce((acc, f) => acc + (f.size || 0), 0);
            const rootFolder = (relPaths[0] && relPaths[0].includes('/')) ? relPaths[0].split('/')[0] : '';
            const itemName = rootFolder || (chosenUploadFiles.length > 1 ? `${{chosenUploadFiles.length}} files` : chosenUploadFiles[0].name);

            let approvalToken = '';
            try {{
                const reqResp = await fetch('/api/upload-request', {{
                    method: 'POST',
                    headers: {{ 'Content-Type': 'application/json' }},
                    body: JSON.stringify({{
                        item_name: itemName,
                        is_folder: Boolean(rootFolder),
                        file_count: chosenUploadFiles.length,
                        total_size: totalSize,
                        sender_hint: detectClientOS()
                    }})
                }});
                const reqData = await reqResp.json();
                if (!reqResp.ok || !reqData.accepted) {{
                    summary.textContent = `❌ Transfer rejected by ${{targetName}}.`;
                    summary.style.color = '#f87171';
                    submitBtn.disabled = false;
                    submitBtn.textContent = `Retry Send to ${{targetName}}`;
                    return;
                }}
                approvalToken = reqData.token || '';
            }} catch (err) {{
                // Fallback directly to /api/upload if preflight is unavailable
            }}

            submitBtn.textContent = `⏳ Uploading to ${{targetName}}...`;
            summary.textContent = `Uploading to ${{targetName}}...`;
            summary.style.color = '#38bdf8';
            uploadProgressWrap.style.display = 'block';
            uploadProgressBar.style.width = '0%';
            uploadProgressPct.textContent = '0%';

            const formData = new FormData();
            formData.append('rel_paths', JSON.stringify(relPaths));
            chosenUploadFiles.forEach((file, idx) => {{
                formData.append('files', file, relPaths[idx]);
            }});

            try {{
                const resData = await new Promise((resolve, reject) => {{
                    const xhr = new XMLHttpRequest();
                    const uploadUrl = approvalToken ? `/api/upload?token=${{encodeURIComponent(approvalToken)}}` : '/api/upload';
                    xhr.open('POST', uploadUrl, true);
                    xhr.upload.onprogress = (ev) => {{
                        if (ev.lengthComputable && ev.total > 0) {{
                            const pct = Math.min(99, Math.round((ev.loaded / ev.total) * 100));
                            uploadProgressBar.style.width = pct + '%';
                            uploadProgressPct.textContent = pct + '%';
                        }}
                    }};
                    xhr.onload = () => {{
                        try {{
                            const parsed = JSON.parse(xhr.responseText || '{{}}');
                            if (xhr.status >= 200 && xhr.status < 300) resolve(parsed);
                            else reject(new Error(parsed.message || ('HTTP ' + xhr.status)));
                        }} catch (ex) {{
                            reject(new Error('Invalid server response'));
                        }}
                    }};
                    xhr.onerror = () => reject(new Error('Network error during upload'));
                    xhr.send(formData);
                }});

                if (resData && resData.status === 'SUCCESS') {{
                    uploadProgressBar.style.width = '100%';
                    uploadProgressPct.textContent = '100%';
                    summary.textContent = `✅ ${{resData.message || ('Items saved on ' + targetName + '!')}}`;
                    summary.style.color = '#4ade80';
                    submitBtn.textContent = '✅ Transfer Complete';
                    setTimeout(() => {{
                        isDone = true;
                        if (ws && ws.readyState === WebSocket.OPEN) {{
                            ws.send(JSON.stringify({{ type: 'done' }}));
                        }}
                        document.getElementById('finishedOverlay').style.display = 'flex';
                    }}, 1200);
                }} else {{
                    summary.textContent = '⚠️ Upload failed: ' + ((resData && resData.message) || 'Error');
                    summary.style.color = '#f87171';
                    submitBtn.disabled = false;
                    submitBtn.textContent = `Retry Send to ${{targetName}}`;
                }}
            }} catch (err) {{
                summary.textContent = '⚠️ Upload error: ' + err.message;
                summary.style.color = '#f87171';
                submitBtn.disabled = false;
                submitBtn.textContent = `Retry Send to ${{targetName}}`;
            }}
        }});
    </script>
</body>
</html>"""
    return html
