"""Draws the app's icon with macOS's own graphics (AppKit), so no image tools are needed.

    uv run python -m polybtc.app.icon      # rewrites icon.png and icon.icns next to this file

A dark rounded tile with the app's idea on it: a dashed line for the price to beat, and BTC's
price crossing it, orange (Down) below and blue (Up) above.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
UP, DOWN, MUTED = (0x39, 0x87, 0xE5), (0xD9, 0x59, 0x26), (0x89, 0x87, 0x81)
# The price path, in a 0-1 square (y up): starts below the line, dips, then climbs above it
PATH = [(0.19, 0.41), (0.30, 0.33), (0.40, 0.43), (0.50, 0.30), (0.61, 0.58), (0.70, 0.54),
        (0.80, 0.71)]


def _color(rgb, alpha=1.0):
    from AppKit import NSColor

    r, g, b = (c / 255 for c in rgb)
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, alpha)


def draw(size: int) -> bytes:
    """The icon as PNG bytes, `size` pixels square."""
    from AppKit import (
        NSBezierPath,
        NSBitmapImageFileTypePNG,
        NSBitmapImageRep,
        NSCalibratedRGBColorSpace,
        NSGradient,
        NSGraphicsContext,
        NSMakeRect,
        NSPoint,
    )

    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
        None, size, size, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0)
    context = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(context)
    s = size / 1024  # drawn on a 1024 grid, like Apple's icon template

    tile = NSMakeRect(100 * s, 100 * s, 824 * s, 824 * s)
    shape = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(tile, 185 * s, 185 * s)
    NSGradient.alloc().initWithStartingColor_endingColor_(
        _color((0x26, 0x26, 0x24)), _color((0x0D, 0x0D, 0x0D))).drawInBezierPath_angle_(
        shape, -90)
    _color((255, 255, 255), 0.10).setStroke()
    shape.setLineWidth_(3 * s)
    shape.stroke()

    def at(x, y):
        return NSPoint(100 * s + x * 824 * s, 100 * s + y * 824 * s)

    strike_y = 0.49
    line = NSBezierPath.bezierPath()
    line.moveToPoint_(at(0.14, strike_y))
    line.lineToPoint_(at(0.86, strike_y))
    line.setLineWidth_(14 * s)
    line.setLineDash_count_phase_([34 * s, 26 * s], 2, 0)
    _color(MUTED, 0.85).setStroke()
    line.stroke()

    price = NSBezierPath.bezierPath()
    price.moveToPoint_(at(*PATH[0]))
    for point in PATH[1:]:
        price.lineToPoint_(at(*point))
    price.setLineWidth_(40 * s)
    price.setLineJoinStyle_(1)  # round
    price.setLineCapStyle_(1)
    strike = 100 * s + strike_y * 824 * s
    for rgb, clip in ((DOWN, NSMakeRect(0, 0, size, strike)),
                      (UP, NSMakeRect(0, strike, size, size - strike))):
        NSGraphicsContext.saveGraphicsState()
        NSBezierPath.clipRect_(clip)
        _color(rgb).setStroke()
        price.stroke()
        NSGraphicsContext.restoreGraphicsState()

    end = at(*PATH[-1])
    for radius, rgb in ((58, (0x1A, 0x1A, 0x19)), (40, UP)):
        r = radius * s
        dot = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(end.x - r, end.y - r, 2 * r, 2 * r))
        _color(rgb).setFill()
        dot.fill()

    NSGraphicsContext.restoreGraphicsState()
    return bytes(rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, None))


def make(folder: Path = HERE) -> None:
    """Write icon.png (1024 px) and icon.icns (every size macOS asks for)."""
    (folder / "icon.png").write_bytes(draw(1024))
    if not shutil.which("iconutil"):
        return
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "icon.iconset"
        iconset.mkdir()
        for points in (16, 32, 128, 256, 512):
            (iconset / f"icon_{points}x{points}.png").write_bytes(draw(points))
            (iconset / f"icon_{points}x{points}@2x.png").write_bytes(draw(points * 2))
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(folder / "icon.icns")],
                       check=True)


if __name__ == "__main__":
    make()
    print(f"Wrote {HERE / 'icon.png'} and {HERE / 'icon.icns'}")
