/* Disposable stand-in for a CLI process, used only by the close tests.
 * The test harness compiles it as .../bin/claude or .../bin/codex so the
 * closer sees a matching process name. It runs the given command as a child,
 * then waits for a signal. It is never a real assistant session. */
#include <sys/wait.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc > 1) {
        pid_t p = fork();
        if (p == 0) {
            execvp(argv[1], argv + 1);
            _exit(127);
        }
        int st;
        waitpid(p, &st, 0);
    }
    for (;;) pause();
}
