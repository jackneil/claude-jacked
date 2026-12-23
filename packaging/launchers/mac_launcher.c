/* Minimal macOS app/CLI launcher for Jacked.app.
 * Resolves the real executable inside Jacked.app/Contents/MacOS/ so invocation
 * either by double-click (Jacked) or CLI symlink (jacked) execs
 * ../Resources/runtime/bin/python3 -I -m jacked ...
 */
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char raw_exe[PATH_MAX];
    uint32_t size = sizeof(raw_exe);
    if (_NSGetExecutablePath(raw_exe, &size) != 0) {
        fprintf(stderr, "jacked: executable path too long\n");
        return 127;
    }
    char real_exe[PATH_MAX];
    if (!realpath(raw_exe, real_exe)) {
        perror("jacked: realpath");
        return 127;
    }

    char *macos_dir = dirname(real_exe);
    char contents_copy[PATH_MAX];
    snprintf(contents_copy, sizeof(contents_copy), "%s", macos_dir);
    char *contents_dir = dirname(contents_copy);

    char python_path[PATH_MAX];
    int n = snprintf(
        python_path,
        sizeof(python_path),
        "%s/Resources/runtime/bin/python3",
        contents_dir
    );
    if (n <= 0 || (size_t)n >= sizeof(python_path)) {
        fprintf(stderr, "jacked: runtime path overflow\n");
        return 127;
    }

    int filtered = 0;
    for (int i = 1; i < argc; i++) {
        if (strncmp(argv[i], "-psn_", 5) != 0) filtered++;
    }

    const char *base = argv[0] ? strrchr(argv[0], '/') : NULL;
    base = base ? base + 1 : (argv[0] ? argv[0] : "");
    int extra = (filtered == 0 && strcmp(base, "Jacked") == 0) ? 1 : 0;
    char **child_argv = calloc((size_t)(filtered + extra + 6), sizeof(char *));
    if (!child_argv) return 127;

    int idx = 0;
    child_argv[idx++] = python_path;
    child_argv[idx++] = "-I";
    /* -B: never write bytecode. A file written into the app breaks the seal
     * of its signature, and -I already ignores PYTHONDONTWRITEBYTECODE. */
    child_argv[idx++] = "-B";
    child_argv[idx++] = "-m";
    child_argv[idx++] = "jacked";
    if (extra) {
        child_argv[idx++] = "_app_launch";
    } else {
        for (int i = 1; i < argc; i++) {
            if (strncmp(argv[i], "-psn_", 5) != 0) {
                child_argv[idx++] = argv[i];
            }
        }
    }
    child_argv[idx] = NULL;

    execv(python_path, child_argv);
    perror("jacked: execv");
    return 127;
}
