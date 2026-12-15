"""How much memory and frame time the chunk meshes cost in each form.
Args: method (list32 | list16 | vbo32 | vbo20 | vbo16), chunks, vertices per chunk."""
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")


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
    method, chunks, per_chunk = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    import numpy as np
    import pygame
    import daiku.pygame_app  # noqa: F401  (sets PyOpenGL's options as the editor does)
    from OpenGL.GL import (
        GL_ARRAY_BUFFER, GL_COLOR_ARRAY, GL_COLOR_BUFFER_BIT, GL_COMPILE, GL_DEPTH_BUFFER_BIT, GL_DEPTH_TEST,
        GL_FLOAT, GL_MODELVIEW, GL_PROJECTION, GL_QUADS, GL_SHORT, GL_STATIC_DRAW, GL_TEXTURE,
        GL_TEXTURE_COORD_ARRAY, GL_UNSIGNED_BYTE, GL_VERTEX_ARRAY, glBindBuffer, glBufferData, glCallLists,
        glClear, glColorPointer, glDisableClientState, glDrawArrays, glEnable, glEnableClientState, glEndList,
        glFinish, glGenBuffers, glGenLists, glLoadIdentity, glMatrixMode, glNewList, glOrtho, glPopMatrix,
        glPushMatrix, glScalef, glTexCoordPointer, glTranslatef, glVertexPointer)
    pygame.display.init()
    pygame.display.set_mode((1280, 720), pygame.OPENGL | pygame.DOUBLEBUF)
    glEnable(GL_DEPTH_TEST)
    glMatrixMode(GL_PROJECTION)
    glLoadIdentity()
    glOrtho(0, 16 * 40, 0, 16 * 40, -1000, 1000)
    glMatrixMode(GL_MODELVIEW)
    glLoadIdentity()
    glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
    glFinish()
    rng = np.random.default_rng(1)
    quads = per_chunk // 4
    corners = np.array(((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)), dtype=np.float32)
    uv = np.array(((0, 0), (1, 0), (1, 1), (0, 1)), dtype=np.float32) / 64.0

    def chunk_data(index):
        """A chunk's quads as the editor's [xyz uv rgb] float32, and its origin."""
        ox, oz = (index % 40) * 16.0, (index // 40) * 16.0
        cells = rng.integers(0, (16, 128, 16), size=(quads, 3)).astype(np.float32)
        xyz = (cells[:, None, :] + corners[None, :, :]).reshape(-1, 3)
        data = np.empty((quads * 4, 8), dtype=np.float32)
        data[:, 0:3] = xyz + (ox, 0.0, oz)
        data[:, 3:5] = np.tile(uv + rng.integers(0, 60, size=2) / 64.0, (quads, 1))
        data[:, 5:8] = rng.random((quads, 1)).repeat(4, axis=0)
        return data, (ox, oz)

    def compact(data, origin, position_type):
        """16 bytes: int16 xyz (1/16 block, chunk-local), int16 uv (1/4096), rgba bytes.
        20 bytes: float32 xyz (world), int16 uv, rgba bytes."""
        count = len(data)
        if position_type == "short":
            out = np.zeros(count, dtype=[("p", "<i2", 4), ("t", "<i2", 2), ("c", "u1", 4)])
            out["p"][:, 0:3] = np.rint((data[:, 0:3] - (origin[0], 0.0, origin[1])) * 16.0)
        else:
            out = np.zeros(count, dtype=[("p", "<f4", 3), ("t", "<i2", 2), ("c", "u1", 4)])
            out["p"] = data[:, 0:3]
        out["t"] = np.rint(data[:, 3:5] * 4096.0)
        out["c"][:, 0:3] = np.rint(data[:, 5:8] * 255.0)
        out["c"][:, 3] = 255
        return out

    glFinish()
    before = memory()
    begin = time.perf_counter()
    handles, counts, origins = [], [], []
    total_bytes = 0
    glEnableClientState(GL_VERTEX_ARRAY)
    glEnableClientState(GL_TEXTURE_COORD_ARRAY)
    glEnableClientState(GL_COLOR_ARRAY)
    for index in range(chunks):
        data, origin = chunk_data(index)
        if method == "list32":
            base = data.ctypes.data
            glVertexPointer(3, GL_FLOAT, 32, ctypes.c_void_p(base))
            glTexCoordPointer(2, GL_FLOAT, 32, ctypes.c_void_p(base + 12))
            glColorPointer(3, GL_FLOAT, 32, ctypes.c_void_p(base + 20))
            handle = glGenLists(1)
            glNewList(handle, GL_COMPILE)
            glDrawArrays(GL_QUADS, 0, len(data))
            glEndList()
            total_bytes += data.nbytes
        elif method == "list16":
            small = compact(data, origin, "short")
            base = small.ctypes.data
            glVertexPointer(3, GL_SHORT, 16, ctypes.c_void_p(base))
            glTexCoordPointer(2, GL_SHORT, 16, ctypes.c_void_p(base + 8))
            glColorPointer(4, GL_UNSIGNED_BYTE, 16, ctypes.c_void_p(base + 12))
            handle = glGenLists(1)
            glNewList(handle, GL_COMPILE)
            glPushMatrix()
            glTranslatef(origin[0], 0.0, origin[1])
            glScalef(1 / 16.0, 1 / 16.0, 1 / 16.0)
            glDrawArrays(GL_QUADS, 0, len(small))
            glPopMatrix()
            glEndList()
            total_bytes += small.nbytes
        else:
            small = data if method == "vbo32" else compact(data, origin, "short" if method == "vbo16" else "float")
            handle = int(glGenBuffers(1))
            glBindBuffer(GL_ARRAY_BUFFER, handle)
            glBufferData(GL_ARRAY_BUFFER, small.nbytes, small, GL_STATIC_DRAW)
            total_bytes += small.nbytes
        handles.append(handle)
        counts.append(len(data))
        origins.append(origin)
    glBindBuffer(GL_ARRAY_BUFFER, 0)
    glFinish()
    upload = time.perf_counter() - begin
    lists = np.asarray(handles, dtype=np.uint32)

    def draw():
        glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        if method.startswith("list"):
            if method == "list16":
                glMatrixMode(GL_TEXTURE)
                glLoadIdentity()
                glScalef(1 / 4096.0, 1 / 4096.0, 1.0)
                glMatrixMode(GL_MODELVIEW)
            glCallLists(lists)
        else:
            zero = ctypes.c_void_p(0)
            if method != "vbo32":
                glMatrixMode(GL_TEXTURE)
                glLoadIdentity()
                glScalef(1 / 4096.0, 1 / 4096.0, 1.0)
                glMatrixMode(GL_MODELVIEW)
            for handle, count, origin in zip(handles, counts, origins):
                glBindBuffer(GL_ARRAY_BUFFER, handle)
                if method == "vbo32":
                    glVertexPointer(3, GL_FLOAT, 32, zero)
                    glTexCoordPointer(2, GL_FLOAT, 32, ctypes.c_void_p(12))
                    glColorPointer(3, GL_FLOAT, 32, ctypes.c_void_p(20))
                    glDrawArrays(GL_QUADS, 0, count)
                elif method == "vbo20":
                    glVertexPointer(3, GL_FLOAT, 20, zero)
                    glTexCoordPointer(2, GL_SHORT, 20, ctypes.c_void_p(12))
                    glColorPointer(4, GL_UNSIGNED_BYTE, 20, ctypes.c_void_p(16))
                    glDrawArrays(GL_QUADS, 0, count)
                else:
                    glPushMatrix()
                    glTranslatef(origin[0], 0.0, origin[1])
                    glScalef(1 / 16.0, 1 / 16.0, 1 / 16.0)
                    glVertexPointer(3, GL_SHORT, 16, zero)
                    glTexCoordPointer(2, GL_SHORT, 16, ctypes.c_void_p(8))
                    glColorPointer(4, GL_UNSIGNED_BYTE, 16, ctypes.c_void_p(12))
                    glDrawArrays(GL_QUADS, 0, count)
                    glPopMatrix()
            glBindBuffer(GL_ARRAY_BUFFER, 0)
        glFinish()

    for _ in range(10):
        pygame.event.pump()
        draw()
    begin = time.perf_counter()
    for _ in range(60):
        pygame.event.pump()
        draw()
    frame_ms = (time.perf_counter() - begin) / 60 * 1000
    time.sleep(1.0)
    after = memory()
    print(json.dumps({"method": method, "data_MB": round(total_bytes / 2**20, 1),
                      "ws_delta_MB": round(after[0] - before[0], 1),
                      "private_delta_MB": round(after[1] - before[1], 1),
                      "upload_s": round(upload, 2), "frame_ms": round(frame_ms, 2)}), flush=True)
    pygame.quit()


if __name__ == "__main__":
    main()
