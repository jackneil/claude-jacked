/* Thin native Windows launcher resolving ..\current.txt to ..\versions\<ver>\runtime\python[w].exe.
 * Zero external dependencies; compiles cleanly with MSVC cl.exe /O2 /W4 /WX:
 *   cl.exe /O2 /W4 /WX /Fe:jacked.exe win_launcher.c /link shell32.lib
 *   cl.exe /O2 /W4 /WX /DJACKED_GUI /Fe:jackedw.exe win_launcher.c /link /SUBSYSTEM:WINDOWS shell32.lib
 */
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

static int is_valid_version_char(wchar_t c) {
    return (c >= L'0' && c <= L'9') || (c >= L'A' && c <= L'Z') ||
           (c >= L'a' && c <= L'z') || c == L'.' || c == L'_' ||
           c == L'+' || c == L'-';
}

static int is_alnum_ascii(wchar_t c) {
    return (c >= L'0' && c <= L'9') || (c >= L'A' && c <= L'Z') || (c >= L'a' && c <= L'z');
}

static int validate_version_token(const wchar_t *v) {
    size_t n = wcslen(v);
    if (n == 0 || n > 64) return 0;
    if (!is_alnum_ascii(v[0])) return 0;
    for (size_t i = 0; i < n; i++) {
        if (!is_valid_version_char(v[i])) return 0;
        if (i + 1 < n && v[i] == L'.' && v[i + 1] == L'.') return 0;
    }
    return 1;
}

static int path_is_safe_file(const wchar_t *path) {
    DWORD attrs = GetFileAttributesW(path);
    if (attrs == INVALID_FILE_ATTRIBUTES) return 0;
    if (attrs & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)) return 0;
    return 1;
}

#ifndef JACKED_GUI
static BOOL WINAPI ignore_ctrl_c(DWORD ctrl_type) {
    return (ctrl_type == CTRL_C_EVENT || ctrl_type == CTRL_BREAK_EVENT) ? TRUE : FALSE;
}
#endif

static int dir_is_safe(const wchar_t *path) {
    DWORD attrs = GetFileAttributesW(path);
    if (attrs == INVALID_FILE_ATTRIBUTES) return 0;
    if (!(attrs & FILE_ATTRIBUTE_DIRECTORY)) return 0;
    if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) return 0;
    return 1;
}

static int read_current_version(const wchar_t *install_root, wchar_t *out, size_t cap) {
    wchar_t path[MAX_PATH];
    if (_snwprintf_s(path, MAX_PATH, _TRUNCATE, L"%ls\\current.txt", install_root) < 0) return 0;
    if (!path_is_safe_file(path)) return 0;
    HANDLE h = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE) return 0;
    char buf[128];
    DWORD read_bytes = 0;
    BOOL ok = ReadFile(h, buf, sizeof(buf) - 1, &read_bytes, NULL);
    CloseHandle(h);
    if (!ok || read_bytes == 0) return 0;
    buf[read_bytes] = '\0';
    while (read_bytes > 0 && (buf[read_bytes - 1] == '\n' || buf[read_bytes - 1] == '\r' ||
                              buf[read_bytes - 1] == ' ' || buf[read_bytes - 1] == '\t')) {
        buf[--read_bytes] = '\0';
    }
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, buf, -1, out, (int)cap) <= 0) return 0;
    return validate_version_token(out);
}

static int append_quoted_arg(wchar_t *dst, size_t cap, size_t *pos, const wchar_t *arg) {
    int need_quotes = (*arg == L'\0');
    for (const wchar_t *p = arg; *p; p++) {
        if (*p == L' ' || *p == L'\t' || *p == L'"') {
            need_quotes = 1;
            break;
        }
    }
    if (*pos > 0) {
        if (*pos + 1 >= cap) return 0;
        dst[(*pos)++] = L' ';
    }
    if (!need_quotes) {
        size_t len = wcslen(arg);
        if (*pos + len >= cap) return 0;
        wmemcpy(dst + *pos, arg, len);
        *pos += len;
        dst[*pos] = L'\0';
        return 1;
    }
    if (*pos + 1 >= cap) return 0;
    dst[(*pos)++] = L'"';
    for (const wchar_t *p = arg; *p; p++) {
        size_t backslashes = 0;
        while (*p == L'\\') {
            backslashes++;
            p++;
        }
        if (*p == L'\0') {
            for (size_t i = 0; i < backslashes * 2; i++) {
                if (*pos + 1 >= cap) return 0;
                dst[(*pos)++] = L'\\';
            }
            break;
        } else if (*p == L'"') {
            for (size_t i = 0; i < backslashes * 2 + 1; i++) {
                if (*pos + 1 >= cap) return 0;
                dst[(*pos)++] = L'\\';
            }
            if (*pos + 1 >= cap) return 0;
            dst[(*pos)++] = L'"';
        } else {
            for (size_t i = 0; i < backslashes; i++) {
                if (*pos + 1 >= cap) return 0;
                dst[(*pos)++] = L'\\';
            }
            if (*pos + 1 >= cap) return 0;
            dst[(*pos)++] = *p;
        }
    }
    if (*pos + 1 >= cap) return 0;
    dst[(*pos)++] = L'"';
    dst[*pos] = L'\0';
    return 1;
}

static int run_launcher(int argc, wchar_t **argv) {
    wchar_t exe_path[MAX_PATH];
    DWORD len = GetModuleFileNameW(NULL, exe_path, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) return 127;

    wchar_t *sep = wcsrchr(exe_path, L'\\');
    if (!sep) return 127;
    *sep = L'\0'; /* bin dir */
    sep = wcsrchr(exe_path, L'\\');
    if (!sep) return 127;
    *sep = L'\0'; /* install root */

    wchar_t version[68];
    if (!read_current_version(exe_path, version, 68)) {
        fwprintf(stderr, L"jacked: valid current.txt not found in %ls\n", exe_path);
        return 127;
    }

    wchar_t check_dir[MAX_PATH];
    if (_snwprintf_s(check_dir, MAX_PATH, _TRUNCATE, L"%ls\\versions", exe_path) < 0 || !dir_is_safe(check_dir)) {
        fwprintf(stderr, L"jacked: unsafe or missing versions directory\n");
        return 127;
    }
    if (_snwprintf_s(check_dir, MAX_PATH, _TRUNCATE, L"%ls\\versions\\%ls", exe_path, version) < 0 || !dir_is_safe(check_dir)) {
        fwprintf(stderr, L"jacked: unsafe or missing version directory\n");
        return 127;
    }
    if (_snwprintf_s(check_dir, MAX_PATH, _TRUNCATE, L"%ls\\versions\\%ls\\runtime", exe_path, version) < 0 || !dir_is_safe(check_dir)) {
        fwprintf(stderr, L"jacked: unsafe or missing runtime directory\n");
        return 127;
    }

    wchar_t target[MAX_PATH];
    DWORD flags = 0;
#ifdef JACKED_GUI
    if (_snwprintf_s(target, MAX_PATH, _TRUNCATE, L"%ls\\versions\\%ls\\runtime\\pythonw.exe", exe_path, version) < 0) return 127;
    if (!path_is_safe_file(target)) {
        if (_snwprintf_s(target, MAX_PATH, _TRUNCATE, L"%ls\\versions\\%ls\\runtime\\python.exe", exe_path, version) < 0) return 127;
        flags |= CREATE_NO_WINDOW;
    }
#else
    if (_snwprintf_s(target, MAX_PATH, _TRUNCATE, L"%ls\\versions\\%ls\\runtime\\python.exe", exe_path, version) < 0) return 127;
#endif
    if (!path_is_safe_file(target)) {
        fwprintf(stderr, L"jacked: runtime python not found: %ls\n", target);
        return 127;
    }

    wchar_t cmd[32768];
    size_t pos = 0;
    cmd[0] = L'\0';
    if (!append_quoted_arg(cmd, 32768, &pos, target) ||
        !append_quoted_arg(cmd, 32768, &pos, L"-I") ||
        !append_quoted_arg(cmd, 32768, &pos, L"-m") ||
        !append_quoted_arg(cmd, 32768, &pos, L"jacked")) {
        return 127;
    }
#ifdef JACKED_GUI
    if (argc <= 1) {
        if (!append_quoted_arg(cmd, 32768, &pos, L"_app_launch")) return 127;
    } else {
        for (int i = 1; i < argc; i++) {
            if (!append_quoted_arg(cmd, 32768, &pos, argv[i])) return 127;
        }
    }
#else
    for (int i = 1; i < argc; i++) {
        if (!append_quoted_arg(cmd, 32768, &pos, argv[i])) return 127;
    }
#endif
    cmd[pos] = L'\0';

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);

    if (!CreateProcessW(target, cmd, NULL, NULL, TRUE, flags, NULL, NULL, &si, &pi)) {
        return 127;
    }
#ifdef JACKED_GUI
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
#else
    SetConsoleCtrlHandler(ignore_ctrl_c, TRUE);
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD exit_code = 1;
    GetExitCodeProcess(pi.hProcess, &exit_code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int)exit_code;
#endif
}

#ifdef JACKED_GUI
int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE hPrev, PWSTR lpCmdLine, int nShow) {
    (void)hInst; (void)hPrev; (void)lpCmdLine; (void)nShow;
    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) return 127;
    int rc = run_launcher(argc, argv);
    LocalFree(argv);
    return rc;
}
#else
int wmain(int argc, wchar_t **argv) {
    return run_launcher(argc, argv);
}
#endif
