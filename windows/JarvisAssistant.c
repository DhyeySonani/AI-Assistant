/*
 * JarvisAssistant.exe - Native Win32 Launcher, Sleep-Mode Supervisor & Alt+A Hotkey Manager
 *
 * Features:
 * - Single-instance supervisor managing interactive_speech_assistant.py
 * - Registers system-wide Alt + A hotkey (works anywhere in Windows) to force-restart assistant
 * - Keeps background CPU / network / audio running cleanly during display-off & Modern Standby
 *   via SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
 * - Re-arms awake state automatically on WM_POWERBROADCAST resume from sleep
 * - Uses Windows Job Objects (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) so no orphaned child remains
 */

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>
#include <stdlib.h>

#define HOTKEY_RESTART_ID 0x4A41
#define WM_JARVIS_RESTART (WM_APP + 101)
#define RESTART_EXIT_CODE 42
#define WINDOW_CLASS_NAME L"JarvisAssistantSupervisorWindowClass"
#define MUTEX_NAME        L"Local\\JarvisAssistantSupervisorMutex"

static HANDLE g_childProc = NULL;
static HANDLE g_jobObj    = NULL;
static HWND   g_hwnd      = NULL;
static DWORD  g_lastRestartTick = 0;
static WCHAR  g_rootDir[MAX_PATH] = {0};
static WCHAR  g_pyExe[MAX_PATH]   = {0};
static WCHAR  g_entryPy[MAX_PATH] = {0};
static WCHAR  g_standaloneExe[MAX_PATH] = {0};
static BOOL   g_useStandalone = FALSE;

static void SetSystemAwake(BOOL awake) {
    EXECUTION_STATE flags = awake
        ? (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
        : ES_CONTINUOUS;
    if (!SetThreadExecutionState(flags) && awake) {
        SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED);
    }
}

static BOOL FileExistsW(const WCHAR *path) {
    DWORD attr = GetFileAttributesW(path);
    return (attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY));
}

static void ResolveProjectPaths(void) {
    WCHAR exePath[MAX_PATH] = {0};
    GetModuleFileNameW(NULL, exePath, MAX_PATH);
    WCHAR *lastSlash = wcsrchr(exePath, L'\\');
    if (lastSlash) *lastSlash = L'\0';

    /* 1. Prefer PyInstaller standalone executable (zero Python installation required!) */
    const WCHAR *standaloneCandidates[] = {
        L"%ls\\JarvisAssistantEngine\\JarvisAssistantEngine.exe",
        L"%ls\\JarvisAssistantEngine.exe",
        L"%ls\\dist\\JarvisAssistantEngine\\JarvisAssistantEngine.exe",
        NULL
    };
    for (int i = 0; standaloneCandidates[i] != NULL; ++i) {
        _snwprintf(g_standaloneExe, MAX_PATH - 1, standaloneCandidates[i], exePath);
        if (FileExistsW(g_standaloneExe)) {
            wcsncpy(g_rootDir, exePath, MAX_PATH - 1);
            g_useStandalone = TRUE;
            return;
        }
    }

    /* 2. Source fallback: check <exeDir>\interactive_speech_assistant.py or parent directory <exeDir>\.. */
    _snwprintf(g_entryPy, MAX_PATH - 1, L"%ls\\interactive_speech_assistant.py", exePath);
    if (FileExistsW(g_entryPy)) {
        wcsncpy(g_rootDir, exePath, MAX_PATH - 1);
    } else {
        wcsncpy(g_rootDir, exePath, MAX_PATH - 1);
        WCHAR *pSlash = wcsrchr(g_rootDir, L'\\');
        if (pSlash) *pSlash = L'\0';
        _snwprintf(g_entryPy, MAX_PATH - 1, L"%ls\\interactive_speech_assistant.py", g_rootDir);
        _snwprintf(g_standaloneExe, MAX_PATH - 1, L"%ls\\dist\\JarvisAssistantEngine\\JarvisAssistantEngine.exe", g_rootDir);
        if (FileExistsW(g_standaloneExe)) {
            g_useStandalone = TRUE;
            return;
        }
    }

    /* Resolve pythonw.exe / python.exe cleanly */
    WCHAR envPy[MAX_PATH] = {0};
    if (GetEnvironmentVariableW(L"JARVIS_PYTHON", envPy, MAX_PATH) > 0 && FileExistsW(envPy)) {
        wcsncpy(g_pyExe, envPy, MAX_PATH - 1);
        return;
    }

    WCHAR venvPy[MAX_PATH] = {0};
    _snwprintf(venvPy, MAX_PATH - 1, L"%ls\\.venv\\Scripts\\pythonw.exe", g_rootDir);
    if (FileExistsW(venvPy)) {
        wcsncpy(g_pyExe, venvPy, MAX_PATH - 1);
        return;
    }

    const WCHAR *candidates[] = {
        L"C:\\Python313\\pythonw.exe",
        L"C:\\Python313\\python.exe",
        L"C:\\Python312\\pythonw.exe",
        L"C:\\Python311\\pythonw.exe",
        NULL
    };
    for (int i = 0; candidates[i] != NULL; ++i) {
        if (FileExistsW(candidates[i])) {
            wcsncpy(g_pyExe, candidates[i], MAX_PATH - 1);
            return;
        }
    }

    if (SearchPathW(NULL, L"pythonw.exe", NULL, MAX_PATH, g_pyExe, NULL) > 0) return;
    if (SearchPathW(NULL, L"python.exe", NULL, MAX_PATH, g_pyExe, NULL) > 0) return;
    wcsncpy(g_pyExe, L"pythonw.exe", MAX_PATH - 1);
}

static void EnsureJobObject(void) {
    if (g_jobObj) return;
    g_jobObj = CreateJobObjectW(NULL, NULL);
    if (!g_jobObj) return;
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION jeli;
    ZeroMemory(&jeli, sizeof(jeli));
    jeli.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    SetInformationJobObject(g_jobObj, JobObjectExtendedLimitInformation, &jeli, sizeof(jeli));
}

static void StopAssistantChild(void) {
    if (!g_childProc) return;
    TerminateProcess(g_childProc, RESTART_EXIT_CODE);
    WaitForSingleObject(g_childProc, 3000);
    CloseHandle(g_childProc);
    g_childProc = NULL;
}

static BOOL StartAssistantChild(void) {
    StopAssistantChild();
    SetEnvironmentVariableW(L"JARVIS_SUPERVISED", L"1");
    SetSystemAwake(TRUE);

    WCHAR cmdLine[MAX_PATH * 3] = {0};
    if (g_useStandalone) {
        _snwprintf(cmdLine, (MAX_PATH * 3) - 1, L"\"%ls\"", g_standaloneExe);
    } else {
        _snwprintf(cmdLine, (MAX_PATH * 3) - 1, L"\"%ls\" \"%ls\"", g_pyExe, g_entryPy);
    }

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESHOWWINDOW;
    si.wShowWindow = SW_HIDE;

    BOOL ok = CreateProcessW(
        NULL,
        cmdLine,
        NULL,
        NULL,
        FALSE,
        CREATE_NO_WINDOW,
        NULL,
        g_rootDir,
        &si,
        &pi
    );
    if (!ok) return FALSE;

    if (g_jobObj) {
        AssignProcessToJobObject(g_jobObj, pi.hProcess);
    }
    CloseHandle(pi.hThread);
    g_childProc = pi.hProcess;
    g_lastRestartTick = GetTickCount();
    return TRUE;
}

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    switch (msg) {
        case WM_HOTKEY:
            if (wParam == HOTKEY_RESTART_ID) {
                /* Alt + A pressed anywhere -> clean instant restart */
                StartAssistantChild();
            }
            return 0;

        case WM_JARVIS_RESTART:
            StartAssistantChild();
            return 0;

        case WM_POWERBROADCAST:
            /* Re-arm awake state immediately when OS wakes/resumes standby */
            SetSystemAwake(TRUE);
            if (wParam == PBT_APMRESUMEAUTOMATIC || wParam == PBT_APMRESUMESUSPEND) {
                if (g_childProc && WaitForSingleObject(g_childProc, 0) == WAIT_OBJECT_0) {
                    StartAssistantChild();
                }
            }
            return TRUE;

        case WM_QUERYENDSESSION:
            return TRUE;

        case WM_ENDSESSION:
            if (wParam) {
                StopAssistantChild();
                PostQuitMessage(0);
            }
            return 0;

        case WM_DESTROY:
            StopAssistantChild();
            PostQuitMessage(0);
            return 0;

        default:
            return DefWindowProcW(hwnd, msg, wParam, lParam);
    }
}

int WINAPI wWinMain(HINSTANCE hInstance, HINSTANCE hPrevInstance, PWSTR pCmdLine, int nCmdShow) {
    (void)hPrevInstance;
    (void)nCmdShow;

    BOOL wantRestart = (pCmdLine && wcsstr(pCmdLine, L"--restart") != NULL);
    HANDLE hMutex = CreateMutexW(NULL, TRUE, MUTEX_NAME);
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        HWND existing = FindWindowW(WINDOW_CLASS_NAME, NULL);
        if (wantRestart && existing) {
            PostMessageW(existing, WM_JARVIS_RESTART, 0, 0);
        }
        if (hMutex) CloseHandle(hMutex);
        return 0;
    }

    ResolveProjectPaths();
    if (!g_useStandalone && !FileExistsW(g_entryPy)) {
        MessageBoxW(NULL, L"Could not locate JarvisAssistantEngine.exe or interactive_speech_assistant.py.", L"Jarvis Assistant", MB_ICONERROR | MB_OK);
        if (hMutex) CloseHandle(hMutex);
        return 1;
    }

    WNDCLASSEXW wc;
    ZeroMemory(&wc, sizeof(wc));
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = hInstance;
    wc.lpszClassName = WINDOW_CLASS_NAME;
    RegisterClassExW(&wc);

    g_hwnd = CreateWindowExW(
        0, WINDOW_CLASS_NAME, L"Jarvis Assistant Supervisor",
        WS_OVERLAPPED, 0, 0, 0, 0,
        NULL, NULL, hInstance, NULL
    );

    RegisterHotKey(g_hwnd, HOTKEY_RESTART_ID, MOD_ALT | MOD_NOREPEAT, 'A');
    EnsureJobObject();
    SetSystemAwake(TRUE);

    if (!StartAssistantChild()) {
        UnregisterHotKey(g_hwnd, HOTKEY_RESTART_ID);
        if (hMutex) CloseHandle(hMutex);
        return 1;
    }

    MSG msg;
    BOOL running = TRUE;
    while (running) {
        DWORD waitCount = g_childProc ? 1 : 0;
        DWORD res = MsgWaitForMultipleObjects(waitCount, &g_childProc, FALSE, INFINITE, QS_ALLINPUT);

        if (waitCount == 1 && res == WAIT_OBJECT_0) {
            DWORD exitCode = 0;
            GetExitCodeProcess(g_childProc, &exitCode);
            CloseHandle(g_childProc);
            g_childProc = NULL;

            if (exitCode == 0) {
                running = FALSE;
                break;
            }
            DWORD elapsed = GetTickCount() - g_lastRestartTick;
            Sleep((exitCode == RESTART_EXIT_CODE || elapsed > 5000) ? 400 : 2000);
            StartAssistantChild();
            continue;
        }

        while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
            if (msg.message == WM_QUIT) {
                running = FALSE;
                break;
            }
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }

    StopAssistantChild();
    UnregisterHotKey(g_hwnd, HOTKEY_RESTART_ID);
    SetSystemAwake(FALSE);
    if (g_jobObj) CloseHandle(g_jobObj);
    if (hMutex) CloseHandle(hMutex);
    return 0;
}
