"""Small start-up costs, each in its own process. Arg: pygame_all | pygame_min | tk | numpy | bare."""
import ctypes
import sys
import time
from ctypes import wintypes


class Counters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


def memory():
    kernel, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    psapi.GetProcessMemoryInfo(wintypes.HANDLE(kernel.GetCurrentProcess()), ctypes.byref(counters), counters.cb)
    return (round(counters.WorkingSetSize / 2**20, 1), round(counters.PrivateUsage / 2**20, 1))


def main():
    import os
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    what = sys.argv[1]
    before = memory()
    begin = time.perf_counter()
    if what == "pygame_all":
        import pygame
        pygame.init()
        pygame.font.init()
    elif what == "pygame_min":
        import pygame
        pygame.display.init()
        pygame.font.init()
    elif what == "tk":
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        root.update()
    elif what == "numpy":
        import numpy  # noqa: F401
    seconds = time.perf_counter() - begin
    after = memory()
    print(f"{what:11s} {seconds:5.2f} s   working set +{after[0] - before[0]:5.1f} MB   private +{after[1] - before[1]:5.1f} MB",
          flush=True)


if __name__ == "__main__":
    main()
