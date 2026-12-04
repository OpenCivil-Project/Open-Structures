"""A section mesh owns a short Gmsh session, including on failure."""
from contextlib import contextmanager
from threading import RLock
import gmsh
_LOCK = RLock()

@contextmanager
def section_mesh_session():
    with _LOCK:
        if gmsh.isInitialized():
            raise RuntimeError("A separate operation owns the active Gmsh session")
        gmsh.initialize(readConfigFiles=False, interruptible=False)
        try:
            yield
        finally:
            gmsh.finalize()
