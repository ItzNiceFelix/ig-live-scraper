#!/usr/bin/env python3
"""Run the scraper inside a real Windows pseudoconsole and tee its output.

Why: `python scraper.py | cat` is not a TTY, so the live progress bar (which is
deliberately TTY-only) never renders in that test -- and this environment has no
console at all (`GetConsoleWindow() == 0`), so it cannot be borrowed either.
ConPTY (Windows 10 1809+) gives the child a genuine console: `isatty()` is True,
`os.get_terminal_size()` reports columns, and stdout is captured here so the raw
ANSI/CR bytes can be verified.

    python conpty_run.py --cols 100 -- python ig_live_scraper.py ...
    python conpty_run.py --cols 100 -- python tty_demo.py

Only used as a test harness; the scraper itself never touches ctypes.
"""

import argparse
import ctypes
import ctypes.wintypes as w
import os
import sys
import time

KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

EXTENDED_STARTUPINFO_PRESENT = 0x00080000
PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100


class STARTUPINFO(ctypes.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR),
        ("lpTitle", w.LPWSTR), ("dwX", w.DWORD), ("dwY", w.DWORD),
        ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
        ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD),
        ("dwFillAttribute", w.DWORD), ("dwFlags", w.DWORD),
        ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE),
    ]


class STARTUPINFOEX(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFO), ("lpAttributeList", ctypes.c_void_p)]


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE),
                ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", w.BOOL)]


KERNEL32.CreatePipe.argtypes = [ctypes.POINTER(w.HANDLE), ctypes.POINTER(w.HANDLE),
                                ctypes.POINTER(SECURITY_ATTRIBUTES), w.DWORD]


KERNEL32.CreatePseudoConsole.argtypes = [COORD, w.HANDLE, w.HANDLE, w.DWORD,
                                         ctypes.POINTER(w.HANDLE)]
KERNEL32.CreatePseudoConsole.restype = ctypes.c_long
KERNEL32.ResizePseudoConsole.argtypes = [w.HANDLE, COORD]
KERNEL32.ClosePseudoConsole.argtypes = [w.HANDLE]
KERNEL32.CreateProcessW.argtypes = [
    w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL, w.DWORD,
    ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(STARTUPINFOEX),
    ctypes.POINTER(PROCESS_INFORMATION)]
KERNEL32.UpdateProcThreadAttribute.argtypes = [
    ctypes.c_void_p, w.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
    ctypes.c_void_p, ctypes.c_void_p]


def _set_std_handles(siex_ptr, in_h, out_h):
    """Point STARTUPINFO(EX) at the pseudoconsole handle pair.

    Attribute-list route: STARTF_USESTDHANDLES plus the raw handle values,
    written through the pointer so the STARTUPINFOW offsets stay authoritative.
    """
    siex = ctypes.cast(siex_ptr, ctypes.POINTER(STARTUPINFOEX)).contents
    siex.StartupInfo.dwFlags |= STARTF_USESTDHANDLES
    siex.StartupInfo.hStdInput = in_h
    siex.StartupInfo.hStdOutput = out_h
    siex.StartupInfo.hStdError = out_h


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cols", type=int, default=100)
    ap.add_argument("--rows", type=int, default=40)
    ap.add_argument("--keep-ansi", action="store_true",
                    help="do not strip the OSC title / cursor-show noise")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
    if not cmd:
        ap.error("give a command after --")

    in_r, in_w = w.HANDLE(), w.HANDLE()
    out_r, out_w = w.HANDLE(), w.HANDLE()
    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(sa)
    sa.bInheritHandle = True
    if not KERNEL32.CreatePipe(ctypes.byref(in_r), ctypes.byref(in_w),
                               ctypes.byref(sa), 0):
        sys.exit("CreatePipe(in) failed: %d" % ctypes.get_last_error())
    if not KERNEL32.CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w),
                               ctypes.byref(sa), 0):
        sys.exit("CreatePipe(out) failed: %d" % ctypes.get_last_error())

    hpc = w.HANDLE()
    err = KERNEL32.CreatePseudoConsole(COORD(args.cols, args.rows), in_r, out_w, 0,
                                       ctypes.byref(hpc))
    if err != 0:
        sys.exit("CreatePseudoConsole failed: %d" % err)
    KERNEL32.CloseHandle(in_r)
    KERNEL32.CloseHandle(out_w)

    size = ctypes.c_size_t(0)
    KERNEL32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attrs = ctypes.create_string_buffer(size.value)
    KERNEL32.InitializeProcThreadAttributeList(attrs, 1, 0, ctypes.byref(size))
    KERNEL32.UpdateProcThreadAttribute(attrs, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                                       hpc, ctypes.sizeof(hpc), None, None)

    siex = STARTUPINFOEX()
    siex.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEX)
    siex.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
    pi = PROCESS_INFORMATION()
    cmdline = ctypes.create_unicode_buffer(" ".join(cmd))
    _set_std_handles(ctypes.byref(siex), in_r, out_w)
    created = KERNEL32.CreateProcessW(None, cmdline, None, None, False,
                                      EXTENDED_STARTUPINFO_PRESENT,
                                      None, os.getcwd(), ctypes.byref(siex),
                                      ctypes.byref(pi))
    if not created:
        sys.exit("CreateProcess failed: %d" % ctypes.get_last_error())
    KERNEL32.DeleteProcThreadAttributeList(attrs)
    KERNEL32.CloseHandle(in_w)          # our write end: child owns stdin now

    raw = bytearray()
    while True:
        buf = ctypes.create_string_buffer(65536)
        read = w.DWORD(0)
        ok = KERNEL32.ReadFile(out_r, buf, len(buf), ctypes.byref(read), None)
        if not ok or read.value == 0:
            break                       # child exited and the pipe drained
        raw += buf.raw[:read.value]
        sys.stdout.buffer.write(buf.raw[:read.value])
        sys.stdout.buffer.flush()
    code = w.DWORD(0)
    KERNEL32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
    KERNEL32.CloseHandle(pi.hProcess)
    KERNEL32.CloseHandle(pi.hThread)
    KERNEL32.ClosePseudoConsole(hpc)
    KERNEL32.CloseHandle(in_w)
    KERNEL32.CloseHandle(out_r)
    sys.stderr.write("[conpty] child exit=%d raw_bytes=%d\n" % (code.value, len(raw)))
    return code.value


if __name__ == "__main__":
    sys.exit(main())
