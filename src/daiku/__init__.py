"""MCEdit-style Java world editor prototype."""

import os

# Before numpy loads, however the editor is started (the exe, python -m daiku,
# a test): its bundled OpenBLAS otherwise commits a buffer per CPU thread
# (~490 MB on 16 threads); the editor only does tiny matrix math.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "0.1.0"
