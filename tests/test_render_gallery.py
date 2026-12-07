"""Tests for tools/render_gallery.py pixel-art watermark stamping."""

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PIL import Image, ImageSequence
except ImportError:  # pragma: no cover - CI runs stdlib-only tests without Pillow
    Image = None  # type: ignore[assignment]
    ImageSequence = None  # type: ignore[assignment]
    rg = None
else:
    from tools import render_gallery as rg


def _pixels(im):
    """Return an iterable of pixel values without Pillow 13 getdata() deprecation warnings."""
    fn = getattr(im, "get_flattened_data", None)
    return fn() if fn is not None else im.getdata()


@unittest.skipIf(Image is None, "Pillow not installed")
class RenderGalleryWatermarkTests(unittest.TestCase):
    def test_watermark_stamp_bare_text_and_scales(self):
        light_stamp = rg._watermark_stamp(rg.WATERMARK_TEXT, 1, True)
        dark_stamp = rg._watermark_stamp(rg.WATERMARK_TEXT, 1, False)
        self.assertEqual(light_stamp.mode, "RGBA")
        self.assertEqual(light_stamp.height, 6)
        self.assertEqual(dark_stamp.size, light_stamp.size)
        # Bare text: transparent background (top-left of 'A' and surrounding gaps stay alpha=0)
        self.assertEqual(light_stamp.getpixel((0, 0))[3], 0)
        self.assertEqual(light_stamp.getpixel((1, 0)), rg.WATERMARK_LIGHT_FG)
        self.assertEqual(dark_stamp.getpixel((1, 0)), rg.WATERMARK_DARK_FG)

        for scale in (2, 3):
            scaled = rg._watermark_stamp(rg.WATERMARK_TEXT, scale, True)
            self.assertEqual(scaled.size, (light_stamp.width * scale, light_stamp.height * scale))
            self.assertEqual(scaled.getpixel((0, 0))[3], 0)

    def test_stamp_watermark_dark_and_light_backgrounds(self):
        for bg in ((15, 22, 48), (255, 255, 255)):
            for mode in ("RGB", "RGBA"):
                color = bg if mode == "RGB" else (*bg, 255)
                im = Image.new(mode, (300, 240), color)
                out = rg.stamp_watermark(im)
                self.assertEqual(out.mode, mode)
                self.assertEqual(out.size, (300, 240))
                self.assertEqual(out.getpixel((0, 0)), color)
                br = out.crop((200, 220, 300, 240))
                self.assertTrue(
                    any(px != color for px in _pixels(br)),
                    f"expected watermark pixels in bottom-right for {mode} {bg}",
                )

    def test_state_gif_watermarks_every_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            sheet = Image.new("RGBA", (300, 120), (0, 0, 0, 0))
            for frame_idx, box_color in enumerate(((255, 0, 0, 255), (0, 255, 0, 255))):
                ox = frame_idx * 150
                for y in range(10, 40):
                    for x in range(ox + 10, ox + 40):
                        sheet.putpixel((x, y), box_color)
            sheet_path = td / "idle.webp"
            sheet.save(sheet_path, "WEBP")

            meta = {"w": 150, "h": 120, "cols": 2, "durations": [80, 120], "loop": [0, 1]}
            dest = td / "out" / "idle.gif"
            rg.state_gif(sheet_path, meta, dest)

            with Image.open(dest) as out:
                self.assertEqual(out.size, (300, 240))
                self.assertEqual(out.n_frames, 2)
                for idx, frame in enumerate(ImageSequence.Iterator(out)):
                    rgb = frame.convert("RGB")
                    self.assertEqual(rgb.getpixel((0, 0)), rg.BG, f"frame {idx} top-left altered")
                    br = rgb.crop((200, 220, 300, 240))
                    self.assertTrue(
                        any(px != rg.BG for px in _pixels(br)),
                        f"frame {idx} missing watermark",
                    )

    def test_art_copy_animated_and_static(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            gif_frames = [
                Image.new("RGB", (240, 172), (10, 10, 10)),
                Image.new("RGB", (240, 172), (240, 240, 240)),
                Image.new("RGB", (240, 172), (30, 60, 90)),
            ]
            src_gif = td / "meme.gif"
            gif_frames[0].save(
                src_gif,
                save_all=True,
                append_images=gif_frames[1:],
                duration=[60, 70, 80],
                loop=0,
            )
            before_hash = hashlib.sha256(src_gif.read_bytes()).hexdigest()

            out_dir = td / "out"
            gif_info = rg.art_copy(src_gif, out_dir, "meme")
            self.assertEqual(gif_info, {"src": "meme.gif", "full": "meme.gif", "w": 240, "h": 172})
            self.assertEqual(hashlib.sha256(src_gif.read_bytes()).hexdigest(), before_hash)

            with Image.open(out_dir / "meme.gif") as out_gif:
                self.assertEqual(out_gif.n_frames, 3)
                self.assertEqual(out_gif.info.get("loop"), 0)
                for idx, (frame, expected_bg) in enumerate(
                    zip(ImageSequence.Iterator(out_gif), ((10, 10, 10), (240, 240, 240), (30, 60, 90)))
                ):
                    rgb = frame.convert("RGB")
                    self.assertEqual(rgb.getpixel((0, 0)), expected_bg, f"frame {idx} top-left mismatch")
                    br = rgb.crop((140, 150, 240, 172))
                    self.assertTrue(
                        any(px != expected_bg for px in _pixels(br)),
                        f"animated frame {idx} missing watermark",
                    )

            src_png = td / "manga.png"
            Image.new("RGB", (2000, 2400), (255, 255, 255)).save(src_png)
            static_info = rg.art_copy(src_png, out_dir, "manga-01")
            self.assertEqual(static_info["src"], "manga-01.thumb.webp")
            self.assertEqual(static_info["full"], "manga-01.webp")

            for fname in ("manga-01.webp", "manga-01.thumb.webp"):
                with Image.open(out_dir / fname) as out_webp:
                    rgb = out_webp.convert("RGB")
                    self.assertEqual(rgb.getpixel((0, 0)), (255, 255, 255))
                    br = rgb.crop((rgb.width - 240, rgb.height - 60, rgb.width, rgb.height))
                    self.assertTrue(
                        any(px != (255, 255, 255) for px in _pixels(br)),
                        f"{fname} missing bottom-right watermark",
                    )


if __name__ == "__main__":
    unittest.main()
