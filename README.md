# No Longer Actively Developing

My original need for this script went away, so it is no longer actively
developed. The main branch remains functional, and the project is preserved as
a reference for working with the YouTube Data API.

# YouTube Comment Grabber

This command-line tool checks a list of YouTube videos for comments or replies
updated after a stored cutoff time. It is read-only with respect to YouTube.

## Setup

1. Create a YouTube Data API v3 API key.
2. Create and activate a virtual environment:

   ```text
   python -m venv venv
   .\venv\Scripts\activate
   ```

3. Install dependencies:

   ```text
   python -m pip install -r requirements.txt
   ```

4. Copy `.env_sample` to `.env` and set:

   ```text
   YT_API_KEY=your-api-key
   local_timezone=America/Chicago
   ```

5. Put the initial cutoff in `data/last_check.txt`, for example:

   ```text
   2023-09-10 19:31:58
   ```

6. Put one video ID per line in `data/video_ids.txt`. Blank lines and lines
   beginning with `#` are ignored.

## Usage

Run a normal scan:

```text
python youtube_comment_grabber.py
```

Useful options:

```text
python youtube_comment_grabber.py --quiet
python youtube_comment_grabber.py --no-update
python youtube_comment_grabber.py --cutoff "2024-01-01 00:00:00"
python youtube_comment_grabber.py --file data/test_video_ids.txt
python youtube_comment_grabber.py --output-json
python youtube_comment_grabber.py --deny-user "@YourHandle"
python youtube_comment_grabber.py --allow-user "@Friend"
```

Use `--allow-user` and/or `--deny-user` (repeatable, case-insensitive, leading
`@` optional) to filter comments and replies by author display name. When both
are provided, `--deny-user` takes precedence.

The scanner prints progress before each network request. `--quiet` hides the
comment text but keeps progress and result URLs. `--no-update` leaves the
cutoff file unchanged. A custom cutoff applies only to the current run.

`--output-json` writes a report to `outputs/yt_comment_<timestamp>.json` after
the scan. The JSON contains separate lists of detailed comment objects for
`new_top_level_comments` and `new_replies`, a video-ID list for `errors`, plus
the UTC generation time and quota status. Comment objects include the video
URL, comment and parent IDs, author, rendered and original text, timestamps,
like count, viewer rating, and the original API snippet. The output path is
printed as the final line so another tool can capture it without parsing the
rest of stdout.

The stored cutoff is updated only after every video completes successfully.
If the API quota is exhausted or a video fails, the cutoff is not advanced so
the next run can retry without silently losing comments.

## Testing

The test suite uses fake API responses and makes no network calls:

```text
python -m unittest -v
```

## API quota

YouTube Data API requests consume daily quota. A comment-thread request costs
quota, and retrieving additional replies may require additional requests. The
program stops when YouTube reports that the daily quota is exhausted.

## Video IDs

A YouTube video ID is the value after `v=` in a video URL. For example, the ID
in `https://www.youtube.com/watch?v=bqdyve-hhZY` is `bqdyve-hhZY`.