#!/usr/bin/env python3
"""Find new YouTube comments and replies for a list of videos.

The program deliberately keeps configuration, API access, and reporting in
separate functions. That makes the scanning logic usable with a fake client
in tests and prevents importing this module from unexpectedly changing files
or parsing the caller's command-line arguments.
"""

# This runs before the relatively heavy Google API imports when the file is
# launched directly. It gives immediate feedback without adding output when
# another module imports the scanner for testing.
if __name__ == "__main__":
    print("Starting YouTube comment scan...", flush=True)

import argparse
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from pytz import timezone, utc

from stuff import handle_video_ids


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
YOUTUBE_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
DEFAULT_TIMEZONE = "America/Chicago"


def parse_args(argv=None):
    """Parse supported command-line options without doing any I/O."""
    parser = argparse.ArgumentParser(
        description="Check YouTube videos for new comments and replies."
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true",
        help="Hide individual comments and print status and URLs only.",
    )
    parser.add_argument(
        "-noup", "--no-update", action="store_true",
        help="Do not update data/last_check.txt after a successful scan.",
    )
    parser.add_argument(
        "-cutoff", metavar="DATE",
        help=(
            "Use DATE instead of data/last_check.txt "
            f"({DATE_FORMAT.replace('%', '%%')})."
        ),
    )
    parser.add_argument(
        "-file", "--file", dest="video_file", default="data/video_ids.txt",
        help="File containing one YouTube video ID per line.",
    )
    return parser.parse_args(argv)


def project_path(path_text):
    """Resolve a relative user path from the project directory, not the CWD."""
    path = Path(path_text)
    return path if path.is_absolute() else BASE_DIR / path


def load_timezone():
    """Load the configured local timezone, using a safe documented default."""
    load_dotenv(BASE_DIR / ".env")
    timezone_name = os.getenv("local_timezone", DEFAULT_TIMEZONE)
    try:
        return timezone(timezone_name)
    except Exception as exc:
        raise ValueError(
            f"Invalid local_timezone {timezone_name!r}: {exc}"
        ) from exc


def load_api_key():
    """Return the API key from .env, or raise a useful configuration error."""
    load_dotenv(BASE_DIR / ".env")
    api_key = os.getenv("YT_API_KEY")
    if not api_key:
        raise ValueError("Set YT_API_KEY in the .env file")
    return api_key


def parse_cutoff(raw_value, local_tz, source):
    """Parse a local cutoff timestamp and convert it to UTC for comparisons."""
    try:
        local_time = datetime.strptime(raw_value.strip(), DATE_FORMAT)
    except ValueError as exc:
        raise ValueError(
            f"Date in {source} must use {DATE_FORMAT!r}; got {raw_value!r}"
        ) from exc
    return local_tz.localize(local_time).astimezone(utc)


def load_cutoff(cutoff_argument, local_tz):
    """Load the command-line cutoff or the stored cutoff file."""
    if cutoff_argument:
        return parse_cutoff(cutoff_argument, local_tz, "-cutoff")

    cutoff_file = DATA_DIR / "last_check.txt"
    try:
        raw_value = cutoff_file.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(
            f"Create {cutoff_file} with a date such as 2023-09-10 19:31:58"
        ) from exc
    except OSError as exc:
        raise ValueError(f"Could not read {cutoff_file}: {exc}") from exc
    return parse_cutoff(raw_value, local_tz, str(cutoff_file))


def save_cutoff(local_tz):
    """Store the current local time after a complete, successful scan."""
    cutoff_file = DATA_DIR / "last_check.txt"
    timestamp = datetime.now(local_tz).strftime(DATE_FORMAT)
    try:
        cutoff_file.write_text(timestamp, encoding="utf-8")
    except OSError as exc:
        raise OSError(f"Could not write {cutoff_file}: {exc}") from exc
    print(f"Updated {cutoff_file} -> {timestamp}")


def build_client(api_key):
    """Build one reusable YouTube client for the entire scan."""
    return build("youtube", "v3", developerKey=api_key)


def page_iterator(youtube, video_id):
    """Yield every comment-thread page for ``video_id``."""
    page_token = None
    while True:
        request = youtube.commentThreads().list(
            part="snippet,replies",
            videoId=video_id,
            **({"pageToken": page_token} if page_token else {}),
        )
        response = request.execute()
        yield response
        page_token = response.get("nextPageToken")
        if not page_token:
            return


def reply_iterator(youtube, item):
    """Yield all replies, fetching more when the thread response was partial.

    YouTube may include only some replies in ``commentThreads.list`` while
    still reporting the full ``totalReplyCount``. In that case, comments.list
    is required to retrieve the remaining replies.
    """
    item_snippet = item.get("snippet", {})
    inline_replies = item.get("replies", {}).get("comments", [])
    expected_count = item_snippet.get("totalReplyCount", 0)
    if expected_count <= len(inline_replies):
        yield from inline_replies
        return

    parent = item_snippet.get("topLevelComment", {}).get("id")
    if not parent:
        yield from inline_replies
        return

    page_token = None
    while True:
        request = youtube.comments().list(
            part="snippet",
            parentId=parent,
            maxResults=100,
            **({"pageToken": page_token} if page_token else {}),
        )
        response = request.execute()
        yield from response.get("items", [])
        page_token = response.get("nextPageToken")
        if not page_token:
            return


def is_newer(snippet, cutoff_utc):
    """Return true when a comment snippet has a valid timestamp after cutoff."""
    timestamp = snippet.get("updatedAt")
    if not timestamp:
        return False
    try:
        updated_at = datetime.strptime(timestamp, YOUTUBE_TIMESTAMP_FORMAT)
    except ValueError:
        return False
    return utc.localize(updated_at) > cutoff_utc


def print_comment(snippet, header):
    """Print useful fields from a comment without assuming optional data."""
    print(header)
    print(f"\t[{snippet.get('authorDisplayName', 'Unknown')}]: "
          f"{snippet.get('textDisplay', '')}")
    published = snippet.get("publishedAt", "unknown")
    edited = snippet.get("updatedAt")
    if edited and published != edited:
        print(f"\t[Pub: {published}, Edited: {edited}]")
    else:
        print(f"\t[Pub: {published}]")


def new_comment_video(youtube, video_id, cutoff_utc, verbose=True):
    """Return ``video_id`` when any top-level comment or reply is new.

    Quiet scans stop at the first match. Verbose scans continue through all
    pages so the user receives every matching comment the API returns.
    """
    found = False
    for response in page_iterator(youtube, video_id):
        for item in response.get("items", []):
            item_snippet = item.get("snippet", {})
            top_level = item_snippet.get("topLevelComment", {}).get("snippet", {})

            if is_newer(top_level, cutoff_utc):
                found = True
                if verbose:
                    print(
                        f"\nNew top comment on: "
                        f"https://youtube.com/watch?v={video_id}"
                    )
                    print_comment(top_level, "\tComment")
                else:
                    return video_id

            for reply in reply_iterator(youtube, item):
                reply_snippet = reply.get("snippet", {})
                if not is_newer(reply_snippet, cutoff_utc):
                    continue
                found = True
                if verbose:
                    print("\tNew reply")
                    print_comment(reply_snippet, "\tReply")
                else:
                    return video_id
    return video_id if found else None


def is_quota_error(error):
    """Identify daily-quota failures without hiding other API errors."""
    return "quotaExceeded" in str(error) or "dailyLimitExceeded" in str(error)


def run(youtube, video_ids, cutoff_utc, quiet):
    """Scan videos and return ``(new_ids, error_ids, quota_limited)``."""
    new_ids = []
    error_ids = []
    total = len(video_ids)

    for index, video_id in enumerate(video_ids, start=1):
        # Flush before the network request so a long request cannot look like
        # a frozen program in a redirected terminal.
        print(f"[{index}/{total}] Checking {video_id}", flush=True)
        try:
            result = new_comment_video(youtube, video_id, cutoff_utc, not quiet)
        except HttpError as exc:
            if is_quota_error(exc):
                print(f"YouTube API quota exhausted after {index}/{total} videos.")
                return new_ids, error_ids, True
            print(f"YouTube API error for {video_id}: {exc}")
            error_ids.append(video_id)
            continue
        except Exception:
            traceback.print_exc()
            error_ids.append(video_id)
            if len(error_ids) >= 5:
                print("Too many failures; aborting.")
                break
            continue

        if result is not None:
            new_ids.append(video_id)
            print(f"  -> new comments found: https://youtube.com/watch?v={video_id}")
        else:
            print("  -> nothing new")

    return new_ids, error_ids, False


def print_urls(video_ids):
    """Print stable YouTube URLs for a collection of video IDs."""
    for video_id in video_ids:
        print(f"https://youtube.com/watch?v={video_id}")


def report(new_ids, error_ids, quota_limited):
    """Print the scan summary in a compact, script-friendly format."""
    if new_ids:
        print("\n------------------------------------")
        print("Videos with new comments or replies:")
        print_urls(new_ids)
    if error_ids:
        print("\n----------------")
        print("ERROR WITH THESE:")
        print_urls(error_ids)
    if quota_limited:
        print("\nStopped early: quota resets at midnight UTC.")


def main(argv=None):
    """Run one scan and return a process exit code."""
    print("Reading command-line options...", flush=True)
    args = parse_args(argv)
    try:
        print("Loading configuration...", flush=True)
        local_tz = load_timezone()
        print("Loading cutoff timestamp...", flush=True)
        cutoff_utc = load_cutoff(args.cutoff, local_tz)
        print(f"Loading video IDs from {project_path(args.video_file)}...", flush=True)
        video_ids = handle_video_ids.load_video_ids(project_path(args.video_file))
        if not video_ids:
            return 1

        if args.cutoff:
            cutoff_display = args.cutoff
        else:
            cutoff_display = cutoff_utc.astimezone(local_tz).strftime(DATE_FORMAT)
        print(f"Checking for comments since {cutoff_display}", flush=True)

        print("Loading YouTube API credentials...", flush=True)
        api_key = load_api_key()
        print("Creating YouTube API client...", flush=True)
        youtube = build_client(api_key)
        print(f"Starting scan of {len(video_ids)} videos...", flush=True)
        new_ids, error_ids, quota_limited = run(
            youtube, video_ids, cutoff_utc, args.quiet
        )
        report(new_ids, error_ids, quota_limited)

        # Advance the cutoff only when every video was scanned. A partial run
        # would otherwise make missed comments impossible to find later.
        if not args.no_update and not error_ids and not quota_limited:
            save_cutoff(local_tz)
        return 2 if quota_limited else (1 if error_ids else 0)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())