from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, features


def prepare_lossless_motion(source: Path) -> Path | None:
    """Reuse or build a smaller animated preview without changing the original GIF."""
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
            for index in range(animation.n_frames):
                animation.seek(index)
                duration = animation.info.get("duration", 0)
                if duration < 20:
                    return None
                durations.append(duration)
            animation.seek(0)
            with NamedTemporaryFile(dir=source.parent, suffix=".tmp", delete=False) as output:
                temporary = Path(output.name)
                animation.save(output, format="WEBP", save_all=True, lossless=True,
                               duration=durations, loop=0, method=3)
        if temporary.stat().st_size < source.stat().st_size:
            temporary.replace(target)
            return target
        return None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
