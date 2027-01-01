"""Functions used to generate source files during build time"""


def make_proxying_legacy(target, source, env):
    """
    Emscripten's synchronous proxied calls (every GL call with a result, from another thread) wait on a flag in a struct
    on the caller's stack, but `emscripten_wait_for_call_v()` returns from any wake-up without checking the flag. The main
    thread sets the flag, then wakes the caller: if the caller had already seen the flag and is waiting for its next call,
    with the struct at the same address, that late wake-up ends the new wait before the call has run. The main thread then
    executes whatever the stack holds by then. This makes a copy which waits for the flag.
    """
    with open(str(source[0]), encoding="utf-8") as file:
        code = file.read()

    broken = "while (r == EINTR && timeoutMSecs > 0);"
    if code.count(broken) != 1:
        raise ValueError(f"Emscripten changed emscripten_wait_for_call_v() in {source[0]}: check if it's still broken")
    code = code.replace(broken, "while (!call->operationDone && r != ETIMEDOUT && timeoutMSecs > 0);")

    with open(str(target[0]), "w", encoding="utf-8", newline="\n") as file:
        file.write(code)
