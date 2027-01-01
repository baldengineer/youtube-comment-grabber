"""Offline tests for the comment scanner's non-network behavior."""

import json
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch

from pytz import timezone, utc

import youtube_comment_grabber as grabber
from stuff.handle_video_ids import load_video_ids


class FakeRequest:
    def __init__(self, response):
        self.response = response

    def execute(self):
        return self.response


class FakeCommentThreads:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        page_number = len(self.calls) - 1
        return FakeRequest(self.responses[page_number])


class FakeComments:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        return FakeRequest(self.response)


class FakeYoutube:
    def __init__(self, responses, reply_response=None):
        self.threads = FakeCommentThreads(responses)
        self.replies = FakeComments(reply_response) if reply_response else None

    def commentThreads(self):
        return self.threads

    def comments(self):
        return self.replies


def snippet(timestamp, author="Test author"):
    return {
        "authorDisplayName": author,
        "textDisplay": "A test comment",
        "publishedAt": timestamp,
        "updatedAt": timestamp,
    }


class CommentGrabberTests(unittest.TestCase):
    def test_loader_ignores_comments_and_reverses_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ids.txt"
            path.write_text("first\n# ignored\n\nsecond\n", encoding="utf-8")
            self.assertEqual(load_video_ids(path), ["second", "first"])

    def test_cutoff_is_converted_from_local_time_to_utc(self):
        local_tz = timezone("America/Chicago")
        cutoff = grabber.parse_cutoff(
            "2024-01-01 06:00:00", local_tz, "test"
        )
        self.assertEqual(cutoff, utc.localize(datetime(2024, 1, 1, 12, 0, 0)))

    def test_new_comment_video_follows_next_page(self):
        old_time = "2024-01-01T00:00:00Z"
        new_time = "2024-01-02T00:00:00Z"
        responses = [
            {
                "items": [],
                "nextPageToken": "next",
            },
            {
                "items": [{
                    "snippet": {
                        "topLevelComment": {"snippet": snippet(new_time)},
                        "totalReplyCount": 0,
                    }
                }]
            },
        ]
        youtube = FakeYoutube(responses)
        cutoff = utc.localize(datetime(2024, 1, 1))
        events = {
            "new_top_level_comments": [],
            "new_replies": [],
        }

        result = grabber.new_comment_video(
            youtube, "video", cutoff, verbose=False, events=events
        )

        self.assertEqual(result, "video")
        self.assertEqual(events["new_top_level_comments"][0]["comment_id"], None)
        self.assertEqual(events["new_top_level_comments"][0]["text"], "A test comment")
        self.assertEqual(youtube.threads.calls[1]["pageToken"], "next")

    def test_new_comment_video_fetches_partial_reply_set(self):
        new_time = "2024-01-02T00:00:00Z"
        item = {
            "snippet": {
                "topLevelComment": {"id": "parent"},
                "totalReplyCount": 2,
            },
            "replies": {"comments": [snippet("2024-01-01T00:00:00Z")]},
        }
        youtube = FakeYoutube(
            [{"items": [item]}],
            {"items": [{"snippet": snippet(new_time)}]},
        )
        cutoff = utc.localize(datetime(2024, 1, 1))
        events = {
            "new_top_level_comments": [],
            "new_replies": [],
        }

        result = grabber.new_comment_video(
            youtube, "video", cutoff, verbose=False, events=events
        )

        self.assertEqual(result, "video")
        self.assertEqual(events["new_replies"][0]["parent_comment_id"], "parent")
        self.assertEqual(
            events["new_replies"][0]["author"]["display_name"],
            "Test author",
        )
        self.assertEqual(youtube.replies.calls[0]["parentId"], "parent")

    def test_json_report_contains_machine_readable_categories(self):
        with tempfile.TemporaryDirectory() as directory:
            output_path = grabber.write_json_report(
                ["error-video"],
                {
                    "new_top_level_comments": [{
                        "video_id": "top-video",
                        "text": "A top-level comment",
                    }],
                    "new_replies": [{
                        "video_id": "reply-video",
                        "author": {"display_name": "Test author"},
                    }],
                },
                False,
                output_dir=directory,
            )
            report = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertRegex(output_path.name, r"^yt_comment_\d{8}T\d{6}Z\.json$")
        self.assertEqual(
            report["new_top_level_comments"][0]["text"],
            "A top-level comment",
        )
        self.assertEqual(
            report["new_replies"][0]["author"]["display_name"],
            "Test author",
        )
        self.assertEqual(report["errors"], ["error-video"])
        self.assertFalse(report["quota_limited"])

    def test_json_path_is_last_line_of_output(self):
        with patch.object(grabber, "load_timezone", return_value=utc), \
                patch.object(
                    grabber, "load_cutoff",
                    return_value=utc.localize(datetime(2024, 1, 1)),
                ), \
                patch.object(grabber, "load_api_key", return_value="key"), \
                patch.object(grabber, "build_client", return_value=object()), \
                patch.object(
                    grabber.handle_video_ids,
                    "load_video_ids",
                    return_value=["video"],
                ), \
                patch.object(
                    grabber, "run", return_value=(
                        ["video"], [], False
                    ),
                ), \
                patch.object(grabber, "save_cutoff"), \
                patch.object(
                    grabber,
                    "write_json_report",
                    return_value=Path("outputs/report.json"),
                ):
            output = io.StringIO()
            with redirect_stdout(output):
                result = grabber.main(["--output-json"])

        self.assertEqual(result, 0)
        self.assertEqual(
            output.getvalue().splitlines()[-1],
            f"JSON output: {Path('outputs/report.json')}",
        )

    def test_failed_scan_does_not_update_cutoff(self):
        with patch.object(grabber, "load_timezone", return_value=utc), \
                patch.object(
                    grabber, "load_cutoff",
                    return_value=utc.localize(datetime(2024, 1, 1)),
                ), \
                patch.object(grabber, "load_api_key", return_value="key"), \
                patch.object(
                    grabber, "build_client",
                    return_value=FakeYoutube([{"items": []}]),
                ), \
                patch.object(
                    grabber.handle_video_ids,
                    "load_video_ids",
                    return_value=["video"],
                ), \
                patch.object(
                    grabber, "run", return_value=([], ["video"], False)
                ), \
                patch.object(grabber, "save_cutoff") as save_cutoff:
            result = grabber.main([])

        self.assertEqual(result, 1)
        save_cutoff.assert_not_called()

    def test_is_author_allowed_case_insensitive_and_at_prefix(self):
        author = snippet("2024-01-02T00:00:00Z", author="@BaldEngineer")
        self.assertFalse(grabber.is_author_allowed(author, deny_users=["baldengineer"]))
        self.assertTrue(grabber.is_author_allowed(author, allow_users=["baldengineer"]))
        self.assertFalse(
            grabber.is_author_allowed(
                author, allow_users=["baldengineer"], deny_users=["@BALDENGINEER"]
            )
        )
        self.assertFalse(grabber.is_author_allowed({}, allow_users=["someone"]))
        self.assertTrue(grabber.is_author_allowed({}, deny_users=["someone"]))

    def test_deny_user_skips_own_reply_and_top_level_but_keeps_others(self):
        new_time = "2024-01-02T00:00:00Z"
        item = {
            "snippet": {
                "topLevelComment": {
                    "id": "parent",
                    "snippet": snippet(new_time, author="@baldengineer"),
                },
                "totalReplyCount": 2,
            },
            "replies": {
                "comments": [
                    {"id": "r1", "snippet": snippet(new_time, author="@baldengineer")},
                    {"id": "r2", "snippet": snippet(new_time, author="@Viewer")},
                ]
            },
        }
        youtube = FakeYoutube([{"items": [item]}])
        cutoff = utc.localize(datetime(2024, 1, 1))
        events = {"new_top_level_comments": [], "new_replies": []}

        result = grabber.new_comment_video(
            youtube, "video", cutoff, verbose=False, events=events,
            deny_users=["baldengineer"],
        )

        self.assertEqual(result, "video")
        self.assertEqual(events["new_top_level_comments"], [])
        self.assertEqual([r["comment_id"] for r in events["new_replies"]], ["r2"])

    def test_deny_user_returns_none_when_all_new_comments_ignored(self):
        new_time = "2024-01-02T00:00:00Z"
        item = {
            "snippet": {
                "topLevelComment": {
                    "id": "parent",
                    "snippet": snippet(new_time, author="@baldengineer"),
                },
                "totalReplyCount": 0,
            }
        }
        youtube = FakeYoutube([{"items": [item]}])
        cutoff = utc.localize(datetime(2024, 1, 1))
        events = {"new_top_level_comments": [], "new_replies": []}

        result = grabber.new_comment_video(
            youtube, "video", cutoff, verbose=True, events=events,
            deny_users=["@BaldEngineer"],
        )

        self.assertIsNone(result)
        self.assertEqual(events["new_top_level_comments"], [])
        self.assertEqual(events["new_replies"], [])

    def test_allow_user_filters_to_matching_authors(self):
        new_time = "2024-01-02T00:00:00Z"
        item = {
            "snippet": {
                "topLevelComment": {
                    "id": "parent",
                    "snippet": snippet(new_time, author="@Stranger"),
                },
                "totalReplyCount": 2,
            },
            "replies": {
                "comments": [
                    {"id": "r1", "snippet": snippet(new_time, author="@Friend")},
                    {"id": "r2", "snippet": snippet(new_time, author="@Other")},
                ]
            },
        }
        youtube = FakeYoutube([{"items": [item]}])
        cutoff = utc.localize(datetime(2024, 1, 1))
        events = {"new_top_level_comments": [], "new_replies": []}

        result = grabber.new_comment_video(
            youtube, "video", cutoff, verbose=True, events=events,
            allow_users=["friend"],
        )

        self.assertEqual(result, "video")
        self.assertEqual(events["new_top_level_comments"], [])
        self.assertEqual([r["comment_id"] for r in events["new_replies"]], ["r1"])

    def test_parse_args_accepts_repeated_allow_and_deny_users(self):
        args = grabber.parse_args([
            "--allow-user", "alice",
            "--allow-user", "@bob",
            "--deny-user", "baldengineer",
        ])
        self.assertEqual(args.allow_user, ["alice", "@bob"])
        self.assertEqual(args.deny_user, ["baldengineer"])


if __name__ == "__main__":
    unittest.main()