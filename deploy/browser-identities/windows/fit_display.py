"""Fill the private Xvnc root when SDL has no window manager to do it."""
import ctypes as C
import re
import subprocess

# R01's standard VGA Windows desktop is 1024x768. SDL's absolute tablet
# coordinates must use this same grid. Only noVNC scales to the viewer.
WIDTH, HEIGHT = 1024, 768
GEOMETRY = f"{WIDTH}x{HEIGHT}"


def fit(tree=None):
    if tree is None:
        tree = subprocess.check_output(["xwininfo", "-root", "-tree"])
    window = re.search(rb'(0x[0-9a-fA-F]+)\s+"QEMU \(Windows-Evaluation[^"]*".*?(\d+x\d+[+-]\d+[+-]\d+)', tree)
    if not window:
        return False
    if window[2] == (GEOMETRY + "+0+0").encode():
        return True
    x = C.CDLL("libX11.so.6")
    ptr = C.c_void_p
    x.XOpenDisplay.argtypes = [C.c_char_p]
    x.XOpenDisplay.restype = ptr
    x.XMoveResizeWindow.argtypes = [ptr, C.c_ulong, C.c_int, C.c_int, C.c_uint, C.c_uint]
    x.XCloseDisplay.argtypes = [ptr]
    display = x.XOpenDisplay(None)
    if not display:
        return False
    try:
        x.XMoveResizeWindow(display, int(window[1], 16), 0, 0, WIDTH, HEIGHT)
    finally:
        x.XCloseDisplay(display)
    return True


if __name__ == "__main__":
    if not fit():
        raise SystemExit("Pilot window not available")
