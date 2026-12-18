"""Unit tests for optional Google Drive integration and auto-updater."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from steam_save_finder.gdrive import DriveError, GoogleDriveClient, parse_credentials_json
from steam_save_finder.updater import UpdateInfo, _parse_version, apply_git_update, check_for_updates, summarize_changes


class GDriveAndUpdaterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_credentials_json(self):
        good = os.path.join(self.root, "credentials.json")
        with open(good, "w", encoding="utf-8") as fh:
            json.dump(
                {"installed": {"client_id": "123.apps.googleusercontent.com", "client_secret": "sec-abc"}},
                fh,
            )
        cid, csec = parse_credentials_json(good)
        self.assertEqual(cid, "123.apps.googleusercontent.com")
        self.assertEqual(csec, "sec-abc")

        bad = os.path.join(self.root, "bad.json")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("{}")
        with self.assertRaises(DriveError):
            parse_credentials_json(bad)

    def test_gdrive_client_token_lifecycle(self):
        tok_path = os.path.join(self.root, "token.json")
        client = GoogleDriveClient("cid-1", "sec-1", token_file=tok_path)
        self.assertTrue(client.is_configured)
        self.assertFalse(client.is_signed_in)

        client._token = {
            "access_token": "tok-abc",
            "refresh_token": "ref-xyz",
            "expires_at": 9999999999,
            "user_email": "tester@example.com",
        }
        client._save_token()
        self.assertTrue(os.path.isfile(tok_path))

        reloaded = GoogleDriveClient("cid-1", "sec-1", token_file=tok_path)
        self.assertTrue(reloaded.is_signed_in)
        self.assertEqual(reloaded.user_email, "tester@example.com")
        self.assertEqual(reloaded._access_token(), "tok-abc")

        reloaded.sign_out()
        self.assertFalse(reloaded.is_signed_in)
        self.assertFalse(os.path.exists(tok_path))

    def test_version_parsing(self):
        self.assertTrue(_parse_version("v1.2.0") > _parse_version("1.0.0"))
        self.assertTrue(_parse_version("v1.0.1") > _parse_version("v1.0.0"))
        self.assertFalse(_parse_version("v1.0.0") > _parse_version("1.0.0"))

    def test_git_update_refuses_dirty_tree(self):
        info = UpdateInfo(
            available=True,
            mode="git",
            current_version="v1.0.0",
            latest_version="origin/main (abc1234)",
            branch="main",
        )
        with patch("steam_save_finder.updater._repo_root", return_value=self.root), \
             patch("steam_save_finder.updater._run_git", return_value=(0, " M file.py", "")):
            with self.assertRaises(Exception) as ctx:
                apply_git_update(info)
            self.assertIn("uncommitted", str(ctx.exception).lower())

    def test_summarize_changes_user_friendly(self):
        commits = [
            "50de25e bump version to 1.2.1",
            "de9c8e3 add device dropdown filter and remote game thumbnails",
            "dd77174 add remote filter, remote backups dialog, and fix truncated sync paths",
            "abc1234 Merge branch 'main' into testing",
        ]
        highlights = summarize_changes(commits)
        self.assertEqual(len(highlights), 2)
        self.assertEqual(highlights[0], "Add device dropdown filter and remote game thumbnails")
        self.assertTrue(all("50de25e" not in h and "bump version" not in h.lower() for h in highlights))

    def test_git_update_check_detects_behind_commits(self):
        def fake_git(_repo, *args, **_kw):
            if args[0] == "rev-parse" and "--abbrev-ref" in args:
                return 0, "main", ""
            if args[0] == "fetch":
                return 0, "", ""
            if args[0] == "rev-list":
                return 0, "2", ""
            if args[0] == "rev-parse" and "HEAD" in args:
                return 0, "1111111", ""
            if args[0] == "rev-parse":
                return 0, "2222222", ""
            if args[0] == "log":
                return 0, "2222222 second commit\n1111112 first commit", ""
            return 0, "", ""

        with patch("steam_save_finder.updater._repo_root", return_value=self.root), \
             patch("steam_save_finder.updater._run_git", side_effect=fake_git):
            info = check_for_updates()
            self.assertTrue(info.available)
            self.assertEqual(info.mode, "git")
            self.assertEqual(len(info.commits), 2)

    def test_parse_changelog_and_os_channels(self):
        from steam_save_finder.updater import available_channels, parse_changelog

        md = (
            "# Changelog\n\n"
            "## Unreleased\n"
            "- First friendly feature\n"
            "- Second friendly feature\n\n"
            "## 1.2.1\n"
            "- Older item\n"
        )
        items = parse_changelog(md)
        self.assertEqual(items, ["First friendly feature", "Second friendly feature"])

        linux_ch = [b for b, _ in available_channels("linux")]
        win_ch = [b for b, _ in available_channels("win32")]
        self.assertEqual(linux_ch, ["main", "testing"])
        self.assertEqual(win_ch, ["windows", "windows-testing"])

    def test_drive_utf8_prop_trim_and_cross_os_restore_override(self):
        from steam_save_finder.backup import BackupLocationRecord, BackupRecord, resolve_restore_override
        from steam_save_finder.gdrive import _trim_utf8_prop
        from steam_save_finder.saves import SaveLocation, SaveReport

        cjk_name = "ドラゴンクエスト" * 20
        trimmed = _trim_utf8_prop("game_name", cjk_name)
        self.assertLessEqual(len("game_name".encode("utf-8")) + len(trimmed.encode("utf-8")), 124)

        local_dir = os.path.join(self.root, "local_saves")
        os.makedirs(local_dir, exist_ok=True)
        rec = BackupRecord(
            archive_path=os.path.join(self.root, "b.zip"),
            created_at=1.0,
            game_uid="steam:100",
            game_name="Test",
            game_kind="steam",
            appid=100,
            runtime="proton",
            locations=[BackupLocationRecord(index=0, original_path=r"C:\Users\Alice\AppData\Local\Test", source="manifest", tags=["save"], files=1, size=10)],
        )
        rep = SaveReport(locations=[SaveLocation(path=local_dir, source="manifest", tags={"save"}, matched=True, files=1, size=10)])
        self.assertEqual(resolve_restore_override(rec, rep), local_dir)


if __name__ == "__main__":
    unittest.main()
