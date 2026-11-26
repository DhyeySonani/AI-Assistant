from PySide6.QtCore import Qt, QPoint, Signal, QObject, QTimer, QPropertyAnimation, QEasingCurve, QRect, QEvent, QUrl
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QFrame, QGraphicsDropShadowEffect, QScrollArea,
    QGraphicsOpacityEffect, QSizePolicy, QLineEdit, QListWidget, QListWidgetItem, QComboBox,
    QProgressBar
)
from PySide6.QtGui import QFont, QColor, QMouseEvent, QPainter, QBrush, QPen, QDesktopServices, QImage, QPixmap
import html
import re
from pathlib import Path
from typing import Optional

class OverlaySignals(QObject):
    """Signals for inter-thread communication between Speech Assistant and GUI."""
    status_changed = Signal(str)      # "listening", "thinking", "speaking", "idle", "paused"
    text_updated = Signal(str, str)   # (category, text) -> category: "system"
    mic_toggle_requested = Signal()   # emitted when UI toggles mic state
    close_requested = Signal()        # emitted when UI is closed
    show_requested = Signal()         # show overlay GUI
    hide_requested = Signal()         # hide overlay GUI
    search_result_received = Signal(dict) # search results containing text, images, and videos
    credential_prompt_requested = Signal(str, str, object, object)  # (device_id, device_name, on_submit, on_cancel)
    credential_prompt_cleared = Signal()
    mtp_browser_requested = Signal(str, object, object)  # (device_name, file_to_send, on_done)
    wifi_share_requested = Signal(str, object, str, object)  # (url, file_path, qr_path, options)
    wifi_share_status_updated = Signal(str, int)  # (status, percent)
    wifi_share_cleared = Signal()
    save_incoming_files_requested = Signal(list, bool, object)  # (temp_file_paths, is_folder, on_done)
    pick_save_folder_requested = Signal(str, str, object)       # (item_name, default_dir, on_done)
    pick_files_for_send_requested = Signal(bool, object)        # (is_folder, on_done)
    incoming_transfer_prompt_requested = Signal(str, str, str, str, object)  # (transport, sender, item_name, size_str, on_decision)
    incoming_transfer_prompt_cleared = Signal()
    transfer_progress_started = Signal(str, str)   # (title, status_text)
    transfer_progress_updated = Signal(int, str)   # (percent, status_text)
    transfer_progress_finished = Signal(bool, str) # (success, status_text)

class StatusDot(QWidget):
    """A custom widget that draws a beautiful, glowing, pulsing status circle."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self.color = QColor("#64748b")  # Default gray (idle)
        self.glow_radius = 0.0
        self.glow_dir = 1.0
        
        # Micro-animation pulsing timer: only active during active states (listening, thinking, speaking)
        # to avoid burning CPU cycles on continuous idle repaints
        self.pulse_timer = QTimer(self)
        self.pulse_timer.timeout.connect(self.update_pulse)

    def set_status(self, status: str):
        status = status.lower()
        should_pulse = False
        if status == "listening":
            self.color = QColor("#06b6d4")  # Vibrant Cyan
            should_pulse = True
        elif status in ["thinking", "processing"]:
            self.color = QColor("#f59e0b")  # Gold/Amber
            should_pulse = True
        elif status == "speaking":
            self.color = QColor("#10b981")  # Emerald Green
            should_pulse = True
        elif status == "paused":
            self.color = QColor("#f43f5e")  # Rose Red
            should_pulse = False
        else:
            self.color = QColor("#64748b")  # Slate Gray (idle)
            should_pulse = False

        if should_pulse:
            if not self.pulse_timer.isActive():
                self.pulse_timer.start(50)  # ~20 FPS for active states
        else:
            if self.pulse_timer.isActive():
                self.pulse_timer.stop()
            self.glow_radius = 0.0
        self.update()

    def update_pulse(self):
        if not self.isVisible():
            if self.pulse_timer.isActive():
                self.pulse_timer.stop()
            return
        self.glow_radius += 0.25 * self.glow_dir
        if self.glow_radius >= 6.0:
            self.glow_radius = 6.0
            self.glow_dir = -1.0
        elif self.glow_radius <= 0.0:
            self.glow_radius = 0.0
            self.glow_dir = 1.0
        self.update()

    def hideEvent(self, event):
        if self.pulse_timer.isActive():
            self.pulse_timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        
        # 1. Draw pulsing glow outer circle
        glow_color = QColor(self.color)
        alpha = int(90 - self.glow_radius * 12)
        glow_color.setAlpha(max(10, alpha))
        painter.setBrush(QBrush(glow_color))
        painter.setPen(Qt.NoPen)
        
        center_x = self.width() / 2.0
        center_y = self.height() / 2.0
        base_r = min(center_x, center_y) * 0.45
        radius = base_r + self.glow_radius
        painter.drawEllipse(QPoint(int(center_x), int(center_y)), int(radius), int(radius))
        
        # 2. Draw solid inner core dot
        painter.setBrush(QBrush(self.color))
        core_r = max(4, int(base_r * 0.7))
        painter.drawEllipse(QPoint(int(center_x), int(center_y)), core_r, core_r)


class SearchResultCard(QFrame):
    """A self-contained card holding a single question's title, text, image, and inline video player."""
    image_loaded = Signal(object)

    def __init__(self, title: str, summary: str, image_url: str, video_url: str, parent=None):
        super().__init__(parent)
        self.setObjectName("ResultCard")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("""
            #ResultCard {
                background-color: #1e293b;
                border: 2px solid #0284c7;
                border-radius: 12px;
            }
            QLabel {
                color: #ffffff;
                font-family: 'Segoe UI', 'Inter', 'Outfit', sans-serif;
            }
            #CardTitle {
                font-size: 14px;
                font-weight: 800;
                color: #38bdf8;
                padding-bottom: 2px;
            }
            #CardSummary {
                font-size: 13px;
                color: #ffffff;
                font-weight: 600;
                line-height: 1.5;
            }
        """)

        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(12, 10, 12, 10)
        self.layout.setSpacing(8)

        # Title
        self.title_label = QLabel(self)
        self.title_label.setObjectName("CardTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setTextFormat(Qt.RichText)
        # Enable text copyable by mouse drag
        self.title_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        
        escaped_title = html.escape(title)
        self.title_label.setText(f"<div style='white-space: pre-wrap; word-wrap: break-word;'><b>{escaped_title}</b></div>")
        self.layout.addWidget(self.title_label)

        # Summary text
        self.summary_label = QLabel(self)
        self.summary_label.setObjectName("CardSummary")
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextFormat(Qt.RichText)
        # Enable text copyable by mouse drag
        self.summary_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.summary_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.MinimumExpanding)
        self.layout.addWidget(self.summary_label)

        # Typewriter variables
        self.summary_text = summary
        self.typing_index = 0

        # Asynchronous image display
        self.image_label = QLabel(self)
        self.image_label.setAlignment(Qt.AlignCenter)
        self.image_label.setStyleSheet("""
            border: 1px solid rgba(255, 255, 255, 0.05);
            border-radius: 8px;
            background-color: rgba(255, 255, 255, 0.01);
        """)
        self.image_label.setMinimumHeight(140)
        self.image_label.setMaximumHeight(140)
        self.image_label.hide()
        self.layout.addWidget(self.image_label)

        # Inline WebEngine Video Player
        self.video_web_view = None
        self.video_url = video_url
        if video_url:
            try:
                from PySide6.QtWebEngineWidgets import QWebEngineView
                from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineSettings
                QWebEngineProfile.defaultProfile().setHttpUserAgent(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                )
                self.video_web_view = QWebEngineView(self)
                self.video_web_view.setMinimumHeight(180)
                self.video_web_view.setMaximumHeight(180)
                self.video_web_view.setStyleSheet("""
                    border: 1px solid rgba(255, 255, 255, 0.08);
                    background-color: #000000;
                """)
                
                # Configure player settings
                settings = self.video_web_view.settings()
                settings.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
                settings.setAttribute(QWebEngineSettings.PluginsEnabled, True)
                settings.setAttribute(QWebEngineSettings.JavascriptEnabled, True)
                settings.setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, True)
                
                self.video_web_view.setUrl(QUrl(video_url))
                self.layout.addWidget(self.video_web_view)
            except Exception as e:
                print(f"[Overlay UI] Video player deferred or unavailable: {e}")

            # Clickable Play Card Fallback link. Since default PySide6 builds are compiled
            # without proprietary codecs (H.264/AAC), embedding YouTube directly may fail.
            # This link opens the video stream in standard desktop browsers (Chrome/Firefox) with built-in H.264 decoders.
            self.yt_link = QPushButton("🔗 Can't Play? Click here to watch on YouTube", self)
            self.yt_link.setCursor(Qt.PointingHandCursor)
            self.yt_link.setStyleSheet("""
                QPushButton {
                    background-color: transparent;
                    border: none;
                    color: #22d3ee;
                    font-size: 11px;
                    text-decoration: underline;
                    padding: 2px;
                    text-align: left;
                }
                QPushButton:hover {
                    color: #06b6d4;
                }
            """)
            self.yt_link.clicked.connect(self.open_external_video)
            self.layout.addWidget(self.yt_link)

        # Wire up image signals
        self.image_loaded.connect(self.set_image_pixmap)
        
        if image_url:
            self.load_image_from_url(image_url)

        # Set text immediately for simultaneous display and playback
        self.summary_label.setText(self.format_text_to_html(summary))
        QTimer.singleShot(50, self.scroll_to_bottom)

    def format_text_to_html(self, text: str) -> str:
        escaped = html.escape(text)
        escaped = re.sub(r"\*\*(.*?)\*\*", r"<b>\1</b>", escaped)
        return f"<div style='white-space: pre-wrap; word-wrap: break-word; line-height: 1.5; color: #ffffff; font-size: 13px; font-weight: 600;'>{escaped}</div>"

    def scroll_to_bottom(self):
        parent = self.window()
        if hasattr(parent, "scroll_area"):
            parent.scroll_area.verticalScrollBar().setValue(
                parent.scroll_area.verticalScrollBar().maximum()
            )

    def load_image_from_url(self, url: str):
        def worker():
            try:
                import requests
                headers = {"User-Agent": "Mozilla/5.0"}
                r = requests.get(url, headers=headers, timeout=5)
                if r.status_code == 200:
                    image = QImage()
                    image.loadFromData(r.content)
                    pixmap = QPixmap.fromImage(image)
                    self.image_loaded.emit(pixmap)
            except Exception as e:
                print(f"[Warning] Failed to fetch card image: {e}")
        
        import threading
        threading.Thread(target=worker, daemon=True).start()

    def set_image_pixmap(self, pixmap):
        if pixmap and not pixmap.isNull():
            self.image_label.setPixmap(pixmap.scaled(
                320, 140, 
                Qt.KeepAspectRatio, 
                Qt.SmoothTransformation
            ))
            self.image_label.show()

    def open_external_video(self):
        if self.video_url:
            url_str = self.video_url
            if "/embed/" in url_str:
                url_str = url_str.replace("/embed/", "/watch?v=")
            QDesktopServices.openUrl(QUrl(url_str))

    def stop_playback(self):
        """Release WebEngine memory resources and hide the video widgets."""
        if self.video_web_view:
            self.video_web_view.setUrl(QUrl("about:blank"))
            self.video_web_view.hide()
        if hasattr(self, "yt_link"):
            self.yt_link.hide()

    def restore_playback(self):
        """Restore the video player URL and show the widgets."""
        if self.video_web_view and self.video_url:
            self.video_web_view.setUrl(QUrl(self.video_url))
            self.video_web_view.show()
        if hasattr(self, "yt_link"):
            self.yt_link.show()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QBrush(QColor("#1e293b")))
        painter.setPen(QPen(QColor("#0284c7"), 2))
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.drawRoundedRect(rect, 12, 12)
        painter.end()


class CredentialPromptWidget(QFrame):
    """Interactive card prompting user for PIN/Password to unlock a connected device."""
    def __init__(self, device_id: str, device_name: str, on_submit, on_cancel, parent=None):
        super().__init__(parent)
        self.device_id = device_id
        self.on_submit = on_submit
        self.on_cancel = on_cancel

        self.setObjectName("CredentialPromptCard")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("""
            #CredentialPromptCard {
                background: #0f172a;
                border: 1.5px solid rgba(6, 182, 212, 0.65);
                border-radius: 12px;
            }
            #CredTitle {
                color: #22d3ee;
                font-size: 12px;
                font-weight: bold;
            }
            #CredDesc {
                color: #cbd5e1;
                font-size: 11px;
            }
            QLineEdit {
                background: rgba(30, 41, 59, 0.85);
                border: 1px solid rgba(148, 163, 184, 0.35);
                border-radius: 6px;
                color: #f8fafc;
                font-size: 13px;
                padding: 5px 8px;
            }
            QLineEdit:focus {
                border-color: #06b6d4;
            }
            QPushButton#UnlockBtn {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #06b6d4, stop:1 #3b82f6);
                border: none;
                border-radius: 6px;
                color: white;
                font-weight: bold;
                font-size: 11px;
                padding: 6px 12px;
            }
            QPushButton#UnlockBtn:hover {
                background: #0891b2;
            }
            QPushButton#DeviceScreenBtn {
                background: transparent;
                border: 1px solid rgba(148, 163, 184, 0.4);
                border-radius: 6px;
                color: #94a3b8;
                font-size: 11px;
                padding: 6px 10px;
            }
            QPushButton#DeviceScreenBtn:hover {
                background: rgba(255, 255, 255, 0.08);
                color: #f1f5f9;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        title = QLabel(f"🔐 Authentication Required: {device_name}", self)
        title.setObjectName("CredTitle")
        layout.addWidget(title)

        desc = QLabel("🔒 Please enter your PIN or password below to unlock:", self)
        desc.setObjectName("CredDesc")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        input_row = QHBoxLayout()
        input_row.setSpacing(6)

        self.input_field = QLineEdit(self)
        self.input_field.setEchoMode(QLineEdit.Password)
        self.input_field.setPlaceholderText("Enter PIN or Password...")
        self.input_field.returnPressed.connect(self._handle_submit)
        input_row.addWidget(self.input_field)

        self.toggle_btn = QPushButton("👁️", self)
        self.toggle_btn.setFixedSize(28, 28)
        self.toggle_btn.clicked.connect(self._toggle_echo)
        input_row.addWidget(self.toggle_btn)
        layout.addLayout(input_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.unlock_btn = QPushButton("Unlock", self)
        self.unlock_btn.setObjectName("UnlockBtn")
        self.unlock_btn.setCursor(Qt.PointingHandCursor)
        self.unlock_btn.clicked.connect(self._handle_submit)
        btn_row.addWidget(self.unlock_btn)

        self.fallback_btn = QPushButton("Use Device Screen", self)
        self.fallback_btn.setObjectName("DeviceScreenBtn")
        self.fallback_btn.setCursor(Qt.PointingHandCursor)
        self.fallback_btn.clicked.connect(self._handle_cancel)
        btn_row.addWidget(self.fallback_btn)

        layout.addLayout(btn_row)

    def _toggle_echo(self):
        if self.input_field.echoMode() == QLineEdit.Password:
            self.input_field.setEchoMode(QLineEdit.Normal)
        else:
            self.input_field.setEchoMode(QLineEdit.Password)

    def _handle_submit(self):
        text = self.input_field.text().strip()
        if text:
            if self.on_submit:
                self.on_submit(text)
            self.deleteLater()

    def _handle_cancel(self):
        if self.on_cancel:
            self.on_cancel()
        self.deleteLater()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QBrush(QColor("#0f172a")))
        painter.setPen(QPen(QColor("#06b6d4"), 2))
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.drawRoundedRect(rect, 12, 12)
        painter.end()


class WifiShareCardWidget(QFrame):
    """Interactive Wi-Fi File Sharing & Storage Explorer card for Desktop Overlay."""
    def __init__(
        self,
        url: str,
        file_path: Optional[Path] = None,
        qr_path: Optional[str] = None,
        parent=None,
        options: Optional[dict] = None,
    ):
        super().__init__(parent)
        self.url = url
        self.file_path = Path(file_path) if file_path else None
        self.qr_path = str(qr_path) if qr_path else None
        self.options = dict(options) if isinstance(options, dict) else {}
        self._action_taken = False
        self._on_bluetooth_transfer = self.options.get("on_bluetooth_transfer")
        self._on_dismiss = self.options.get("on_dismiss")
        self.bluetooth_btn = None
        self.current_storage_id = "downloads"
        self.current_subpath = ""
        self.setObjectName("WifiShareCard")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("""
            #WifiShareCard {
                background-color: #0f172a;
                border: 2px solid #0284c7;
                border-radius: 14px;
                padding: 10px;
            }
            QLabel {
                color: #e2e8f0;
                font-size: 12px;
            }
            QPushButton {
                background: #1e293b;
                color: #f8fafc;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 5px 10px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background: #334155;
            }
            QComboBox {
                background: #1e293b;
                color: #f8fafc;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 11px;
            }
            QListWidget {
                background: #0f172a;
                color: #f1f5f9;
                border: 1px solid #334155;
                border-radius: 8px;
                font-size: 11px;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Header
        header = QHBoxLayout()
        icon = QLabel("🌐")
        icon.setStyleSheet("font-size: 18px;")
        header.addWidget(icon)

        title = QLabel("<b>Wi-Fi Direct File Sharing</b>")
        title.setStyleSheet("font-size: 13px; color: #38bdf8;")
        header.addWidget(title)

        header.addStretch()

        badge = QLabel("Ready")
        badge.setStyleSheet("background: rgba(34, 197, 94, 0.2); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.4); border-radius: 10px; padding: 2px 8px; font-size: 10px; font-weight: 700;")
        header.addWidget(badge)
        layout.addLayout(header)

        if self.options.get("wifi_device_not_found"):
            dev_label = str(self.options.get("target_device_name") or "").strip() or "Target device"
            warn_lbl = QLabel(
                f"⚠️ <b>{dev_label}</b> was not found on Wi-Fi. Scan QR below or switch to Bluetooth."
            )
            warn_lbl.setWordWrap(True)
            warn_lbl.setStyleSheet(
                "background: rgba(245, 158, 11, 0.14); border: 1px solid rgba(245, 158, 11, 0.45); "
                "border-radius: 7px; padding: 6px 8px; color: #fcd34d; font-size: 11px;"
            )
            layout.addWidget(warn_lbl)

        # File being shared
        if self.file_path and self.file_path.exists():
            is_dir = self.file_path.is_dir()
            icon_tag = "📁" if is_dir else "📄"
            fsize = 0
            try:
                fsize = sum(f.stat().st_size for f in self.file_path.rglob('*') if f.is_file()) if is_dir else self.file_path.stat().st_size
            except Exception:
                fsize = 0
            sz_str = f"{fsize/1048576:.1f} MB" if fsize > 1048576 else (f"{fsize/1024:.1f} KB" if fsize > 1024 else f"{fsize} B")
            kind_str = "Folder Archive" if is_dir else "File"
            file_box = QLabel(f"{icon_tag} <b>Sharing {kind_str}:</b> {self.file_path.name} <span style='color:#94a3b8;'>({sz_str})</span>")
            file_box.setStyleSheet("background: #0f172a; border: 1px solid #1e293b; border-radius: 6px; padding: 6px 10px; color: #4ade80;")
            layout.addWidget(file_box)

        # QR Code Display
        if self.qr_path and Path(self.qr_path).exists():
            qr_frame = QFrame()
            qr_frame.setStyleSheet("background: #0f172a; border: 1px solid #1e293b; border-radius: 10px; padding: 8px;")
            qr_layout = QVBoxLayout(qr_frame)
            qr_layout.setContentsMargins(4, 4, 4, 4)
            qr_layout.setAlignment(Qt.AlignCenter)

            qr_img_label = QLabel()
            pix = QPixmap(self.qr_path)
            if not pix.isNull():
                qr_img_label.setPixmap(pix.scaled(150, 150, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                qr_img_label.setStyleSheet("background: white; border-radius: 8px; padding: 4px; border: 2px solid #38bdf8;")
                qr_layout.addWidget(qr_img_label, alignment=Qt.AlignCenter)

                scan_label = QLabel("📱 <b>Scan QR Code with your phone camera</b>")
                scan_label.setStyleSheet("color: #38bdf8; font-size: 11px; margin-top: 4px;")
                qr_layout.addWidget(scan_label, alignment=Qt.AlignCenter)

            layout.addWidget(qr_frame)

        # Recipient Target Destination Indicator
        dest_hint = QLabel("📥 <b>Wi-Fi Transfer:</b> Open on recipient (iOS / Android / Windows / Mac / Linux / Chromebook) to save via OS native Files wizard")
        dest_hint.setWordWrap(True)
        dest_hint.setStyleSheet("background: rgba(30, 41, 59, 0.6); border-radius: 6px; padding: 5px 8px; color: #cbd5e1; font-size: 11px;")
        layout.addWidget(dest_hint)

        # URL Box
        url_box = QHBoxLayout()
        url_lbl = QLabel(f"📱 <b>URL:</b> <a href='{self.url}' style='color:#38bdf8; text-decoration:none;'>{self.url}</a>")
        url_lbl.setOpenExternalLinks(True)
        url_box.addWidget(url_lbl, stretch=1)

        copy_btn = QPushButton("Copy")
        copy_btn.clicked.connect(self._copy_url)
        url_box.addWidget(copy_btn)

        open_btn = QPushButton("Open")
        open_btn.clicked.connect(self._open_url)
        url_box.addWidget(open_btn)
        layout.addLayout(url_box)

        # Progress bar & Status & Footer
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                background: #1e293b;
                border: 1px solid #334155;
                border-radius: 6px;
                height: 14px;
                text-align: center;
                color: #f8fafc;
                font-size: 10px;
                font-weight: 700;
            }
            QProgressBar::chunk {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0284c7, stop:1 #10b981);
                border-radius: 5px;
            }
        """)
        layout.addWidget(self.progress_bar)

        self.status_lbl = QLabel("Scan QR code or open link on phone to connect...")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
        layout.addWidget(self.status_lbl)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        if self.options.get("wifi_device_not_found") or callable(self._on_bluetooth_transfer):
            self.bluetooth_btn = QPushButton("🔵 Transfer via Bluetooth")
            self.bluetooth_btn.setStyleSheet("""
                QPushButton {
                    background: #2563eb;
                    color: #ffffff;
                    border: 1px solid #3b82f6;
                    border-radius: 7px;
                    padding: 6px 12px;
                    font-size: 11px;
                    font-weight: 700;
                }
                QPushButton:hover {
                    background: #1d4ed8;
                }
                QPushButton:disabled {
                    background: #1e3a8a;
                    color: #93c5fd;
                }
            """)
            self.bluetooth_btn.clicked.connect(self._trigger_bluetooth_transfer)
            footer.addWidget(self.bluetooth_btn, stretch=1)
        else:
            footer.addStretch()

        self.dismiss_btn = QPushButton("Dismiss")
        self.dismiss_btn.clicked.connect(self._handle_dismiss)
        footer.addWidget(self.dismiss_btn)
        layout.addLayout(footer)

    def _trigger_bluetooth_transfer(self):
        if self._action_taken:
            return
        self._action_taken = True
        if self.bluetooth_btn is not None:
            self.bluetooth_btn.setEnabled(False)
            self.bluetooth_btn.setText("Switching to Bluetooth...")
        self.status_lbl.setText("Switching to Bluetooth transfer...")
        if callable(self._on_bluetooth_transfer):
            try:
                self._on_bluetooth_transfer()
            except Exception:
                pass

    def _handle_dismiss(self):
        if not self._action_taken and callable(self._on_dismiss):
            self._action_taken = True
            try:
                self._on_dismiss()
            except Exception:
                pass
        self.deleteLater()

    def _copy_url(self):
        cb = QApplication.clipboard()
        if cb:
            cb.setText(self.url)
            self.status_lbl.setText("Link copied to clipboard!")

    def _open_url(self):
        import webbrowser
        webbrowser.open(self.url)

    def update_status(self, text: str, pct: int = 0):
        self.status_lbl.setText(text)
        if pct and pct > 0:
            self.progress_bar.setVisible(True)
            self.progress_bar.setValue(max(0, min(100, int(pct))))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QBrush(QColor("#0f172a")))
        painter.setPen(QPen(QColor("#0284c7"), 2))
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.drawRoundedRect(rect, 14, 14)
        painter.end()


class IncomingTransferCardWidget(QFrame):
    """Interactive card prompting user to Accept or Reject an incoming Wi-Fi/Bluetooth transfer."""
    def __init__(self, transport: str, sender: str, item_name: str, size_str: str, on_decision, parent=None):
        super().__init__(parent)
        self._decided = False
        self.on_decision = on_decision
        self.setObjectName("IncomingTransferCard")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("""
            #IncomingTransferCard {
                background-color: #0f172a;
                border: 2px solid #f59e0b;
                border-radius: 14px;
                padding: 10px;
            }
            QLabel {
                color: #f8fafc;
                font-size: 12px;
            }
            QPushButton {
                border-radius: 7px;
                padding: 6px 14px;
                font-size: 12px;
                font-weight: 700;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        header = QHBoxLayout()
        t_low = (transport or "").lower()
        t_icon = "📶" if "wifi" in t_low or "wi-fi" in t_low else "🔵"
        title = QLabel(f"{t_icon} <b>Incoming {transport} Transfer</b>")
        title.setStyleSheet("color: #fbbf24; font-size: 13px;")
        header.addWidget(title)
        header.addStretch()
        layout.addLayout(header)

        safe_sender = html.escape(sender or "Unknown Device")
        safe_item = html.escape(item_name or "Incoming item")
        safe_size = html.escape(size_str or "")
        info = QLabel(
            f"<b>From:</b> {safe_sender}<br>"
            f"<b>Item:</b> {safe_item}" + (f" <span style='color:#94a3b8;'>({safe_size})</span>" if safe_size else "")
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        hint = QLabel("Accept to choose where to save on this PC, or say 'Accept' / 'Reject'.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #cbd5e1; font-size: 11px;")
        layout.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.reject_btn = QPushButton("Reject")
        self.reject_btn.setStyleSheet("background: #7f1d1d; color: #fecaca; border: 1px solid #ef4444;")
        self.reject_btn.clicked.connect(lambda: self._decide(False))
        btn_row.addWidget(self.reject_btn)

        self.accept_btn = QPushButton("Accept & Save...")
        self.accept_btn.setStyleSheet("background: #059669; color: #ffffff; border: 1px solid #10b981;")
        self.accept_btn.clicked.connect(lambda: self._decide(True))
        btn_row.addWidget(self.accept_btn)
        layout.addLayout(btn_row)

    def _decide(self, accepted: bool):
        if self._decided:
            return
        self._decided = True
        self.accept_btn.setEnabled(False)
        self.reject_btn.setEnabled(False)
        if self.on_decision:
            try:
                self.on_decision(accepted)
            except Exception:
                pass
        self.deleteLater()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QBrush(QColor("#0f172a")))
        painter.setPen(QPen(QColor("#f59e0b"), 2))
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.drawRoundedRect(rect, 14, 14)
        painter.end()


class TransferProgressCardWidget(QFrame):
    """Live progress bar widget for USB / Wi-Fi / Bluetooth send and receive operations."""
    def __init__(self, title: str, status_text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("TransferProgressCard")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._border_color = QColor("#38bdf8")
        self.setStyleSheet("""
            #TransferProgressCard {
                background-color: #0f172a;
                border: 2px solid #38bdf8;
                border-radius: 14px;
                padding: 10px;
            }
            QLabel {
                color: #e2e8f0;
                font-size: 12px;
            }
            QPushButton {
                background: #1e293b;
                color: #f8fafc;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 11px;
                font-weight: 600;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        header = QHBoxLayout()
        self.title_lbl = QLabel(f"<b>{html.escape(title)}</b>")
        self.title_lbl.setStyleSheet("color: #38bdf8; font-size: 13px;")
        header.addWidget(self.title_lbl, stretch=1)

        self.pct_lbl = QLabel("0%")
        self.pct_lbl.setStyleSheet("color: #4ade80; font-weight: 700; font-size: 12px;")
        header.addWidget(self.pct_lbl)
        layout.addLayout(header)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                background: #1e293b;
                border: 1px solid #334155;
                border-radius: 6px;
                height: 16px;
                text-align: center;
                color: #ffffff;
                font-size: 10px;
                font-weight: 700;
            }
            QProgressBar::chunk {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #06b6d4, stop:1 #10b981);
                border-radius: 5px;
            }
        """)
        layout.addWidget(self.progress_bar)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.status_lbl = QLabel(status_text)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #cbd5e1; font-size: 11px;")
        footer.addWidget(self.status_lbl, stretch=1)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setStyleSheet("background: #991b1b; color: #fecaca; border: 1px solid #ef4444;")
        self.stop_btn.clicked.connect(self._on_stop_clicked)
        footer.addWidget(self.stop_btn)

        self.dismiss_btn = QPushButton("Hide")
        self.dismiss_btn.clicked.connect(self.deleteLater)
        footer.addWidget(self.dismiss_btn)
        layout.addLayout(footer)

    def _on_stop_clicked(self):
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("Stopping...")
        self.status_lbl.setText("Stopping transfer...")
        try:
            from file_transfer import cancel_active_incoming_transfers
            cancel_active_incoming_transfers()
        except Exception:
            pass

    def update_progress(self, percent: int, status_text: str):
        val = max(0, min(100, int(percent)))
        self.progress_bar.setValue(val)
        self.pct_lbl.setText(f"{val}%")
        if status_text:
            self.status_lbl.setText(status_text)

    def mark_finished(self, success: bool, status_text: str):
        self.progress_bar.setValue(100 if success else self.progress_bar.value())
        self.pct_lbl.setText("100%" if success else "Stopped/Failed")
        self.pct_lbl.setStyleSheet(f"color: {'#4ade80' if success else '#f87171'}; font-weight: 700; font-size: 12px;")
        self._border_color = QColor("#10b981" if success else "#ef4444")
        if status_text:
            self.status_lbl.setText(status_text)
        if hasattr(self, "stop_btn") and self.stop_btn is not None:
            self.stop_btn.setVisible(False)
        self.dismiss_btn.setText("Dismiss")
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QBrush(QColor("#0f172a")))
        painter.setPen(QPen(self._border_color, 2))
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.drawRoundedRect(rect, 14, 14)
        painter.end()


class BubbleFrame(QFrame):
    """Dedicated circular floating bubble frame with pulsing status dot."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("BubbleFrame")
        self.setFixedSize(60, 60)
        self.border_color = "rgba(34, 211, 238, 0.95)"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignCenter)

        self.status_dot = StatusDot(self)
        self.status_dot.setFixedSize(26, 26)
        layout.addWidget(self.status_dot, alignment=Qt.AlignCenter)
        self.update_style()

    def set_border_color(self, color_str: str):
        self.border_color = color_str
        self.update_style()

    def update_style(self):
        self.setStyleSheet(f"""
            #BubbleFrame {{
                background-color: rgba(15, 23, 42, 0.94);
                border: 2.5px solid {self.border_color};
                border-radius: 30px;
            }}
        """)


class MainCardFrame(QFrame):
    """Solid opaque container for the assistant's expanded card mode."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CardFrame")
        self.setAttribute(Qt.WA_StyledBackground, True)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QBrush(QColor("#0f172a")))
        painter.setPen(QPen(QColor("#0284c7"), 2))
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.drawRoundedRect(rect, 16, 16)
        painter.end()


class SpeechAssistantOverlay(QWidget):
    """Transparent glassmorphic overlay supporting both expanded Card mode and collapsed Circular Bubble mode."""

    def __init__(self):
        super().__init__()
        self.signals = OverlaySignals()
        self.collapsed = False
        self.mic_active = True
        self.drag_position = QPoint()

        # Resizing fields
        self.resize_direction = 0
        self.drag_start_width = 0
        self.drag_start_height = 0
        self.drag_start_pos = None
        self.setMouseTracking(True)

        # Window settings
        self.setWindowFlags(
            Qt.Window |
            Qt.FramelessWindowHint |
            Qt.WindowStaysOnTopHint |
            Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground)

        self.init_ui()
        self.center_on_screen()

        # Connect signals
        self.signals.status_changed.connect(self.on_status_changed)
        self.signals.text_updated.connect(self.on_text_updated)
        self.signals.show_requested.connect(self.show_overlay)
        self.signals.hide_requested.connect(self.hide_overlay)
        self.signals.search_result_received.connect(self.on_search_result_received)
        self.signals.credential_prompt_requested.connect(self.show_credential_prompt)
        self.signals.credential_prompt_cleared.connect(self.clear_credential_prompt)
        self.signals.mtp_browser_requested.connect(self.show_mtp_browser)
        self.signals.wifi_share_requested.connect(self.show_wifi_share)
        self.signals.wifi_share_status_updated.connect(self.update_wifi_share_status)
        self.signals.wifi_share_cleared.connect(self.clear_wifi_share)
        self.signals.save_incoming_files_requested.connect(self.prompt_save_incoming_files)
        self.signals.pick_save_folder_requested.connect(self.prompt_pick_destination_folder)
        self.signals.pick_files_for_send_requested.connect(self.prompt_pick_file_or_folder)
        self.signals.incoming_transfer_prompt_requested.connect(self.show_incoming_transfer_prompt)
        self.signals.incoming_transfer_prompt_cleared.connect(self.clear_incoming_transfer_prompt)
        self.signals.transfer_progress_started.connect(self.show_transfer_progress)
        self.signals.transfer_progress_updated.connect(self.update_transfer_progress)
        self.signals.transfer_progress_finished.connect(self.finish_transfer_progress)

        # Start directly in Floating Circular Bubble Form by default on desktop
        self.pre_collapse_geometry = self.geometry()
        self.toggle_collapse(animated=False)
        # Note: self.show() is deferred until all speech/AI models are fully loaded

    def init_ui(self):
        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(4, 4, 4, 4)
        self.root_layout.setSpacing(0)

        # 1. Circular Bubble Frame (collapsed floating state)
        self.bubble_frame = BubbleFrame(self)
        self.bubble_frame.installEventFilter(self)
        self.bubble_frame.status_dot.installEventFilter(self)
        self.root_layout.addWidget(self.bubble_frame, alignment=Qt.AlignCenter)

        # 2. Expanded Card Frame
        self.card_frame = MainCardFrame(self)
        self.card_frame.setObjectName("CardFrame")
        self.card_frame.setAttribute(Qt.WA_StyledBackground, True)
        self.card_frame_expanded_style = """
            #CardFrame {
                background-color: #0f172a;
                border: 2px solid #0284c7;
                border-radius: 16px;
            }
            QLabel {
                color: #e2e8f0;
                font-family: 'Segoe UI', 'Inter', 'Outfit', sans-serif;
            }
            #TitleLabel {
                font-size: 11px;
                font-weight: bold;
                color: #22d3ee;
                letter-spacing: 1px;
            }
            #StatusText {
                font-size: 10px;
                color: #94a3b8;
                font-weight: bold;
            }
            #SystemText {
                font-size: 13px;
                color: #ffffff;
                font-weight: 500;
            }
            QPushButton {
                background-color: rgba(255, 255, 255, 0.05);
                border: 1px solid rgba(255, 255, 255, 0.1);
                border-radius: 8px;
                color: #f1f5f9;
                font-size: 11px;
                padding: 4px 8px;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 0.12);
                border-color: rgba(255, 255, 255, 0.2);
            }
            #CloseButton {
                background-color: transparent;
                border: none;
                color: #f43f5e;
                font-size: 14px;
                font-weight: bold;
                padding: 2px 6px;
            }
            #CloseButton:hover {
                background-color: rgba(244, 63, 94, 0.15);
                border-radius: 6px;
            }
            #BubbleButton {
                background-color: transparent;
                border: none;
                color: #a78bfa;
                font-size: 13px;
                font-weight: bold;
                padding: 2px 6px;
            }
            #BubbleButton:hover {
                background-color: rgba(167, 139, 250, 0.15);
                border-radius: 6px;
            }
        """
        self.card_frame.setStyleSheet(self.card_frame_expanded_style)

        self.card_layout = QVBoxLayout(self.card_frame)
        self.card_layout.setContentsMargins(14, 10, 14, 10)
        self.card_layout.setSpacing(8)

        # Header row
        self.header_layout = QHBoxLayout()
        self.header_layout.setSpacing(6)
        self.header_layout.setAlignment(Qt.AlignVCenter)

        self.status_dot = StatusDot(self)
        self.header_layout.addWidget(self.status_dot, alignment=Qt.AlignVCenter)

        self.status_text = QLabel("PASSIVE MODE", self)
        self.status_text.setObjectName("StatusText")
        self.status_text.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.header_layout.addWidget(self.status_text, alignment=Qt.AlignVCenter)

        self.header_layout.addStretch()

        self.bubble_btn = QPushButton("💬", self)
        self.bubble_btn.setObjectName("BubbleButton")
        self.bubble_btn.setToolTip("Collapse to Floating Bubble")
        self.bubble_btn.setCursor(Qt.PointingHandCursor)
        self.bubble_btn.clicked.connect(self.toggle_collapse)
        self.header_layout.addWidget(self.bubble_btn, alignment=Qt.AlignVCenter)

        self.close_btn = QPushButton("✕", self)
        self.close_btn.setObjectName("CloseButton")
        self.close_btn.setToolTip("Exit Assistant")
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.close_application)
        self.header_layout.addWidget(self.close_btn, alignment=Qt.AlignVCenter)

        self.card_layout.addLayout(self.header_layout)

        # Content area
        self.content_widget = QWidget(self.card_frame)
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(8)

        self.separator = QFrame(self.content_widget)
        self.separator.setFrameShape(QFrame.HLine)
        self.separator.setFrameShadow(QFrame.Sunken)
        self.separator.setStyleSheet("background-color: rgba(255, 255, 255, 0.08); max-height: 1px; border: none;")
        self.content_layout.addWidget(self.separator)

        # Scroll area
        self.scroll_area = QScrollArea(self.content_widget)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll_area.setStyleSheet("""
            QScrollArea {
                background: transparent;
                border: none;
            }
            QScrollBar:vertical {
                border: none;
                background: transparent;
                width: 6px;
                margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.20);
                min-height: 20px;
                border-radius: 3px;
            }
            QScrollBar::handle:vertical:hover {
                background: rgba(255, 255, 255, 0.35);
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                border: none;
                background: none;
                height: 0px;
            }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                background: none;
            }
        """)
        self.scroll_area.viewport().setStyleSheet("background: transparent;")

        self.scroll_content = QWidget(self.scroll_area)
        self.scroll_content.setStyleSheet("background: transparent;")

        self.scroll_layout = QVBoxLayout(self.scroll_content)
        self.scroll_layout.setContentsMargins(0, 0, 8, 0)
        self.scroll_layout.setSpacing(10)
        self.scroll_layout.setAlignment(Qt.AlignTop)

        self.system_label = QLabel("Welcome! Speech assistant output will show here.", self.scroll_content)
        self.system_label.setObjectName("SystemText")
        self.system_label.setWordWrap(True)
        self.system_label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.system_label.setTextFormat(Qt.RichText)
        self.system_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.scroll_layout.addWidget(self.system_label)

        self.scroll_area.setWidget(self.scroll_content)
        self.content_layout.addWidget(self.scroll_area)

        self.card_layout.addWidget(self.content_widget)

        self.card_frame.installEventFilter(self)
        self.status_dot.installEventFilter(self)
        self.root_layout.addWidget(self.card_frame)

        self.resize(380, 240)
        self.setMinimumSize(250, 150)
        self.setMaximumSize(1200, 900)

    def show_credential_prompt(self, device_id: str, device_name: str, on_submit, on_cancel):
        """Display an interactive credential prompt card in the overlay window."""
        if getattr(self, "collapsed", False):
            self.toggle_collapse(animated=True)
        self.show_overlay()

        self.clear_credential_prompt()
        self.current_cred_widget = CredentialPromptWidget(device_id, device_name, on_submit, on_cancel, self)
        self.scroll_layout.addWidget(self.current_cred_widget)
        QTimer.singleShot(80, self.scroll_to_bottom)
        QTimer.singleShot(120, lambda: self.current_cred_widget.input_field.setFocus() if hasattr(self, "current_cred_widget") and self.current_cred_widget else None)

    def clear_credential_prompt(self):
        """Remove active credential prompt card."""
        if hasattr(self, "current_cred_widget") and self.current_cred_widget:
            try:
                self.current_cred_widget.deleteLater()
            except Exception:
                pass
            self.current_cred_widget = None

    def show_mtp_browser(self, device_name: str = "Connected Device", file_to_send: object = None, on_done: object = None):
        """Launch the rich MTP Storage & USB File Sharing browser dialog only if device is connected."""
        from mtp_gui import MTPBackend, MTPStorageBrowserDialog
        from pathlib import Path
        storages = MTPBackend.get_storages(device_name)
        if not storages:
            if on_done:
                on_done({"success": False, "transferred": False})
            return

        if getattr(self, "collapsed", False):
            self.toggle_collapse(animated=True)
        self.show_overlay()

        file_obj = Path(file_to_send) if (file_to_send and Path(str(file_to_send)).exists()) else None
        dialog = MTPStorageBrowserDialog(device_name=device_name, file_to_send=file_obj, on_done=on_done, storages=storages, parent=self)
        dialog.exec()

    def prompt_pick_file_or_folder(self, is_folder: bool, on_done: object):
        """Open native OS file or directory picker dialog for sending."""
        from PySide6.QtWidgets import QFileDialog, QApplication
        try:
            app_inst = QApplication.instance()
            if app_inst is not None:
                app_inst.setQuitOnLastWindowClosed(False)
            start_dir = str(Path.home() / "Desktop" if (Path.home() / "Desktop").exists() else Path.home())
            QApplication.processEvents()
            # Pass parent=None so Vista Shell COM IFileDialog does not attach to a translucent Qt.Tool overlay HWND
            if is_folder:
                chosen = QFileDialog.getExistingDirectory(None, "Select Folder to Send", start_dir, QFileDialog.ShowDirsOnly)
            else:
                chosen, _ = QFileDialog.getOpenFileName(None, "Select File to Send", start_dir, "All Files (*.*)")
            if on_done:
                on_done(chosen if chosen else None)
        except Exception:
            if on_done:
                on_done(None)

    def prompt_pick_destination_folder(self, item_name: str, default_dir: str, on_done: object):
        """Prompt user BEFORE receiving chunks so incoming file streams straight to chosen drive with no temp copy."""
        from PySide6.QtWidgets import QFileDialog, QApplication
        try:
            app_inst = QApplication.instance()
            if app_inst is not None:
                app_inst.setQuitOnLastWindowClosed(False)
            if getattr(self, "collapsed", False):
                self.toggle_collapse(animated=False)
            self.show_overlay()
            self.raise_()
            QApplication.processEvents()
            start_dir = default_dir or str(Path.home() / "Downloads")
            chosen = QFileDialog.getExistingDirectory(
                None,
                f"Select Destination Folder for {item_name or 'Incoming File'}",
                start_dir,
                QFileDialog.ShowDirsOnly,
            )
            if on_done:
                on_done(chosen if chosen else None)
        except Exception:
            if on_done:
                on_done(None)

    def prompt_save_incoming_files(self, temp_file_paths: list, is_folder: bool, on_done: object):
        """Open native OS folder chooser dialog to save files/folder received from phone/remote device."""
        from PySide6.QtWidgets import QFileDialog, QApplication
        try:
            app_inst = QApplication.instance()
            if app_inst is not None:
                app_inst.setQuitOnLastWindowClosed(False)
            if getattr(self, "collapsed", False):
                self.toggle_collapse(animated=False)
            self.show_overlay()
            self.raise_()
            QApplication.processEvents()

            total_bytes = 0
            for tf in (temp_file_paths or []):
                tp = Path(tf)
                if tp.exists():
                    total_bytes += tp.stat().st_size if tp.is_file() else sum(
                        f.stat().st_size for f in tp.rglob("*") if f.is_file()
                    )

            from file_transfer.base import get_default_receive_directory, move_or_copy_staged_items
            default_dir = get_default_receive_directory(required_bytes=total_bytes)

            # Pass parent=None so nested Windows Shell COM pump never corrupts translucent frameless overlay heap
            target_dir = QFileDialog.getExistingDirectory(
                None,
                "Select Destination Folder to Save Received Files",
                str(default_dir),
                QFileDialog.ShowDirsOnly,
            )
            saved_paths = move_or_copy_staged_items(temp_file_paths or [], Path(target_dir)) if target_dir else []
            if on_done:
                on_done(saved_paths)
        except Exception:
            if on_done:
                on_done([])

    def show_incoming_transfer_prompt(self, transport: str, sender: str, item_name: str, size_str: str, on_decision: object):
        """Display Accept/Reject confirmation card in the assistant overlay."""
        if getattr(self, "collapsed", False):
            self.toggle_collapse(animated=True)
        self.show_overlay()
        self.raise_()
        self.activateWindow()
        self.clear_incoming_transfer_prompt()
        self.current_incoming_card = IncomingTransferCardWidget(
            transport, sender, item_name, size_str, on_decision, parent=self
        )
        self.scroll_layout.addWidget(self.current_incoming_card)
        QTimer.singleShot(80, self.scroll_to_bottom)

    def clear_incoming_transfer_prompt(self):
        card = getattr(self, "current_incoming_card", None)
        self.current_incoming_card = None
        if card is not None:
            try:
                card.hide()
                card.deleteLater()
            except Exception:
                pass

    def show_transfer_progress(self, title: str, status_text: str = "Starting..."):
        """Show live progress bar card for Bluetooth/Wi-Fi/USB file or folder transfer."""
        if getattr(self, "collapsed", False):
            self.toggle_collapse(animated=True)
        self.show_overlay()
        if hasattr(self, "current_progress_card") and self.current_progress_card:
            try:
                self.current_progress_card.deleteLater()
            except Exception:
                pass
            self.current_progress_card = None
        self.current_progress_card = TransferProgressCardWidget(title, status_text, parent=self)
        self.scroll_layout.addWidget(self.current_progress_card)
        QTimer.singleShot(60, self.scroll_to_bottom)

    def update_transfer_progress(self, percent: int, status_text: str = ""):
        if not hasattr(self, "current_progress_card") or not self.current_progress_card:
            self.show_transfer_progress("File Transfer", status_text or "Transferring...")
        if self.current_progress_card:
            try:
                self.current_progress_card.update_progress(percent, status_text)
            except Exception:
                pass

    def finish_transfer_progress(self, success: bool, status_text: str = ""):
        if hasattr(self, "current_progress_card") and self.current_progress_card:
            try:
                self.current_progress_card.mark_finished(success, status_text)
            except Exception:
                pass

    def show_wifi_share(self, url: str, file_path: object = None, qr_path: str = "", options: object = None):
        """Display an interactive Wi-Fi file sharing card with QR code in overlay."""
        if getattr(self, "collapsed", False):
            self.toggle_collapse(animated=True)
        self.show_overlay()

        self.clear_wifi_share()
        from pathlib import Path
        file_obj = Path(file_path) if (file_path and Path(str(file_path)).exists()) else None
        opts = dict(options) if isinstance(options, dict) else None
        self.current_wifi_widget = WifiShareCardWidget(url, file_obj, qr_path=qr_path, parent=self, options=opts)
        self.scroll_layout.addWidget(self.current_wifi_widget)
        QTimer.singleShot(80, self.scroll_to_bottom)

    def update_wifi_share_status(self, status_text: str, pct: int = 0):
        if hasattr(self, "current_wifi_widget") and self.current_wifi_widget:
            self.current_wifi_widget.update_status(status_text, pct)

    def clear_wifi_share(self):
        if hasattr(self, "current_wifi_widget") and self.current_wifi_widget:
            try:
                self.current_wifi_widget.deleteLater()
            except Exception:
                pass
            self.current_wifi_widget = None

    def center_on_screen(self):
        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry()
        x = geo.width() - self.width() - 20
        y = geo.height() - self.height() - 20
        self.move(x, y)

    def constrain_position_to_screen(self, pos: QPoint, size) -> QPoint:
        """Keep the overlay window completely within the primary screen boundaries."""
        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry()

        x = pos.x()
        y = pos.y()
        w = size.width()
        h = size.height()

        if x < geo.left():
            x = geo.left()
        elif x + w > geo.right():
            x = geo.right() - w

        if y < geo.top():
            y = geo.top()
        elif y + h > geo.bottom():
            y = geo.bottom() - h

        return QPoint(x, y)

    def toggle_collapse(self, animated: bool = True):
        """Toggle between expanded card and collapsed circular status bubble."""
        self.collapsed = not getattr(self, "collapsed", False)
        old_geo = self.geometry()

        if self.collapsed:
            self.pre_collapse_geometry = self.geometry()
            self.stop_all_card_playbacks()

            # Switch widget visibility
            self.card_frame.hide()
            self.bubble_frame.show()
            self.root_layout.setContentsMargins(4, 4, 4, 4)

            new_width, new_height = 68, 68
            new_x = old_geo.right() - new_width
            new_y = old_geo.bottom() - new_height
            target_geo = QRect(new_x, new_y, new_width, new_height)
            self.setToolTip("Jarvis Voice Assistant (Click to expand, drag to move)")
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.stop_all_card_playbacks()
            self.bubble_frame.hide()
            self.card_frame.show()
            self.root_layout.setContentsMargins(4, 4, 4, 4)

            if hasattr(self, "pre_collapse_geometry") and self.pre_collapse_geometry.width() > 100:
                target_w = self.pre_collapse_geometry.width()
                target_h = self.pre_collapse_geometry.height()
            else:
                target_w, target_h = 380, 240

            new_x = old_geo.right() - target_w
            new_y = old_geo.bottom() - target_h

            screen = QApplication.primaryScreen()
            geo = screen.availableGeometry()
            new_x = max(geo.left() + 10, min(new_x, geo.right() - target_w - 10))
            new_y = max(geo.top() + 10, min(new_y, geo.bottom() - target_h - 10))
            target_geo = QRect(new_x, new_y, target_w, target_h)

            self.setToolTip("")
            self.setCursor(Qt.ArrowCursor)
            self.restore_all_card_playbacks()

        if not animated:
            self.setGeometry(target_geo)
            if self.collapsed:
                self.setFixedSize(68, 68)
            else:
                self.setMinimumSize(250, 150)
                screen = QApplication.primaryScreen()
                geo = screen.availableGeometry()
                self.setMaximumSize(geo.width(), geo.height())
            return

        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)

        self.anim = QPropertyAnimation(self, b"geometry")
        self.anim.setDuration(240)
        self.anim.setStartValue(old_geo)
        self.anim.setEndValue(target_geo)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)

        def on_anim_finished():
            if self.collapsed:
                self.setFixedSize(68, 68)
            else:
                self.setMinimumSize(250, 150)
                screen = QApplication.primaryScreen()
                geo = screen.availableGeometry()
                self.setMaximumSize(geo.width(), geo.height())

        self.anim.finished.connect(on_anim_finished)
        self.anim.start()

    def close_application(self):
        self.hide_overlay()
        self.clear_history()
        self.signals.close_requested.emit()

    def show_overlay(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def hide_overlay(self):
        self.stop_all_card_playbacks()
        self.hide()

    def on_status_changed(self, status: str):
        self.status_dot.set_status(status)
        if hasattr(self, "bubble_frame") and hasattr(self.bubble_frame, "status_dot"):
            self.bubble_frame.status_dot.set_status(status)

        status_upper = status.upper()
        border_colors = {
            "LISTENING": "rgba(6, 182, 212, 0.95)",
            "THINKING": "rgba(245, 158, 11, 0.95)",
            "PROCESSING": "rgba(245, 158, 11, 0.95)",
            "SPEAKING": "rgba(16, 185, 129, 0.95)",
            "PAUSED": "rgba(244, 63, 94, 0.95)",
        }
        bc = border_colors.get(status_upper, "rgba(100, 116, 139, 0.6)")
        if hasattr(self, "bubble_frame"):
            self.bubble_frame.set_border_color(bc)

        if not getattr(self, "collapsed", False):
            if status_upper == "LISTENING":
                self.status_text.setText("LISTENING")
            elif status_upper in ["THINKING", "PROCESSING"]:
                self.status_text.setText("THINKING...")
            elif status_upper == "SPEAKING":
                self.status_text.setText("SPEAKING")
            elif status_upper == "PAUSED":
                self.status_text.setText("MUTED")
            elif status_upper == "IDLE":
                self.status_text.setText("IDLE")

    def on_text_updated(self, category: str, text: str):
        category = category.lower()
        if category == "system":
            self.show_overlay()
            self.stop_all_card_playbacks()

            # Hide the initial welcome label if active
            if hasattr(self, "system_label") and self.system_label.isVisible():
                self.system_label.hide()

            # Append a new self-contained response card to the layout history
            card = SearchResultCard(title="Assistant Response", summary=text, image_url="", video_url="")
            self.scroll_layout.addWidget(card)

            # If currently in bubble mode, expand to card so user can see response
            if getattr(self, "collapsed", False):
                self.toggle_collapse(animated=True)
            else:
                self.adjust_size_for_new_card()

    def on_search_result_received(self, data: dict):
        self.show_overlay()
        self.stop_all_card_playbacks()

        # Hide the initial welcome label if active
        if hasattr(self, "system_label") and self.system_label.isVisible():
            self.system_label.hide()

        title = data.get("title", "Search Result")
        summary = data.get("summary", "")
        image_url = data.get("image_url", "")
        video_url = data.get("video_url", "")

        # Append a new self-contained search result card to the layout history
        card = SearchResultCard(title=title, summary=summary, image_url=image_url, video_url=video_url)
        self.scroll_layout.addWidget(card)

        if getattr(self, "collapsed", False):
            self.toggle_collapse(animated=True)
        else:
            self.adjust_size_for_new_card()

    def adjust_size_for_new_card(self):
        """Expand window size smoothly up to comfortable scrollable limits without overflowing screen."""
        if getattr(self, "collapsed", False):
            return
        current_height = self.height()
        target_height = max(380, min(560, current_height + 150))

        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry()
        if target_height > geo.height() - 40:
            target_height = geo.height() - 40

        # Constrain y so window never overflows the bottom of screen
        if self.y() + target_height > geo.bottom() - 10:
            new_y = max(geo.top() + 10, geo.bottom() - target_height - 10)
            self.move(self.x(), new_y)

        self.resize(self.width(), target_height)

    def stop_all_card_playbacks(self):
        """Scan layout widgets and release resources/stop playback on all active cards."""
        for i in range(self.scroll_layout.count()):
            item = self.scroll_layout.itemAt(i)
            if item and item.widget():
                widget = item.widget()
                if isinstance(widget, SearchResultCard):
                    widget.stop_playback()

    def restore_all_card_playbacks(self):
        """Restore video playback widget and reload the URL for the latest card."""
        last_card = None
        for i in range(self.scroll_layout.count()):
            item = self.scroll_layout.itemAt(i)
            if item and item.widget():
                widget = item.widget()
                if isinstance(widget, SearchResultCard):
                    last_card = widget
        if last_card:
            last_card.restore_playback()

    def clear_history(self):
        """Clear all historical query widgets and restore overlay to initial welcome state."""
        self.stop_all_card_playbacks()
        
        # Delete card items
        while self.scroll_layout.count():
            item = self.scroll_layout.takeAt(0)
            if item and item.widget():
                widget = item.widget()
                widget.deleteLater()
                
        # Re-create welcome label
        self.system_label = QLabel("Welcome! Speech assistant output will show here.", self)
        self.system_label.setObjectName("SystemText")
        self.system_label.setWordWrap(True)
        self.system_label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.system_label.setTextFormat(Qt.RichText)
        self.system_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.scroll_layout.addWidget(self.system_label)
        
        self.resize(380, 240)

    # ---- Drag and Move / Resize Handlers ----
    def get_resize_direction(self, pos: QPoint) -> int:
        w = self.width()
        h = self.height()
        direction = 0  # NONE
        margin = 15  # Capture margin size
        
        if pos.x() <= margin:
            direction |= 1  # LEFT
        elif pos.x() >= w - margin:
            direction |= 2  # RIGHT
            
        if pos.y() <= margin:
            direction |= 4  # TOP
        elif pos.y() >= h - margin:
            direction |= 8  # BOTTOM
            
        return direction

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            if hasattr(self, "anim") and self.anim.state() == QPropertyAnimation.Running:
                self.anim.stop()

            # Click to restore from bubble mode
            if getattr(self, "collapsed", False):
                self.drag_start_global = event.globalPosition().toPoint()
                self.drag_start_window = self.pos()
                self.is_dragging_bubble = False
                event.accept()
                return

            pos = self.mapFromGlobal(event.globalPosition().toPoint())
            self.resize_direction = self.get_resize_direction(pos)
            if self.resize_direction != 0:
                self.drag_start_width = self.width()
                self.drag_start_height = self.height()
                self.drag_start_geometry = self.geometry()
                self.drag_start_pos = event.globalPosition().toPoint()
            else:
                self.drag_position = event.globalPosition().toPoint() - self.pos()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent):
        pos = self.mapFromGlobal(event.globalPosition().toPoint())
        
        if not event.buttons():
            dir_ = self.get_resize_direction(pos)
            if dir_ in [5, 10]:
                self.setCursor(Qt.SizeFDiagCursor)
            elif dir_ in [6, 9]:
                self.setCursor(Qt.SizeBDiagCursor)
            elif dir_ in [1, 2]:
                self.setCursor(Qt.SizeHorCursor)
            elif dir_ in [4, 8]:
                self.setCursor(Qt.SizeVerCursor)
            else:
                self.setCursor(Qt.PointingHandCursor)
            return

        if event.buttons() == Qt.LeftButton:
            if getattr(self, "collapsed", False):
                # Bubble drag-to-move
                if hasattr(self, "drag_start_global"):
                    delta = event.globalPosition().toPoint() - self.drag_start_global
                    if delta.manhattanLength() > 5:
                        self.is_dragging_bubble = True
                    if self.is_dragging_bubble:
                        new_pos = self.drag_start_window + delta
                        new_pos = self.constrain_position_to_screen(new_pos, self.size())
                        self.move(new_pos)
                event.accept()
                return

            if self.resize_direction != 0:
                # Edge dragging (resize)
                delta = event.globalPosition().toPoint() - self.drag_start_pos
                rect = QRect(self.drag_start_geometry)
                
                if self.resize_direction & 1:
                    new_w = max(250, self.drag_start_width - delta.x())
                    rect.setLeft(self.drag_start_geometry.right() - new_w + 1)
                elif self.resize_direction & 2:
                    new_w = max(250, self.drag_start_width + delta.x())
                    rect.setWidth(new_w)
                    
                if self.resize_direction & 4:
                    new_h = max(150, self.drag_start_height - delta.y())
                    rect.setTop(self.drag_start_geometry.bottom() - new_h + 1)
                elif self.resize_direction & 8:
                    new_h = max(150, self.drag_start_height + delta.y())
                    rect.setHeight(new_h)
                
                # Constrain rect to be fully on-screen
                screen = QApplication.primaryScreen()
                geo = screen.availableGeometry()
                if rect.left() < geo.left():
                    rect.setLeft(geo.left())
                if rect.right() > geo.right():
                    rect.setRight(geo.right())
                if rect.top() < geo.top():
                    rect.setTop(geo.top())
                if rect.bottom() > geo.bottom():
                    rect.setBottom(geo.bottom())
                    
                self.setGeometry(rect)
            else:
                # Body dragging (move)
                self.setCursor(Qt.ClosedHandCursor)
                target_pos = event.globalPosition().toPoint() - self.drag_position
                target_pos = self.constrain_position_to_screen(target_pos, self.size())
                self.move(target_pos)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if getattr(self, "collapsed", False):
            if getattr(self, "is_dragging_bubble", False):
                self.is_dragging_bubble = False
            else:
                self.toggle_collapse(animated=True)
            event.accept()
            return

        self.resize_direction = 0
        self.setCursor(Qt.PointingHandCursor)
        event.accept()

    def eventFilter(self, watched, event) -> bool:
        """Route mouse inputs on child frames to enabling dragging and resizing of the frameless window."""
        # 1. Bubble Frame mouse interactions (Click to expand, drag to move)
        bubble_dot = getattr(self.bubble_frame, "status_dot", None)
        if watched in (self.bubble_frame, bubble_dot):
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self.drag_start_global = event.globalPosition().toPoint()
                self.drag_start_window = self.pos()
                self.is_dragging_bubble = False
                return True
            elif event.type() == QEvent.MouseMove and event.buttons() == Qt.LeftButton:
                if hasattr(self, "drag_start_global"):
                    delta = event.globalPosition().toPoint() - self.drag_start_global
                    if delta.manhattanLength() > 4:
                        self.is_dragging_bubble = True
                    if self.is_dragging_bubble:
                        new_pos = self.drag_start_window + delta
                        new_pos = self.constrain_position_to_screen(new_pos, self.size())
                        self.move(new_pos)
                return True
            elif event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                if getattr(self, "is_dragging_bubble", False):
                    self.is_dragging_bubble = False
                else:
                    self.toggle_collapse(animated=True)
                return True
            return False

        # 2. Expanded Card Frame mouse interactions (Drag header, resize edges)
        if watched in (self.card_frame, self.status_dot):
            if event.type() in [QEvent.MouseMove, QEvent.MouseButtonPress, QEvent.MouseButtonRelease]:
                pos = self.mapFromGlobal(event.globalPosition().toPoint())
                dir_ = self.get_resize_direction(pos)

                if dir_ != 0 or self.resize_direction != 0:
                    if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                        self.mousePressEvent(event)
                        return True
                    elif event.type() == QEvent.MouseMove:
                        self.mouseMoveEvent(event)
                        return True
                    elif event.type() == QEvent.MouseButtonRelease:
                        self.mouseReleaseEvent(event)
                        return True
                else:
                    # Card Body Drag
                    if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                        self.drag_start_global = event.globalPosition().toPoint()
                        self.drag_start_window = self.pos()
                        self.is_dragging_card = True
                        self.drag_position = event.globalPosition().toPoint() - self.pos()
                        self.setCursor(Qt.ClosedHandCursor)
                        return True
                    elif event.type() == QEvent.MouseMove and getattr(self, "is_dragging_card", False):
                        target_pos = event.globalPosition().toPoint() - self.drag_position
                        target_pos = self.constrain_position_to_screen(target_pos, self.size())
                        self.move(target_pos)
                        return True
                    elif event.type() == QEvent.MouseButtonRelease and getattr(self, "is_dragging_card", False):
                        self.is_dragging_card = False
                        self.setCursor(Qt.PointingHandCursor)
                        return True
        return super().eventFilter(watched, event)

    def nativeEvent(self, eventType, message):
        """Wake USBDeviceMonitor instantaneously when Windows reports WM_DEVICECHANGE (0x0219)."""
        try:
            if eventType == b"windows_generic_MSG" or "windows" in str(eventType).lower():
                import ctypes
                class MSG(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", ctypes.c_void_p),
                        ("message", ctypes.c_uint),
                        ("wParam", ctypes.c_size_t),
                        ("lParam", ctypes.c_ssize_t),
                    ]
                msg = MSG.from_address(int(message))
                if msg.message == 0x0219 and msg.wParam in (0x8000, 0x0007):
                    from file_transfer import notify_usb_device_change
                    notify_usb_device_change()
        except Exception:
            pass
        return super().nativeEvent(eventType, message)
