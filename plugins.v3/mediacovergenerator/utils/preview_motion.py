from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, features


def prepare_lossless_motion(source: Path, *, quality: int = 80) -> Path | None:
    """将预览 GIF 转为高画质动态 WebP 以大幅缩小传输体积，不修改原始 GIF 文件。"""
    target = source.with_suffix(".webp")
    if target.is_file():
        return target
    if not features.check("webp"):
        return None

    temporary = None
    try:
        with Image.open(source) as animation:
            if animation.format != "GIF" or not animation.is_animated or animation.info.get("loop") != 0:
                return None
            durations = []
            frames = []
            for index in range(animation.n_frames):
                animation.seek(index)
                duration = int(animation.info.get("duration", 0) or 0)
                if duration < 20:
                    return None
                durations.append(duration)
                frames.append(animation.convert("RGB"))
            if not frames:
                return None
            with NamedTemporaryFile(dir=source.parent, suffix=".tmp", delete=False) as output:
                temporary = Path(output.name)
                frames[0].save(
                    output,
                    format="WEBP",
                    save_all=True,
                    append_images=frames[1:],
                    lossless=False,
                    quality=max(50, min(95, int(quality))),
                    duration=durations,
                    loop=0,
                    method=4,
                    minimize_size=True,
                )
        if temporary.stat().st_size < source.stat().st_size:
            temporary.replace(target)
            return target
        return None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
