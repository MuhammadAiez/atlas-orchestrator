"""Runs a program as its own process would, and notes which code it enters.

``test_mechanisms_run`` puts this in front of any package file a system
starts as a separate process, because a profiler sees only its own. It is
started as ``python -I -S child_trace.py NOTES PROGRAM ARGS...`` and writes one
``line name`` to NOTES for each function of PROGRAM the first time it is
entered. NOTES is opened before the program starts, so a program that then
gives up the right to open files is traced like any other.
"""

import sys


def trace(notes_path, program, arguments):
    with open(program, "rb") as stream:
        code = compile(stream.read(), program, "exec")
    notes = open(notes_path, "a", encoding="utf-8")
    seen = set()

    def profile(frame, event, argument):
        entered = frame.f_code
        if event == "call" and entered.co_filename == program \
                and entered not in seen:
            seen.add(entered)
            notes.write(f"{entered.co_firstlineno} {entered.co_name}\n")
            notes.flush()

    add = sys.addaudithook

    def add_traced(hook):
        # Python turns profiling off inside an audit hook unless it is marked.
        hook.__cantrace__ = True
        add(hook)

    sys.addaudithook = add_traced
    sys.argv = [program, *arguments]
    main = sys.modules["__main__"].__dict__
    main["__file__"] = program
    sys.setprofile(profile)
    exec(code, main)


if __name__ == "__main__":
    trace(sys.argv[1], sys.argv[2], sys.argv[3:])
