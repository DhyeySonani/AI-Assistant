import os
import sys
import json
import queue
import socket
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Global client queues for Server-Sent Events
_clients = []
_event_history = []
_clients_lock = threading.Lock()
_active_web_server = None
_web_server_lock = threading.Lock()


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

class WebUIHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Silence all standard HTTP logging (no prints to terminal)
        pass

    def do_GET(self):
        if self.path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

            q = queue.Queue()
            with _clients_lock:
                # Replay history to this client
                for historical_event in _event_history:
                    q.put(historical_event)
                _clients.append(q)

            try:
                while True:
                    # Block until an event is available
                    event = q.get()
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode("utf-8"))
                    self.wfile.flush()
            except Exception:
                pass
            finally:
                with _clients_lock:
                    if q in _clients:
                        _clients.remove(q)
            return

        # API: Report active cross-platform OS profile & friendly device label
        if self.path == "/api/platform":
            from platform_utils import get_os_profile, get_os_friendly_name, supports_desktop_qt
            prof = get_os_profile()
            payload = {
                "os_profile": prof,
                "device_name": get_os_friendly_name(prof),
                "desktop_qt": supports_desktop_qt(prof),
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode("utf-8"))
            return

        # API: List MTP storages
        if self.path.startswith("/api/mtp/storages"):
            from mtp_gui import MTPBackend
            import urllib.parse
            query = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(query)
            dev_name = params.get("device", [""])[0]
            storages = MTPBackend.get_storages(dev_name)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps(storages).encode("utf-8"))
            return

        # API: List MTP folder items (subfolders and files)
        if self.path.startswith("/api/mtp/files"):
            from mtp_gui import MTPBackend
            import urllib.parse
            query = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(query)
            dev_name = params.get("device", [""])[0]
            storage_name = params.get("storage", ["Internal shared storage"])[0]
            folder_path = params.get("folder", [""])[0]
            items = MTPBackend.list_folder(dev_name, storage_name, folder_path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps(items).encode("utf-8"))
            return

        # API: List Wi-Fi PC storages
        if self.path.startswith("/api/wifi/storages"):
            from file_transfer.web_share_page import get_available_storages
            storages = get_available_storages()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps(storages).encode("utf-8"))
            return

        # API: List Wi-Fi folder items (subfolders and files)
        if self.path.startswith("/api/wifi/files"):
            from file_transfer.web_share_page import list_directory_items
            import urllib.parse
            query = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(query)
            storage_id = params.get("storage", ["downloads"])[0]
            folder_path = params.get("folder", [""])[0]
            items = list_directory_items(storage_id, folder_path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps(items).encode("utf-8"))
            return

        # Serve static frontend files
        if self.path in ["", "/", "/index.html"]:
            static_dir = os.path.join(os.path.dirname(__file__), "web")
            index_path = os.path.join(static_dir, "index.html")
            if os.path.exists(index_path):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                with open(index_path, "rb") as f:
                    self.wfile.write(f.read())
                return
            else:
                self.send_error(404, "Index file not found")
                return

        self.send_error(404, "File not found")

def broadcast_event(event_type: str, data: dict):
    """Send an event to all connected web clients."""
    payload = {"type": event_type, "data": data}
    with _clients_lock:
        # Keep last 30 events in buffer to prevent memory growth
        _event_history.append(payload)
        if len(_event_history) > 30:
            _event_history.pop(0)
        for q in _clients:
            q.put(payload)

def get_local_ip() -> str:
    """Determine the local LAN IP address of this machine."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip

def stop_web_server() -> None:
    """Stop the active web UI server cleanly if running."""
    global _active_web_server
    with _web_server_lock:
        srv = _active_web_server
        _active_web_server = None
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass


def start_web_server(host: str = "0.0.0.0", port: int = 8000) -> ThreadingHTTPServer:
    """Start the web server in a background thread (reusing existing instance if bound)."""
    global _active_web_server
    local_ip = get_local_ip()

    # Save the connection URL to writable DATA_DIR instead of printing to terminal
    try:
        from config import DATA_DIR
        url_file = Path(DATA_DIR) / "web_ui_url.txt"
        with open(url_file, "w", encoding="utf-8") as f:
            f.write(f"Web GUI is accessible at:\n")
            f.write(f"Local: http://localhost:{port}\n")
            f.write(f"LAN:   http://{local_ip}:{port}\n")
    except Exception:
        pass

    with _web_server_lock:
        if _active_web_server is not None:
            return _active_web_server
        server = _ReusableThreadingHTTPServer((host, port), WebUIHandler)
        _active_web_server = server
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        return server
