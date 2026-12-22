"""Runs a program as its own process would, and notes which code it enters.

``test_mechanisms_run`` puts this in front of any process a system starts from
this package, because a profiler sees only its own. It is started as
``python [-I -S] child_trace.py NOTES PROGRAM ARGS...``, or with ``-m MODULE``
for PROGRAM, and writes ``line TAB name TAB file`` to NOTES for each function
outside the standard library, the first time it is entered. NOTES is opened
before the program starts, so a program that then gives up the right to open
files is traced like any other.
"""

import os
import sys


def trace(notes_path, arguments):
    notes = open(notes_path, "a", encoding="utf-8")
    library = os.path.dirname(os.__file__)
    seen = set()

    def profile(frame, event, argument):
        entered = frame.f_code
        if event == "call" and entered not in seen:
            seen.add(entered)
            file = entered.co_filename
            if file.endswith(".py") and not file.startswith(library):
                notes.write(f"{entered.co_firstlineno}\t{entered.co_name}"
                            f"\t{file}\n")
                notes.flush()

    add = sys.addaudithook

    def add_traced(hook):
        # Python turns profiling off inside an audit hook unless it is marked.
        hook.__cantrace__ = True
        add(hook)

    sys.addaudithook = add_traced
    if arguments[0] == "-m":
        import runpy
        import threading
        sys.argv = arguments[1:]
        sys.path[0] = os.getcwd()
        threading.setprofile(profile)
        sys.setprofile(profile)
        runpy.run_module(arguments[1], run_name="__main__", alter_sys=True)
        return
    program = arguments[0]
    with open(program, "rb") as stream:
        code = compile(stream.read(), program, "exec")
    sys.argv = arguments
    main = sys.modules["__main__"].__dict__
    main["__file__"] = program
    sys.setprofile(profile)
    exec(code, main)


if __name__ == "__main__":
    trace(sys.argv[1], sys.argv[2:])
