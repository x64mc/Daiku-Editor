if __name__ == "__main__":
    import os

    # Before numpy loads: its bundled OpenBLAS otherwise commits a buffer per
    # CPU thread (~490 MB on 16 threads); the editor only does tiny matrix math.
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

    # Imported here, not at module level: mesh worker processes are spawned
    # and re-import this module, and must not load pygame, OpenGL or tkinter.
    from daiku.pygame_app import main

    main()
