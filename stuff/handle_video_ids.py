"""Load and validate the video-ID list used by the comment scanner."""

from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_VIDEO_FILE = PROJECT_DIR / "data" / "video_ids.txt"


def load_video_ids(path=None):
    """Return non-empty, non-comment IDs in newest-first file order.

    The input format is intentionally simple: one ID per line, with lines
    beginning with ``#`` treated as comments. Reversing the list preserves the
    original project's convention that the newest entries are checked first.
    """
    video_file = Path(path) if path is not None else DEFAULT_VIDEO_FILE
    try:
        lines = video_file.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        print(f"The file '{video_file}' was not found.")
        return []
    except OSError as exc:
        print(f"Could not read '{video_file}': {exc}")
        return []

    video_ids = [
        line.strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    ]
    video_ids.reverse()
    first_id = video_ids[0] if video_ids else "-"
    print(f"Loaded {len(video_ids)} ids, first id is: {first_id}")
    return video_ids