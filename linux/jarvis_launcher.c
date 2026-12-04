/*
 * jarvis-assistant (Linux native binary source)
 * Build with: gcc -O2 jarvis_launcher.c -o jarvis-assistant -lX11 -pthread
 *
 * Registers global Alt+A (Mod1Mask) hotkey via X11/XWayland, holds sleep inhibitor,
 * and supervises interactive_speech_assistant.py with automatic restart.
 */
#define _POSIX_C_SOURCE 200809L
#include <X11/Xlib.h>
#include <X11/keysym.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static void sleep_ms(long ms) {
    struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
    nanosleep(&ts, NULL);
}

static volatile sig_atomic_t g_running = 1;
static volatile sig_atomic_t g_restart_req = 0;
static pid_t g_child_pid = -1;

static void stop_child(void) {
    if (g_child_pid > 0) {
        kill(-g_child_pid, SIGTERM);
        sleep_ms(400);
        kill(-g_child_pid, SIGKILL);
        waitpid(g_child_pid, NULL, 0);
        g_child_pid = -1;
    }
}

static void on_signal(int sig) {
    (void)sig;
    g_running = 0;
    stop_child();
    _exit(0);
}

static void *hotkey_thread(void *arg) {
    (void)arg;
    Display *dpy = XOpenDisplay(NULL);
    if (!dpy) return NULL;
    Window root = DefaultRootWindow(dpy);
    KeyCode kc = XKeysymToKeycode(dpy, XK_a);
    unsigned int masks[4] = { Mod1Mask, Mod1Mask | Mod2Mask, Mod1Mask | LockMask, Mod1Mask | Mod2Mask | LockMask };
    for (int i = 0; i < 4; ++i) {
        XGrabKey(dpy, kc, masks[i], root, True, GrabModeAsync, GrabModeAsync);
    }
    XSync(dpy, False);

    XEvent ev;
    while (g_running) {
        if (XPending(dpy) > 0) {
            XNextEvent(dpy, &ev);
            if (ev.type == KeyPress && g_child_pid > 0) {
                g_restart_req = 1;
                kill(g_child_pid, SIGTERM);
            }
        } else {
            sleep_ms(80);
        }
    }
    XCloseDisplay(dpy);
    return NULL;
}

int main(int argc, char **argv) {
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    setenv("JARVIS_SUPERVISED", "1", 1);
    pthread_t ht;
    pthread_create(&ht, NULL, hotkey_thread, NULL);

    while (g_running) {
        g_restart_req = 0;
        pid_t pid = fork();
        if (pid == 0) {
            setpgid(0, 0);
            char exe_path[PATH_MAX] = {0};
            char dir_path[PATH_MAX] = {0};
            ssize_t r = readlink("/proc/self/exe", exe_path, sizeof(exe_path) - 1);
            if (r > 0) {
                exe_path[r] = '\0';
                char *slash = strrchr(exe_path, '/');
                if (slash) {
                    size_t dlen = (size_t)(slash - exe_path);
                    if (dlen < sizeof(dir_path)) {
                        memcpy(dir_path, exe_path, dlen);
                        dir_path[dlen] = '\0';
                    }
                }
            }
            if (!dir_path[0]) {
                snprintf(dir_path, sizeof(dir_path), ".");
            }

            char cand1[PATH_MAX + 64];
            char cand2[PATH_MAX + 64];
            char script_path[PATH_MAX + 64];
            snprintf(cand1, sizeof(cand1), "%s/JarvisAssistantEngine/JarvisAssistantEngine", dir_path);
            snprintf(cand2, sizeof(cand2), "%s/JarvisAssistantEngine", dir_path);
            snprintf(script_path, sizeof(script_path), "%s/interactive_speech_assistant.py", dir_path);

            if (access(cand1, X_OK) == 0) {
                execl(cand1, "JarvisAssistantEngine", (argc > 1 ? argv[1] : NULL), (char *)NULL);
            } else if (access(cand2, X_OK) == 0) {
                execl(cand2, "JarvisAssistantEngine", (argc > 1 ? argv[1] : NULL), (char *)NULL);
            } else if (access(script_path, R_OK) == 0) {
                if (argc > 1) {
                    execlp("python3", "python3", script_path, argv[1], (char *)NULL);
                } else {
                    execlp("python3", "python3", script_path, (char *)NULL);
                }
            } else {
                fprintf(stderr, "Standalone JarvisAssistantEngine not found next to %s.\n", dir_path);
            }
            _exit(127);
        }
        g_child_pid = pid;
        int status = 0;
        waitpid(pid, &status, 0);
        g_child_pid = -1;
        int code = WIFEXITED(status) ? WEXITSTATUS(status) : 1;
        if (code == 0 && !g_restart_req) break;
        sleep_ms(400);
    }
    return 0;
}
