"""Build the reusable foreground on a Windows design host using Chrome and FFmpeg.

Only the resulting plate and score are needed on render nodes. The top half
contains straight RGB, the bottom half its matte. The alpha channel keeps moving
film footage separate from the graphics.
"""
import base64
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT.parents[1] / "features/tt_gpu/code_guide"
FONTS = [("Display", "BASKVILL.TTF", 400), ("Slant", "GARAIT.TTF", 400),
         ("UI", "segoeui.ttf", 500), ("UI", "seguisb.ttf", 600), ("UI", "segoeuib.ttf", 700)]


def data_uri(path, mime):
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def batch(params):
    folder, start, stop = params
    with sync_playwright() as manager:
        browser = manager.chromium.launch(channel="chrome", headless=True, args=["--disable-gpu"])
        page = browser.new_page()
        page.add_script_tag(content=(ROOT / "art.js").read_text("utf-8"))
        for name, filename, weight in FONTS:
            src = data_uri(Path("C:/Windows/Fonts") / filename, "font/ttf")
            page.evaluate("o=>loadType(o)", {name: {"src": src, "w": str(weight)}})
        page.evaluate("o=>attach(o)", {"logo": data_uri(ROOT / "logo.webp", "image/webp")})
        for n in range(start, stop):
            frame = page.evaluate("i=>plate(i)", n)
            (folder / f"{n:04d}.png").write_bytes(base64.b64decode(frame))
            if n % 100 == 0:
                print("Rendered", n, flush=True)
        browser.close()


def bake():
    with TemporaryDirectory() as directory:
        tmp = Path(directory)
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(batch, [(tmp, n, n + 275) for n in (0, 275, 550)]))
        graph = ("[0:v]format=rgba,split[c][a];[c]format=rgb24[colour];"
                 "[a]alphaextract,format=rgb24[alpha];[colour][alpha]vstack,"
                 "scale=720:2560:flags=lanczos:out_range=tv:out_color_matrix=bt709,format=yuv420p[plate]")
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-xerror", "-threads", "3",
                        "-framerate", "30", "-i", str(tmp / "%04d.png"), "-filter_complex_threads", "3",
                        "-filter_complex", graph, "-map", "[plate]", "-c:v", "libx264", "-threads", "4",
                        "-g", "60", "-crf", "10", "-preset", "fast", "-movflags", "+faststart",
                        str(ASSETS / "cinema.mp4")], check=True)


if __name__ == "__main__":
    try:
        bake()
    except Exception as exc:
        print(str(exc)[:390], file=sys.stderr)
        raise SystemExit(1) from None
