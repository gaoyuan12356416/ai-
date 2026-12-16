"""Build the reusable foreground on a Windows design host using Chrome and FFmpeg.

Run labels.py too. Only shorts_assets is needed on render nodes. The top half
contains straight RGB, the bottom half its matte. The alpha channel keeps moving
film footage separate from the graphics.
"""
import argparse
import base64
import hashlib
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT.parents[1] / "features/youtube_auto_publish/shorts_assets"
CHANNEL = "UCWHFGxdz9Da5xLxyFpY6O4A"
# Verify the supplied channel capture before sampling its avatar/banner.
REFERENCE_SHA256 = "894d82eb89be56d7782e4b1b3705818dba460015eda75eea7b536a0a42139325"
DESIGN = "fd4d1108"  # TT cinema score and DramaWave mark, pinned at source.


def asset(file):
    return subprocess.check_output(["git", "-C", str(ROOT), "show", DESIGN + ":" + file])


FONTS = [("Display", "BASKVILL.TTF", 400), ("Slant", "GARAIT.TTF", 400),
         ("Condensed", "ARIALNB.TTF", 700), ("UI", "segoeui.ttf", 500), ("UI", "seguisb.ttf", 600), ("UI", "segoeuib.ttf", 700)]


def data_uri(path, mime):
    return f"data:{mime};base64," + base64.b64encode(path if isinstance(path, bytes) else path.read_bytes()).decode("ascii")


def batch(params):
    folder, start, stop, reference = params
    with sync_playwright() as manager:
        browser = manager.chromium.launch(channel="chrome", headless=True, args=["--disable-gpu"])
        page = browser.new_page()
        page.add_script_tag(content=(ROOT / "art.js").read_text("utf-8"))
        for name, filename, weight in FONTS:
            src = data_uri(Path("C:/Windows/Fonts") / filename, "font/ttf")
            page.evaluate("o=>loadType(o)", {name: {"src": src, "w": str(weight)}})
        page.evaluate("o=>attach(o)", {"logo": data_uri(asset("tools/tt_cinema/logo.webp"), "image/webp")})
        if reference:
            page.evaluate("o=>attach(o)", {"channel": data_uri(reference, "image/jpeg")})
        for n in range(start, stop):
            frame = page.evaluate("i=>plate(i)", n)
            (folder / f"{n:04d}.png").write_bytes(base64.b64decode(frame))
            if n % 100 == 0:
                print("Rendered", n, flush=True)
        browser.close()


def bake(reference=None, score=False):
    with TemporaryDirectory() as directory:
        tmp = Path(directory)
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(batch, [(tmp, n, n + 198, None) for n in (0, 198, 396)]))
        graph = ("[0:v]format=rgba,split[c][a];[c]format=rgb24[colour];"
                 "[a]alphaextract,format=rgb24[alpha];[colour][alpha]vstack,"
                 "scale=720:2560:flags=lanczos:out_range=tv:out_color_matrix=bt709,format=yuv420p[plate]")
        def encode(destination):
            subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-xerror", "-threads", "3",
                            "-framerate", "30", "-i", str(tmp / "%04d.png"), "-filter_complex_threads", "3",
                            "-filter_complex", graph, "-map", "[plate]", "-c:v", "libx264", "-threads", "4",
                            "-g", "60", "-crf", "12", "-preset", "fast", "-movflags", "+faststart",
                            str(destination)], check=True)

        encode(ASSETS / "guide-v2.mp4")
        if reference:
            # Only these two shots have channel-specific pixels.
            with ThreadPoolExecutor(3) as pool:
                list(pool.map(batch, [(tmp, n, n + 44, reference) for n in (354, 398, 442)]))
            encode(ASSETS / f"guide-v2-{CHANNEL}.mp4")

    if not score:
        return
    graph = ("[0:a]asplit[a][b];[a]atrim=0:11.5,asetpts=PTS-STARTPTS[p];"
             "[b]atrim=start=18.25,asetpts=PTS-STARTPTS[q];"
             "[p][q]acrossfade=d=0.95:c1=qsin:c2=qsin,afade=t=out:st=19.22:d=0.58,atrim=end_sample=950400[s]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "pipe:0", "-filter_complex", graph,
                    "-map", "[s]", "-c:a", "aac", "-ar", "48000", "-b:a", "224k", str(ASSETS/"score.m4a")],
                   input=asset("features/tt_gpu/code_guide/score.flac"), check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel-reference", type=Path, help="Original channel screenshot for @dramazone0210")
    parser.add_argument("--score", action="store_true", help="Also rebuild the existing music track")
    args = parser.parse_args()
    reference = args.channel_reference.read_bytes() if args.channel_reference else None
    if reference is not None and hashlib.sha256(reference).hexdigest() != REFERENCE_SHA256:
        parser.error("Unexpected channel reference")
    bake(reference, args.score)
