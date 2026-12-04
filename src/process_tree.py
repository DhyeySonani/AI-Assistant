"""
Process Tree Guardian.
Provides cross-platform automated child process lifecycle management.
Ensures that whenever the assistant process is terminated—whether by:
- Voice command (clean exit)
- Terminal (Ctrl+C, closing the terminal window, SIGINT, SIGTERM)
- Windows Task Manager (End Task, taskkill /F)
- Sudden crash or exception
ALL child processes, background workers, and helper daemons (such as adb.exe)
are automatically and instantaneously terminated without leaving orphan processes.
"""

import atexit
import os
import signal
import sys
from typing import Optional

_WIN_JOB_HANDLE = None
_CLEANUP_DONE = False


def _setup_windows_job_object() -> bool:
    """Assign the current process to a Windows Job Object configured with
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000).

    When a process is assigned to this job object, the Windows kernel guarantees
    that all child processes are killed immediately when the parent process
    terminates—even if killed forcefully via Task Manager (TerminateProcess).
    """
    global _WIN_JOB_HANDLE
    if sys.platform != "win32":
        return False

    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32

        # Setup ctypes function signatures for 64-bit safety
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return False

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryLimit", ctypes.c_size_t),
                ("PeakJobMemoryLimit", ctypes.c_size_t),
            ]

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

        set_ok = kernel32.SetInformationJobObject(
            job,
            9,  # JobObjectExtendedLimitInformation
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not set_ok:
            return False

        assign_ok = kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())
        if assign_ok:
            _WIN_JOB_HANDLE = job
            return True
    except Exception:
        pass
    return False


def kill_all_child_processes() -> None:
    """Terminate every spawned child process and kill any background ADB daemons."""
    global _CLEANUP_DONE
    if _CLEANUP_DONE:
        return
    _CLEANUP_DONE = True

    # 1. Kill background ADB server immediately
    try:
        from device_manager.transports.usb_transport import kill_adb_server
        kill_adb_server()
    except Exception:
        pass

    # 2. Terminate all child processes via psutil
    try:
        import psutil
        current = psutil.Process()
        children = current.children(recursive=True)
        if children:
            for child in children:
                try:
                    child.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            gone, alive = psutil.wait_procs(children, timeout=1.2)
            for p in alive:
                try:
                    p.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
    except Exception:
        pass


def _signal_handler(signum, frame):
    """Handle termination signals from terminal, Ctrl+C, or OS."""
    kill_all_child_processes()
    sys.exit(0)


def prioritize_python_process() -> dict:
    """Elevate Python CPU, disk I/O, and memory working-set priority without requiring Admin."""
    result = {"cpu_priority": None, "io_priority": None, "working_set_boosted": False}
    try:
        import psutil
        proc = psutil.Process(os.getpid())
        if sys.platform == "win32":
            for level in (psutil.HIGH_PRIORITY_CLASS, psutil.ABOVE_NORMAL_PRIORITY_CLASS):
                try:
                    proc.nice(level)
                    result["cpu_priority"] = level
                    break
                except Exception:
                    continue
            for io_level in (getattr(psutil, "IOPRIO_HIGH", 3), getattr(psutil, "IOPRIO_NORMAL", 2)):
                try:
                    proc.ionice(io_level)
                    result["io_priority"] = io_level
                    break
                except Exception:
                    continue
        else:
            try:
                proc.nice(max(-10, proc.nice() - 5))
                result["cpu_priority"] = proc.nice()
            except Exception:
                pass
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            h_proc = k32.GetCurrentProcess()

            if result["cpu_priority"] is None:
                k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                k32.SetPriorityClass.restype = wintypes.BOOL
                for cls in (0x00000080, 0x00008000):  # HIGH / ABOVE_NORMAL
                    if k32.SetPriorityClass(h_proc, cls):
                        result["cpu_priority"] = cls
                        break

            # Elastic working-set sizing so Windows does not prematurely page out Python buffers
            total_ram = 8 * 1024 * 1024 * 1024
            try:
                import psutil
                total_ram = int(psutil.virtual_memory().total)
            except Exception:
                pass
            min_ws = 64 * 1024 * 1024
            max_ws = max(512 * 1024 * 1024, min(8 * 1024 * 1024 * 1024, int(total_ram * 0.80)))
            k32.SetProcessWorkingSetSizeEx.argtypes = [wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD]
            k32.SetProcessWorkingSetSizeEx.restype = wintypes.BOOL
            if k32.SetProcessWorkingSetSizeEx(h_proc, min_ws, max_ws, 0):
                result["working_set_boosted"] = True
        except Exception:
            pass

    return result


def yield_startup_to_foreground() -> bool:
    """Give CPU priority to Foreground apps/UI first, running Jarvis background startup at recessed CPU."""
    try:
        import psutil
        proc = psutil.Process(os.getpid())
        if sys.platform == "win32":
            below = getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
            proc.nice(below)
            return True
        proc.nice(max(0, min(10, proc.nice() + 5)))
        return True
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.GetCurrentThread.restype = wintypes.HANDLE
            k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
            k32.SetThreadPriority.restype = wintypes.BOOL
            return bool(k32.SetThreadPriority(k32.GetCurrentThread(), -1))
        except Exception:
            pass
    return False


def init_process_tree_guardian() -> None:
    """Initialize process tree protection with Foreground-first / recessed Jarvis startup priority."""
    yield_startup_to_foreground()
    # 1. Windows kernel Job Object (handles Task Manager kills automatically)
    if sys.platform == "win32":
        _setup_windows_job_object()

    # 2. Python atexit hook (handles normal exits, voice exit commands, unhandled exceptions)
    atexit.register(kill_all_child_processes)

    # 3. OS Signal handlers (handles terminal closures, Ctrl+C, kill commands)
    try:
        signal.signal(signal.SIGINT, _signal_handler)
        signal.signal(signal.SIGTERM, _signal_handler)
        if hasattr(signal, "SIGBREAK"):  # Windows Ctrl+Break / Console window close
            signal.signal(signal.SIGBREAK, _signal_handler)
        if hasattr(signal, "SIGHUP"):  # Unix terminal disconnect
            signal.signal(signal.SIGHUP, _signal_handler)
    except Exception:
        pass

