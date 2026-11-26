import socket
import json
import re
import os
import sys
import time
import subprocess
import threading
import hashlib
import base64
import struct
import platform
import shutil
import tempfile
from pathlib import Path
from typing import Optional
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from file_transfer.base import BaseTransportAdapter
from file_transfer.web_share_page import (
    render_web_share_html, get_available_storages, list_directory_items, resolve_storage_path
)


class BluetoothFallbackRequestedError(Exception):
    """Raised when the user clicks Transfer via Bluetooth on the Wi-Fi QR GUI."""


class WebShareDismissedError(Exception):
    """Raised when the user dismisses the Wi-Fi QR GUI without transferring."""


def sanitize_upload_rel_path(raw_rel: str, fallback_idx: int) -> Path:
    norm = str(raw_rel or "").replace("\\", "/").strip().lstrip("/")
    safe_parts = [p for p in norm.split("/") if p and p not in (".", "..")]
    if not safe_parts:
        return Path(f"upload_{fallback_idx}.dat")
    return Path(*safe_parts)


def handle_wifi_upload_request(raw_body: bytes, server, client_ip: str) -> tuple[int, dict]:
    """Handle preflight /api/upload-request so the Assistant asks Accept/Reject before receiving."""
    import uuid
    try:
        data = json.loads(raw_body.decode("utf-8", errors="ignore") or "{}")
        item_name = str(data.get("item_name") or "Incoming Wi-Fi item")
        total_size = data.get("total_size")
        sender_hint = data.get("sender_hint")
        sender_label = getattr(server, "target_device_name", None) or client_ip or "Wi-Fi Device"
        sender_disp = f"{sender_label}" + (f" ({sender_hint})" if sender_hint else "")
        asst = getattr(server, "assistant", None)

        from file_transfer import prompt_incoming_transfer_decision
        accepted, _, _ = prompt_incoming_transfer_decision(
            asst, "Wi-Fi", sender_disp, item_name, total_size, timeout_val=60.0
        )
        if accepted:
            token = uuid.uuid4().hex
            tokens = getattr(server, "approved_upload_tokens", None)
            if tokens is None:
                tokens = {}
                server.approved_upload_tokens = tokens
            tokens[token] = {
                "sender": sender_disp,
                "item_name": item_name,
                "is_folder": bool(data.get("is_folder", False)),
                "total_size": total_size,
            }
            return 200, {"accepted": True, "token": token}
        return 403, {"accepted": False, "message": "Transfer rejected by recipient."}
    except Exception as e:
        return 500, {"accepted": False, "message": str(e)}


def handle_wifi_multipart_upload(
    content_type: str,
    content_length: int,
    read_chunk_fn,
    server,
    client_ip: str,
    token: str = ""
) -> tuple[int, dict]:
    """Shared streaming multipart /api/upload handler for both QR WebShare and always-on port 12345."""
    from file_transfer import (
        emit_transfer_progress,
        prompt_incoming_transfer_decision,
        save_incoming_items_with_gui,
    )
    asst = getattr(server, "assistant", None)
    sender_label = getattr(server, "target_device_name", None) or client_ip or "Wi-Fi Device"
    tokens = getattr(server, "approved_upload_tokens", {})
    preapproved = tokens.pop(token, None) if (token and isinstance(tokens, dict)) else None

    if "multipart/form-data" not in (content_type or ""):
        return 400, {"status": "ERROR", "message": "Expected multipart/form-data"}

    boundary_match = re.search(r"boundary=([^;]+)", content_type)
    if not boundary_match:
        return 400, {"status": "ERROR", "message": "Missing boundary in multipart request"}
    boundary = boundary_match.group(1).strip().strip('"').encode("utf-8")

    item_label = (preapproved or {}).get("item_name") or "Incoming Wi-Fi upload"
    emit_transfer_progress(asst, "started", f"Wi-Fi Receive <- {sender_label}", f"Receiving {item_label}...")

    chunks = bytearray()
    bytes_read = 0
    last_pct = -1
    total_sz = max(1, int(content_length or 0))
    while bytes_read < content_length:
        chunk = read_chunk_fn(min(65536, content_length - bytes_read))
        if not chunk:
            break
        chunks.extend(chunk)
        bytes_read += len(chunk)
        pct = min(98, int((bytes_read / total_sz) * 100))
        if pct != last_pct:
            last_pct = pct
            filled = int(20 * pct / 100)
            print(f"\r[Wi-Fi Receive] [{'#' * filled}{'-' * (20 - filled)}] {pct}%", end="", flush=True)
            emit_transfer_progress(asst, "updated", pct, f"Receiving {item_label} ({pct}%)")
            if asst and hasattr(asst, "signals") and hasattr(asst.signals, "wifi_share_status_updated"):
                try:
                    asst.signals.wifi_share_status_updated.emit(f"Receiving {item_label}... {pct}%", pct)
                except Exception:
                    pass
    if last_pct >= 0:
        print()
    body = bytes(chunks)

    from file_transfer.base import (
        make_staging_dir, get_default_receive_directory, preallocate_file_space
    )
    try:
        from process_tree import prioritize_python_process
        prioritize_python_process()
    except Exception:
        pass

    temp_dir = make_staging_dir("wifi_uploads_", required_bytes=len(body))

    try:
        delimiter = b"--" + boundary
        parts = body.split(delimiter)
        rel_paths_override = None
        file_entries = []

        for part in parts:
            if not part or part in (b"--\r\n", b"--", b"\r\n"):
                continue
            header_end = part.find(b"\r\n\r\n")
            if header_end == -1:
                continue
            part_headers = part[:header_end].decode("utf-8", errors="ignore")
            part_data = part[header_end + 4:]
            if part_data.endswith(b"\r\n"):
                part_data = part_data[:-2]

            name_match = re.search(r'\bname="([^"]+)"', part_headers)
            fn_match = re.search(r'filename="([^"]*)"', part_headers)
            if not fn_match and name_match and name_match.group(1) == "rel_paths":
                try:
                    rel_paths_override = json.loads(part_data.decode("utf-8", errors="ignore"))
                except Exception:
                    pass
                continue

            if fn_match and len(part_data) > 0:
                file_entries.append((fn_match.group(1), part_data))

        if not preapproved and file_entries:
            first_name = Path(file_entries[0][0].replace("\\", "/")).parts[0] if file_entries[0][0] else "Incoming files"
            desc_name = first_name if len(file_entries) == 1 or "/" in file_entries[0][0].replace("\\", "/") else f"{len(file_entries)} files"
            accepted, _, _ = prompt_incoming_transfer_decision(
                asst, "Wi-Fi", sender_label, desc_name, content_length, timeout_val=60.0
            )
            if not accepted:
                emit_transfer_progress(asst, "finished", False, "Wi-Fi upload rejected by user.")
                return 403, {"status": "REJECTED", "message": "Transfer rejected by recipient."}

        saved_rel_paths = []
        for idx, (raw_fn, part_data) in enumerate(file_entries):
            candidate_raw = raw_fn
            if rel_paths_override and idx < len(rel_paths_override) and rel_paths_override[idx]:
                candidate_raw = rel_paths_override[idx]
            rel_p = sanitize_upload_rel_path(candidate_raw, idx + 1)
            file_out = temp_dir / rel_p
            file_out.parent.mkdir(parents=True, exist_ok=True)
            with open(file_out, "wb") as f:
                preallocated = preallocate_file_space(f, len(part_data))
                f.write(part_data)
                if preallocated:
                    f.truncate(len(part_data))
            saved_rel_paths.append(rel_p)

        top_roots = []
        for rel_p in saved_rel_paths:
            root_item = temp_dir / rel_p.parts[0]
            if str(root_item) not in top_roots:
                top_roots.append(str(root_item))

        is_folder_upload = any(Path(r).is_dir() for r in top_roots) or len(top_roots) > 1
        emit_transfer_progress(asst, "updated", 100, f"Received {len(saved_rel_paths)} file(s). Choose save folder...")
        emit_transfer_progress(asst, "finished", True, f"Received {len(saved_rel_paths)} file(s) over Wi-Fi.")

        final_saved = save_incoming_items_with_gui(
            asst,
            top_roots,
            is_folder=is_folder_upload,
            fallback_dir=get_default_receive_directory(required_bytes=content_length or len(body)),
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    try:
        server.uploaded = True
        server.transfer_success = True
        if hasattr(server, "done_event"):
            server.done_event.set()
    except Exception:
        pass

    req_target_name = getattr(server, "request_device_name", "requesting device")
    return 200, {
        "status": "SUCCESS",
        "message": f"Successfully received {len(saved_rel_paths)} item(s) on {req_target_name}.",
        "count": len(final_saved),
    }


class WebShareHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    
    def log_message(self, format, *args):
        pass

    def _send_ws_text(self, text: str):
        """Send a WebSocket unmasked text frame from server to client (RFC 6455)."""
        data = text.encode('utf-8')
        length = len(data)
        if length <= 125:
            header = bytes([0x81, length])
        elif length <= 65535:
            header = struct.pack('!BBH', 0x81, 126, length)
        else:
            header = struct.pack('!BBQ', 0x81, 127, length)
        try:
            self.connection.sendall(header + data)
        except Exception:
            pass

    def _recv_exact(self, num_bytes: int) -> bytes:
        """Read exact number of bytes from connection socket."""
        buf = bytearray()
        while len(buf) < num_bytes:
            chunk = self.connection.recv(num_bytes - len(buf))
            if not chunk:
                return bytes(buf)
            buf.extend(chunk)
        return bytes(buf)

    def _read_ws_frame(self):
        """Read and decode a masked client WebSocket frame (RFC 6455)."""
        header = self._recv_exact(2)
        if not header or len(header) < 2:
            return None, b""
        b1, b2 = header[0], header[1]
        opcode = b1 & 0x0F
        has_mask = (b2 & 0x80) != 0
        length = b2 & 0x7F
        if length == 126:
            ext = self._recv_exact(2)
            if not ext or len(ext) < 2:
                return None, b""
            length = struct.unpack('!H', ext)[0]
        elif length == 127:
            ext = self._recv_exact(8)
            if not ext or len(ext) < 8:
                return None, b""
            length = struct.unpack('!Q', ext)[0]

        mask = self._recv_exact(4) if has_mask else None
        if has_mask and (not mask or len(mask) < 4):
            return None, b""

        payload = self._recv_exact(length) if length > 0 else b""
        if has_mask and payload:
            unmasked = bytearray(payload)
            for i in range(len(unmasked)):
                unmasked[i] ^= mask[i % 4]
            payload = bytes(unmasked)

        return opcode, payload

    def _handle_websocket(self):
        """Perform RFC 6455 handshake and run keepalive & message exchange."""
        key = self.headers.get('Sec-WebSocket-Key', '').strip()
        if not key:
            self.send_error(400, "Missing Sec-WebSocket-Key")
            return

        GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        accept_raw = hashlib.sha1((key + GUID).encode('utf-8')).digest()
        accept_key = base64.b64encode(accept_raw).decode('utf-8')

        handshake_resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_key}\r\n\r\n"
        )
        self.connection.sendall(handshake_resp.encode('utf-8'))

        req_device_name = getattr(self.server, "request_device_name", f"{platform.node()} ({platform.system()} PC)")
        file_path = getattr(self.server, "file_path", None)
        is_dir = getattr(self.server, "is_directory", False)
        fname = file_path.name if file_path and file_path.exists() else ""
        fsize = 0
        if file_path and file_path.exists():
            try:
                fsize = file_path.stat().st_size
            except Exception:
                fsize = 0

        # Send welcome message containing request device name and shared item
        self._send_ws_text(json.dumps({
            "type": "welcome",
            "deviceName": req_device_name,
            "sharing": {
                "name": fname,
                "size": fsize,
                "is_directory": is_dir
            }
        }))

        if hasattr(self.server, "assistant") and self.server.assistant:
            asst = self.server.assistant
            if hasattr(asst, "signals") and hasattr(asst.signals, "wifi_share_status_updated"):
                asst.signals.wifi_share_status_updated.emit(f"Receiver connected ({req_device_name})", 0)

        # Message & Heartbeat loop
        while True:
            try:
                opcode, payload = self._read_ws_frame()
                if opcode is None or opcode == 0x8:
                    # Tab closed or client disconnected
                    break
                elif opcode == 0x9:
                    # Ping -> respond Pong
                    try:
                        self.connection.sendall(bytes([0x8A, len(payload)]) + payload)
                    except Exception:
                        break
                elif opcode == 0x1:
                    # Text JSON message
                    try:
                        msg = json.loads(payload.decode('utf-8', errors='ignore'))
                        mtype = msg.get("type")
                        if mtype == "ping":
                            self._send_ws_text(json.dumps({"type": "pong"}))
                        elif mtype == "client_info":
                            # Track real phone device model / OS identity via verified MAC when connected
                            try:
                                from file_transfer.discovery import verify_lan_device_identity
                                client_ip = self.client_address[0] if self.client_address else ""
                                target_hint = getattr(self.server, "target_device_name", "") or msg.get("osLabel", "")
                                if client_ip and target_hint:
                                    verify_lan_device_identity(client_ip, target_hint)
                            except Exception:
                                pass
                        elif mtype == "done":
                            # Receiver user clicked Done
                            self._send_ws_text(json.dumps({"type": "done_ack"}))
                            self.server.explicit_done = True
                            self.server.transfer_success = True
                            if hasattr(self.server, "done_event"):
                                self.server.done_event.set()
                            break
                        elif mtype == "close":
                            # Receiver closed tab
                            break
                    except Exception:
                        pass
            except Exception:
                break

        # Disconnection cleanup: NEVER terminate QR HTTP session solely on transient mobile WebSocket drop
        # (Mobile OS file/folder pickers pause browser background tabs and drop WS while choosing files!)
        explicit_done = bool(getattr(self.server, "explicit_done", False))
        if getattr(self.server, "uploaded", False):
            self.server.transfer_success = True
            if hasattr(self.server, "done_event"):
                self.server.done_event.set()
        elif explicit_done:
            self.server.transfer_success = True
            if hasattr(self.server, "done_event"):
                self.server.done_event.set()
        
    def do_GET(self):
        import urllib.parse
        parsed = urllib.parse.urlparse(self.path)
        clean_path = parsed.path
        query_params = urllib.parse.parse_qs(parsed.query)

        # WebSocket Upgrade Endpoint
        if clean_path in ['/ws', '/ws/']:
            upgrade = self.headers.get('Upgrade', '').lower()
            if 'websocket' in upgrade:
                self._handle_websocket()
                return

        file_path = getattr(self.server, "file_path", None)
        filename = file_path.name if file_path and file_path.exists() else "file"
        filesize = file_path.stat().st_size if file_path and file_path.exists() else 0

        # API: Available Storages
        if clean_path == '/api/storages':
            storages = get_available_storages()
            data = json.dumps(storages).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        # API: List Directory Items (Folders and Files)
        if clean_path == '/api/files':
            storage_id = query_params.get("storage", ["downloads"])[0]
            folder = query_params.get("folder", [""])[0]
            items = list_directory_items(storage_id, folder)
            data = json.dumps(items).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        # Serve Main Interactive Web Share Explorer
        if clean_path in ['/', '/index.html']:
            # Persist client IP <-> MAC identity as soon as recipient loads QR Web Share
            try:
                from file_transfer.discovery import verify_lan_device_identity
                client_ip = self.client_address[0] if self.client_address else ""
                target_hint = getattr(self.server, "target_device_name", "")
                if client_ip and client_ip not in ("127.0.0.1", "::1") and target_hint:
                    verify_lan_device_identity(client_ip, target_hint)
            except Exception:
                pass
            host_ip = getattr(self.server, "host_ip", "127.0.0.1")
            port = getattr(self.server, "port", 8080)
            is_dir = getattr(self.server, "is_directory", False)
            req_device_name = getattr(self.server, "request_device_name", f"{platform.node()} ({platform.system()} PC)")
            source_path = getattr(self.server, "source_path", file_path)
            html = render_web_share_html(file_path, host_ip=host_ip, port=port, is_directory=is_dir, request_device_name=req_device_name, source_name=(source_path.name if source_path else filename))
            data = html.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(data)
            return

        # API: Manifest of files inside shared directory for native folder wizard extraction
        if clean_path == '/api/folder-manifest':
            source_path = getattr(self.server, "source_path", None)
            if source_path and Path(source_path).exists() and Path(source_path).is_dir():
                root_dir = Path(source_path).resolve()
                files_list = []
                for p in sorted(root_dir.rglob('*')):
                    if p.is_file():
                        rel = p.relative_to(root_dir).as_posix()
                        files_list.append({"rel_path": rel, "size": p.stat().st_size})
                payload = json.dumps({"folder": root_dir.name, "files": files_list}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_error(404, "No shared folder active")
            return

        # API: Stream an individual file inside the active shared folder
        if clean_path == '/api/folder-file':
            source_path = getattr(self.server, "source_path", None)
            rel_req = query_params.get("path", [""])[0]
            if source_path and Path(source_path).is_dir() and rel_req:
                root_dir = Path(source_path).resolve()
                candidate = (root_dir / rel_req.lstrip("/\\")).resolve()
                if candidate.is_relative_to(root_dir) and candidate.exists() and candidate.is_file():
                    self._stream_file(candidate, mark_server_done=False)
                    return
            self.send_error(404, "File not found in shared folder")
            return

        # API: Download Any File or Folder from Explorer
        if clean_path == '/api/download':
            storage_id = query_params.get("storage", ["downloads"])[0]
            subpath = query_params.get("file", [""])[0]
            target_path = resolve_storage_path(storage_id, subpath)
            if target_path and target_path.exists():
                if target_path.is_dir():
                    import shutil
                    from file_transfer.base import make_staging_dir
                    dl_zip_dir = make_staging_dir("wifi_dl_zip_")
                    try:
                        base_name = dl_zip_dir / target_path.name
                        zip_archive = Path(shutil.make_archive(str(base_name), 'zip', root_dir=target_path.parent, base_dir=target_path.name))
                        self._stream_file(zip_archive, mark_server_done=False)
                    finally:
                        shutil.rmtree(dl_zip_dir, ignore_errors=True)
                elif target_path.is_file():
                    self._stream_file(target_path, mark_server_done=False)
            else:
                self.send_error(404, "File not found")
            return

        # Download Primary Shared File / Folder (Does NOT disconnect session)
        if clean_path == '/download':
            if file_path and file_path.exists():
                self._stream_file(file_path, mark_server_done=False)
            else:
                self.send_error(404, "No shared file active")
            return

        self.send_error(404, "Not Found")

    def _stream_file(self, target_file: Path, mark_server_done: bool = False):
        asst = getattr(self.server, "assistant", None)
        def _emit_prog(stage, a1, a2=""):
            try:
                from file_transfer import emit_transfer_progress
                emit_transfer_progress(asst, stage, a1, a2)
            except Exception:
                pass

        try:
            filename = target_file.name
            filesize = target_file.stat().st_size

            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self.send_header('Content-Length', str(filesize))
            self.send_header('Connection', 'close')
            self.end_headers()

            print("System: Preparing transfer...")
            print("System: Connecting...")
            print(f"System: Sending {filename}...")
            _emit_prog("started", f"Wi-Fi Send -> QR Receiver", f"Sending {filename}...")

            bytes_sent = 0
            last_pct = -1
            printed_pbar = [False, False, False, False] # 25, 50, 75, 100

            with open(target_file, 'rb') as f:
                while bytes_sent < filesize:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    bytes_sent += len(chunk)

                    pct = int((bytes_sent / filesize) * 100) if filesize > 0 else 100
                    if pct != last_pct:
                        last_pct = pct
                        _emit_prog("updated", pct, f"Sending {filename} ({pct}%)")
                    if pct >= 25 and not printed_pbar[0]:
                        print("System: 25%")
                        printed_pbar[0] = True
                    if pct >= 50 and not printed_pbar[1]:
                        print("System: 50%")
                        printed_pbar[1] = True
                    if pct >= 75 and not printed_pbar[2]:
                        print("System: 75%")
                        printed_pbar[2] = True
                    if pct >= 100 and not printed_pbar[3]:
                        print("System: 100%")
                        printed_pbar[3] = True

                    if asst and hasattr(asst, "signals") and hasattr(asst.signals, "wifi_share_status_updated"):
                        asst.signals.wifi_share_status_updated.emit(f"Downloading {filename}... {pct}%", pct)

            _emit_prog("finished", True, f"Sent {filename} over Wi-Fi.")
            print("System: Transfer complete")
            self.server.downloaded = True
            if mark_server_done:
                self.server.transfer_success = True
                if hasattr(self.server, "done_event"):
                    self.server.done_event.set()
        except Exception as e:
            _emit_prog("finished", False, f"Wi-Fi send failed: {e}")
            print(f"System: Transfer failed: {e}")
            if mark_server_done:
                self.server.transfer_success = False
                if hasattr(self.server, "done_event"):
                    self.server.done_event.set()

    @staticmethod
    def _sanitize_rel_path(raw_rel: str, fallback_idx: int) -> Path:
        norm = str(raw_rel or "").replace("\\", "/").strip().lstrip("/")
        safe_parts = [p for p in norm.split("/") if p and p not in (".", "..")]
        if not safe_parts:
            return Path(f"upload_{fallback_idx}.dat")
        return Path(*safe_parts)

    def _send_json_response(self, status_code: int, payload: dict):
        resp = json.dumps(payload).encode('utf-8')
        self.send_response(status_code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(resp)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(resp)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()

    def do_POST(self):
        import urllib.parse
        parsed = urllib.parse.urlparse(self.path)
        query_params = urllib.parse.parse_qs(parsed.query)
        client_ip = self.client_address[0] if self.client_address else "Wi-Fi Device"

        if parsed.path == '/api/upload-request':
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                raw_body = self.rfile.read(content_length) if content_length > 0 else b"{}"
                code, payload = handle_wifi_upload_request(raw_body, self.server, client_ip)
                self._send_json_response(code, payload)
                return
            except Exception as e:
                self._send_json_response(500, {"accepted": False, "message": str(e)})
                return

        if parsed.path == '/api/upload':
            try:
                token = query_params.get("token", [""])[0]
                content_type = self.headers.get('Content-Type', '')
                content_length = int(self.headers.get('Content-Length', 0))
                code, payload = handle_wifi_multipart_upload(
                    content_type, content_length, self.rfile.read, self.server, client_ip, token=token
                )
                self._send_json_response(code, payload)
                return
            except Exception as e:
                self.send_error(500, f"Upload error: {e}")
                return
        self.send_error(404, "Not Found")

class TCPTransportAdapter(BaseTransportAdapter):
    def can_handle(self, target_device: dict) -> bool:
        transport = (target_device.get("transport") or "").lower()
        if transport == "wifi":
            return True
        dtype = target_device.get("Type")
        device_id = target_device.get("Id", "")
        if dtype == "LAN" or device_id in ("localhost", "127.0.0.1"):
            return True
        if re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$", device_id):
            return True
        return False

    def _resolve_target_ip(self, tgt_name: str, target_device: dict) -> Optional[str]:
        # 1. Check UDP discovery service cache
        try:
            from file_transfer.discovery import get_discovery_service
            svc = get_discovery_service()
            if svc:
                with svc.lock:
                    for ip, info in svc.devices.items():
                        name = (info.get("name") or "").lower()
                        if tgt_name:
                            t_clean = tgt_name.lower().strip()
                            if t_clean in name or name in t_clean:
                                return ip
                            try:
                                from commands_bluetooth import get_match_score
                                if get_match_score(t_clean, name) >= 40:
                                    return ip
                            except Exception:
                                pass
        except Exception:
            pass

        # 2. Check local ARP table for active dynamic devices and probe port 12345 in parallel
        try:
            out = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=1.0).stdout
            candidate_ips = []
            for line in out.splitlines():
                m = re.search(r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+([0-9a-fA-F\:\-]+)\s+dynamic", line)
                if m:
                    candidate_ips.append(m.group(1))

            def probe_ip(ip):
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                        s.settimeout(0.2)
                        s.connect((ip, 12345))
                        s.sendall(b"PROBE_ASSISTANT")
                        resp = s.recv(1024)
                        if b"ASSISTANT_READY" in resp:
                            return ip
                except Exception:
                    pass
                return None

            if candidate_ips:
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(candidate_ips))) as ex:
                    futures = [ex.submit(probe_ip, ip) for ip in candidate_ips[:8]]
                    for f in concurrent.futures.as_completed(futures, timeout=0.3):
                        res_ip = f.result()
                        if res_ip:
                            return res_ip
        except Exception:
            pass

        return None

    def transfer_file(self, file_path: Path, target_device: dict, assistant, assistant_available: bool) -> bool:
        transport_type = (target_device.get("transport") or "").lower()
        target_ip = target_device.get("Id", "")
        tgt_name = target_device.get("Name") or "device"
        explicit_wifi = bool(target_device.get("explicit_user_wifi"))
        force_qr = bool(target_device.get("force_qr"))
        wifi_device_not_found = bool(target_device.get("wifi_device_not_found"))

        # If device ID is not an IP, try to resolve its LAN IP unless force_qr is set
        if not force_qr and not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$", target_ip) and target_ip not in ("localhost", "127.0.0.1"):
            resolved_ip = self._resolve_target_ip(tgt_name, target_device)
            if resolved_ip:
                target_device["Id"] = resolved_ip
                target_ip = resolved_ip
            else:
                if explicit_wifi or wifi_device_not_found:
                    return self._start_web_share(
                        file_path, assistant,
                        target_device_name=tgt_name,
                        wifi_device_not_found=wifi_device_not_found,
                    )
                raise ConnectionError(f"Target device {tgt_name} is not reachable on Wi-Fi.")

        # Priority 1: Assistant-to-Assistant Direct TCP Transfer (only if receiver actually runs Assistant)
        if assistant_available and target_ip:
            try:
                return self._transfer_assistant(file_path, target_device, assistant)
            except Exception as e:
                print(f"[Wi-Fi] Direct Assistant socket transfer failed: {e}")
                if transport_type == "wifi" or explicit_wifi or force_qr:
                    return self._start_web_share(
                        file_path, assistant,
                        target_device_name=tgt_name,
                        wifi_device_not_found=True,
                    )
                raise ConnectionError(f"Direct Wi-Fi transfer to {tgt_name} failed: {e}")

        # Device was found on Wi-Fi (or forced QR/explicit Wi-Fi) without desktop assistant -> directly create QR
        if transport_type == "wifi" or explicit_wifi or force_qr or target_ip:
            return self._start_web_share(
                file_path, assistant,
                target_device_name=tgt_name,
                wifi_device_not_found=wifi_device_not_found,
            )

        # Fallback: Native OS sharing
        if self._trigger_native_os_share(file_path, assistant):
            return True

        return self._start_web_share(
            file_path, assistant,
            target_device_name=tgt_name,
            wifi_device_not_found=wifi_device_not_found,
        )

    def _transfer_assistant(self, file_path: Path, target_device: dict, assistant) -> bool:
        tgt_name = target_device.get("Name") or "device"
        target_ip = target_device.get("Id")
        temp_archive_zip = None
        actual_send_path = file_path

        if file_path.is_dir():
            from file_transfer.base import make_staging_dir
            archive_dir = make_staging_dir("wifi_zip_")
            base_name = archive_dir / file_path.name
            temp_archive_zip = Path(shutil.make_archive(str(base_name), 'zip', root_dir=file_path.parent, base_dir=file_path.name))
            actual_send_path = temp_archive_zip
        else:
            archive_dir = None

        filename_clean = actual_send_path.name
        filesize = actual_send_path.stat().st_size
        
        print("System: Preparing transfer...")
        print("System: Connecting...")
        
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(5.0)
            sock.connect((target_ip, 12345))
        except Exception as e:
            print("System: Transfer failed")
            if sock:
                sock.close()
            if temp_archive_zip and temp_archive_zip.exists():
                try:
                    temp_archive_zip.unlink()
                except Exception:
                    pass
            raise TimeoutError("TIMEOUT")
            
        try:
            import platform
            computer_name = platform.node()
            header = f"SEND_FILE|{filename_clean}|{filesize}|{computer_name}"
            sock.sendall(header.encode('utf-8'))
            
            response = sock.recv(1024).decode('utf-8', errors='ignore').strip()
            if response == "ACCEPT":
                print("System: Sending file...")
                try:
                    from file_transfer import emit_transfer_progress
                except Exception:
                    emit_transfer_progress = None
                if emit_transfer_progress:
                    emit_transfer_progress(assistant, "started", f"Wi-Fi Send -> {tgt_name}", f"Sending {filename_clean}...")

                bytes_sent = 0
                last_pct = -1
                printed_25 = False
                printed_50 = False
                printed_75 = False
                printed_100 = False

                with open(actual_send_path, "rb") as f:
                    while bytes_sent < filesize:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        sock.sendall(chunk)
                        bytes_sent += len(chunk)

                        pct = int((bytes_sent / filesize) * 100) if filesize > 0 else 100
                        if emit_transfer_progress and pct != last_pct:
                            last_pct = pct
                            emit_transfer_progress(assistant, "updated", pct, f"Sending {filename_clean} ({pct}%)")
                        if pct >= 25 and not printed_25:
                            print("System: 25%")
                            printed_25 = True
                        if pct >= 50 and not printed_50:
                            print("System: 50%")
                            printed_50 = True
                        if pct >= 75 and not printed_75:
                            print("System: 75%")
                            printed_75 = True
                        if pct >= 100 and not printed_100:
                            print("System: 100%")
                            printed_100 = True

                if emit_transfer_progress:
                    emit_transfer_progress(assistant, "finished", True, f"Sent {filename_clean} to {tgt_name}.")
                print("System: Transfer complete")
                sock.close()
                return True
            elif response == "REJECT":
                print("System: Transfer failed")
                sock.close()
                raise ConnectionRefusedError("REJECT")
            else:
                print("System: Transfer failed")
                sock.close()
                raise TimeoutError("TIMEOUT")
        except (ConnectionRefusedError, TimeoutError):
            raise
        except socket.timeout:
            print("System: Transfer failed")
            if sock:
                sock.close()
            raise TimeoutError("TIMEOUT")
        except Exception as e:
            print("System: Transfer failed")
            if sock:
                sock.close()
            raise TimeoutError("TIMEOUT")
        finally:
            if temp_archive_zip and temp_archive_zip.exists():
                try:
                    temp_archive_zip.unlink(missing_ok=True)
                except Exception:
                    pass
            if archive_dir is not None:
                shutil.rmtree(archive_dir, ignore_errors=True)

    def _trigger_native_os_share(self, file_path: Path, assistant) -> bool:
        """Invokes the native operating system sharing mechanism across all 6 OS profiles."""
        from platform_utils import get_os_profile
        import shutil
        prof = get_os_profile()
        try:
            if prof == "windows":
                print("System: Preparing transfer...")
                print("System: Triggering native Bluetooth File Transfer Wizard...")
                proc = subprocess.Popen(["fsquirt.exe", "-send", "-file", str(file_path.resolve())])

                from file_transfer.bluetooth_adapter import is_fsquirt_running
                time.sleep(0.5)
                while is_fsquirt_running() or proc.poll() is None:
                    time.sleep(0.5)
                print("System: Transfer complete")
                return True

            if prof in ("linux", "chromeos"):
                print("System: Triggering native desktop Share portal...")
                if shutil.which("gdbus"):
                    cmd = [
                        "gdbus", "call", "--session",
                        "--dest", "org.freedesktop.portal.Desktop",
                        "--object-path", "/org/freedesktop/portal/desktop",
                        "--method", "org.freedesktop.portal.Share.ShareFile",
                        "", str(file_path.resolve())
                    ]
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    print("System: Transfer complete")
                    return True
                for helper in ("blueman-sendto", "bluetooth-sendto"):
                    if shutil.which(helper):
                        subprocess.Popen([helper, str(file_path.resolve())])
                        return True
                return False

            if prof == "macos":
                print("System: Triggering macOS Share menu...")
                as_code = f'tell application "Finder" to share (POSIX file "{file_path.resolve()}")'
                subprocess.run(["osascript", "-e", as_code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                print("System: Transfer complete")
                return True

            if prof == "android" and shutil.which("termux-share"):
                subprocess.Popen(["termux-share", "-a", "send", str(file_path.resolve())])
                return True
        except Exception as e:
            print(f"[TCP Adapter] Native OS share trigger failed: {e}")
        return False

    def _start_web_share(
        self,
        file_path: Path,
        assistant,
        target_device_name: str = "",
        wifi_device_not_found: bool = False,
    ) -> bool:
        """Starts a temporary HTTP Web Share server with QR Code and folder/file support."""
        from file_transfer.discovery import get_local_ip
        local_ip = get_local_ip()

        # Handle directory transfer by archiving to a clean temporary zip
        is_directory = file_path.is_dir()
        temp_archive_zip = None
        actual_serve_path = file_path

        archive_dir = None
        if is_directory:
            try:
                import shutil
                from file_transfer.base import make_staging_dir
                archive_dir = make_staging_dir("wifi_qr_zip_")
                base_name = archive_dir / file_path.name
                temp_archive_zip = Path(shutil.make_archive(str(base_name), 'zip', root_dir=file_path.parent, base_dir=file_path.name))
                actual_serve_path = temp_archive_zip
                print(f"[Wi-Fi Share] Packaged folder '{file_path.name}' into archive '{temp_archive_zip.name}'.")
            except Exception as e:
                print(f"[Wi-Fi Share] Error archiving folder: {e}")

        # Register with MultiTransportServer so port 12345 also serves this file directly
        try:
            from file_transfer import set_active_shared_file
            set_active_shared_file(actual_serve_path)
        except Exception:
            pass

        # Try standard web port 8080 first to avoid collision with port 12345
        server = None
        port = 8080
        for p in [8080, 8000, 8888, 12345, 12346, 12347]:
            try:
                server = ThreadingHTTPServer(('0.0.0.0', p), WebShareHandler)
                port = p
                break
            except Exception:
                continue
                
        if not server:
            print("System: Transfer failed")
            return False
            
        server.file_path = actual_serve_path
        server.source_path = file_path
        server.is_directory = is_directory
        server.original_name = file_path.name
        server.host_ip = local_ip
        server.port = port
        server.assistant = assistant
        server.target_device_name = target_device_name
        server.approved_upload_tokens = {}
        server.request_device_name = f"{platform.node()} ({platform.system()} PC)"
        server.downloaded = False
        server.uploaded = False
        server.transfer_success = False
        server.bluetooth_fallback_requested = False
        server.user_cancelled = False
        server.done_event = threading.Event()
        
        url = f"http://{local_ip}:{port}/"
        
        # Generate visual QR code for mobile scanning
        qr_file_path = None
        try:
            import qrcode
            qr = qrcode.QRCode(box_size=8, border=2)
            qr.add_data(url)
            qr.make(fit=True)
            qr_img = qr.make_image(fill_color="black", back_color="white")

            qr_dir = Path(__file__).resolve().parent.parent / "scratch"
            qr_dir.mkdir(parents=True, exist_ok=True)
            qr_file_path = qr_dir / "active_wifi_qr.png"
            qr_img.save(str(qr_file_path))

            print("\n" + "=" * 54)
            print(f" [Wi-Fi Share] SCAN QR CODE WITH YOUR PHONE CAMERA:")
            qr.print_ascii(invert=True)
            print(f" Web URL: {url}")
            print("=" * 54 + "\n")
        except Exception as e:
            print(f"[Wi-Fi Share] QR generation notice: {e}")

        if wifi_device_not_found:
            tgt_disp = target_device_name or "Target device"
            msg = f"{tgt_disp} was not found on Wi-Fi. QR code is ready on screen — scan it with your phone or click Transfer via Bluetooth: {url}"
            spoken_msg = f"{tgt_disp} was not found on Wi-Fi. Please scan the QR code on screen, or click Transfer via Bluetooth."
        else:
            msg = f"Web share is ready. On your device, scan the QR code on screen or open: {url}"
            spoken_msg = "Web share is ready. Please scan the QR code on screen with your phone."
        print(f"System: {msg}")

        def _on_bt_transfer():
            server.bluetooth_fallback_requested = True
            server.done_event.set()

        def _on_dismiss_card():
            if not server.bluetooth_fallback_requested:
                server.user_cancelled = True
            server.done_event.set()

        qr_options = {
            "wifi_device_not_found": bool(wifi_device_not_found),
            "target_device_name": target_device_name or "",
            "on_bluetooth_transfer": _on_bt_transfer if wifi_device_not_found else None,
            "on_dismiss": _on_dismiss_card,
        }

        # Trigger rich Wi-Fi File Sharing & Explorer Card in Desktop GUI Overlay
        if hasattr(assistant, "signals") and hasattr(assistant.signals, "wifi_share_requested"):
            try:
                qr_param = str(qr_file_path) if (qr_file_path and qr_file_path.exists()) else ""
                try:
                    assistant.signals.wifi_share_requested.emit(url, file_path, qr_param, qr_options)
                except TypeError:
                    assistant.signals.wifi_share_requested.emit(url, file_path, qr_param)
            except Exception as e:
                print(f"[Wi-Fi GUI] Error emitting wifi_share_requested: {e}")

        if hasattr(assistant, "display_output") and callable(assistant.display_output):
            assistant.display_output(f"System: {msg}")
        if hasattr(assistant, "speaker") and hasattr(assistant.speaker, "speak"):
            assistant.speaker.speak(spoken_msg, "en")
        
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        
        try:
            success = server.done_event.wait(timeout=300.0)
        finally:
            server.shutdown()
            server.server_close()
            # Permanently remove temporary zip archive & staging dir
            if temp_archive_zip and temp_archive_zip.exists():
                try:
                    temp_archive_zip.unlink(missing_ok=True)
                except Exception:
                    pass
            if archive_dir is not None:
                import shutil
                shutil.rmtree(archive_dir, ignore_errors=True)

        # Clean up GUI Wi-Fi card
        if hasattr(assistant, "signals") and hasattr(assistant.signals, "wifi_share_cleared"):
            try:
                assistant.signals.wifi_share_cleared.emit()
            except Exception:
                pass

        if getattr(server, "bluetooth_fallback_requested", False):
            raise BluetoothFallbackRequestedError(target_device_name or "Bluetooth fallback requested")

        if getattr(server, "user_cancelled", False):
            raise WebShareDismissedError("Wi-Fi share dismissed by user.")
        
        if success and server.transfer_success:
            if getattr(server, "uploaded", False):
                dev_disp = getattr(server, "request_device_name", "device")
                done_msg = f"Successfully received files on {dev_disp} via Wi-Fi."
            else:
                done_msg = f"Successfully transferred {file_path.name} via Wi-Fi Web Share."
            print(f"System: {done_msg}")
            if hasattr(assistant, "display_output") and callable(assistant.display_output):
                assistant.display_output(f"System: {done_msg}")
            if hasattr(assistant, "speaker") and hasattr(assistant.speaker, "speak"):
                assistant.speaker.speak(done_msg, "en")
            return True
        
        if not success:
            print("System: Transfer failed")
            raise TimeoutError("TIMEOUT")
            
        if not server.transfer_success:
            print("System: Transfer failed")
            raise TimeoutError("TIMEOUT")
            
        return True
