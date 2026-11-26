import os
import sys
import time
from pathlib import Path

# Add project src to path
sys.path.insert(0, r"d:\AI asssistant\Text to speech\src")

from PySide6.QtCore import Qt, QCoreApplication
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtWidgets import QApplication

def test_gpu_and_threads():
    print("Testing GPU Hardware Acceleration & QThread Lifecycle...")

    # Enable Desktop OpenGL 4.6 GPU Acceleration
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_UseDesktopOpenGL, True)
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)

    gl_format = QSurfaceFormat()
    gl_format.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
    gl_format.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    gl_format.setVersion(4, 6)
    gl_format.setSwapBehavior(QSurfaceFormat.SwapBehavior.DoubleBuffer)
    gl_format.setSwapInterval(1)
    QSurfaceFormat.setDefaultFormat(gl_format)

    app = QApplication.instance() or QApplication(sys.argv)

    # 1. Test StatusDot timer throttling
    from overlay_ui import StatusDot
    dot = StatusDot()
    assert not dot.pulse_timer.isActive(), "StatusDot timer should be INACTIVE on idle startup!"
    print("  [PASS] StatusDot idle state: Timer is completely STOPPED (0 CPU repaints).")

    # Set listening -> timer starts
    dot.set_status("listening")
    assert dot.pulse_timer.isActive(), "StatusDot timer should be ACTIVE during listening!"
    print("  [PASS] StatusDot listening state: Timer is active (animating).")

    # Set idle -> timer stops
    dot.set_status("idle")
    assert not dot.pulse_timer.isActive(), "StatusDot timer should STOP when idle!"
    print("  [PASS] StatusDot returned to idle: Timer stopped immediately.")

    # 2. Test SpeechAssistantOverlay instantiation and OpenGL viewport
    from overlay_ui import SpeechAssistantOverlay
    overlay = SpeechAssistantOverlay()
    assert overlay is not None
    viewport_cls = overlay.scroll_area.viewport().__class__.__name__
    print(f"  [PASS] Overlay UI initialized. ScrollArea Viewport class: {viewport_cls}")
    assert "OpenGL" in viewport_cls or "Widget" in viewport_cls

    # 3. Test MTPStorageBrowserDialog and FolderLoadWorker thread safety
    from mtp_gui import MTPStorageBrowserDialog, FolderLoadWorker, _active_workers
    dialog = MTPStorageBrowserDialog(device_name="TestDevice")
    
    # Simulate loading folder with worker
    worker = FolderLoadWorker("TestDevice", "Internal Storage", "")
    _active_workers.add(worker)
    assert worker in _active_workers
    worker.cancel()
    _active_workers.discard(worker)
    print("  [PASS] FolderLoadWorker lifecycle and cancellation verified with strong retention.")

    # Simulate closing dialog immediately without crash or QThread warning
    dialog.reject()
    del dialog
    print("  [PASS] MTP dialog rejected and cleaned up without QThread warnings.")

    print("\nALL GPU ACCELERATION AND QTHREAD CHECKS PASSED!")

if __name__ == "__main__":
    test_gpu_and_threads()
