"""Unit tests for BackupManager and SaveTransferManager (including error handling)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile

from steam_save_finder.backup import (
    BACKUP_FORMAT_VERSION,
    MANIFEST_MEMBER,
    BackupManager,
    SaveOperationError,
    SaveTransferManager,
)
from steam_save_finder.manifest import Manifest
from steam_save_finder.saves import SaveLocation, SaveResolver
from steam_save_finder.steam import Game, SteamScanner


class BackupAndTransferTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.backup_dir = os.path.join(self.root, "backups")
        self.bm = BackupManager(self.backup_dir)

        # Simulated Non-Steam and Steam game prefixes
        self.nonsteam_cd = os.path.join(self.root, "compat_nonsteam")
        self.nonsteam_save = os.path.join(
            self.nonsteam_cd, "pfx", "drive_c", "users", "steamuser", "AppData", "LocalLow", "Studio", "MyGame"
        )
        os.makedirs(self.nonsteam_save, exist_ok=True)
        with open(os.path.join(self.nonsteam_save, "slot1.sav"), "wb") as fh:
            fh.write(b"NONSTEAM_PROGRESS_V1")
        os.makedirs(os.path.join(self.nonsteam_save, "sub"), exist_ok=True)
        with open(os.path.join(self.nonsteam_save, "sub", "meta.json"), "w", encoding="utf-8") as fh:
            fh.write('{"level": 42}')

        self.steam_cd = os.path.join(self.root, "compat_steam")
        self.steam_save = os.path.join(
            self.steam_cd, "pfx", "drive_c", "users", "steamuser", "AppData", "LocalLow", "Studio", "MyGame"
        )
        os.makedirs(self.steam_save, exist_ok=True)
        with open(os.path.join(self.steam_save, "slot1.sav"), "wb") as fh:
            fh.write(b"STEAM_FRESH_SAVE")
        with open(os.path.join(self.steam_save, "extra_steam.dat"), "wb") as fh:
            fh.write(b"OLD_EXTRA")

        self.nonsteam_game = Game(
            kind="shortcut",
            appid=3310989796,
            name="My Game",
            runtime="proton",
            compatdata=self.nonsteam_cd,
        )
        self.steam_game = Game(
            kind="steam",
            appid=1809540,
            name="My Game",
            runtime="proton",
            compatdata=self.steam_cd,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_backup_and_restore_with_safety_snapshot(self):
        loc = SaveLocation(path=self.nonsteam_save, source="prefix", tags={"save"}, matched=True)
        rec = self.bm.create_backup(self.nonsteam_game, [loc], note="Before final boss")
        self.assertTrue(os.path.isfile(rec.archive_path))
        self.assertEqual(rec.total_files, 2)
        self.assertEqual(rec.note, "Before final boss")

        listed = self.bm.list_backups(self.nonsteam_game)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].id, rec.id)

        # Modify save on disk and add an extra file
        with open(os.path.join(self.nonsteam_save, "slot1.sav"), "wb") as fh:
            fh.write(b"CORRUPTED_PROGRESS")
        extra_file = os.path.join(self.nonsteam_save, "stray.tmp")
        with open(extra_file, "wb") as fh:
            fh.write(b"STRAY")

        # Restore with clean_replace + automatic safety backup
        res = self.bm.restore_backup(rec, game=self.nonsteam_game, clean_replace=True, create_safety_backup=True)
        self.assertEqual(res.files_copied, 2)
        self.assertIsNotNone(res.safety_backup)
        self.assertTrue(res.safety_backup.auto_safety)

        with open(os.path.join(self.nonsteam_save, "slot1.sav"), "rb") as fh:
            self.assertEqual(fh.read(), b"NONSTEAM_PROGRESS_V1")
        self.assertFalse(os.path.exists(extra_file))

        # Safety backup + original backup = 2 backups now
        self.assertEqual(len(self.bm.list_backups(self.nonsteam_game)), 2)

        # Delete backups cleanly
        for b in self.bm.list_backups(self.nonsteam_game):
            self.bm.delete_backup(b)
        self.assertEqual(len(self.bm.list_backups(self.nonsteam_game)), 0)

    def test_backup_error_handling(self):
        # Missing folder
        missing = SaveLocation(path=os.path.join(self.root, "does_not_exist"), source="manifest", matched=False)
        with self.assertRaises(SaveOperationError):
            self.bm.create_backup(self.nonsteam_game, [missing])

        # Empty folder
        empty_dir = os.path.join(self.root, "empty_saves")
        os.makedirs(empty_dir)
        empty_loc = SaveLocation(path=empty_dir, source="prefix", matched=True)
        with self.assertRaises(SaveOperationError):
            self.bm.create_backup(self.nonsteam_game, [empty_loc])

        # Corrupt zip file
        bad_zip = os.path.join(self.root, "bad.zip")
        with open(bad_zip, "wb") as fh:
            fh.write(b"not a zip")
        self.assertIsNone(self.bm.read_backup(bad_zip))

        # Zip-slip path traversal protection
        evil_zip = os.path.join(self.root, "evil.zip")
        target = os.path.join(self.root, "restore_target")
        os.makedirs(target)
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("loc_0/../../escaped.txt", "pwn")
            zf.writestr(
                MANIFEST_MEMBER,
                json.dumps(
                    {
                        "format_version": BACKUP_FORMAT_VERSION,
                        "created_at": 1.0,
                        "game_uid": self.nonsteam_game.uid,
                        "game_name": "Evil",
                        "game_kind": "shortcut",
                        "appid": 1,
                        "runtime": "proton",
                        "total_files": 1,
                        "total_size": 3,
                        "locations": [
                            {
                                "index": 0,
                                "original_path": target,
                                "source": "prefix",
                                "tags": ["save"],
                                "files": 1,
                                "size": 3,
                            }
                        ],
                    }
                ),
            )
        rec = self.bm.read_backup(evil_zip)
        self.assertIsNotNone(rec)
        with self.assertRaises(SaveOperationError):
            self.bm.restore_backup(rec, create_safety_backup=False)
        self.assertFalse(os.path.exists(os.path.join(self.root, "escaped.txt")))

    def test_transfer_nonsteam_to_steam_and_errors(self):
        scanner = SteamScanner(auto_discover=False)
        scanner.games = [self.nonsteam_game, self.steam_game]
        manifest = Manifest()
        resolver = SaveResolver(scanner, manifest)
        tm = SaveTransferManager(scanner, resolver, self.bm)

        # Auto matching finds the Steam version
        matches = tm.find_matching_steam_games(self.nonsteam_game, all_games=scanner.games)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].game.appid, self.steam_game.appid)

        # Suggested target path mirrors the Proton prefix save folder
        src_loc = SaveLocation(path=self.nonsteam_save, source="prefix", tags={"save"}, matched=True)
        targets = tm.suggest_target_paths(self.nonsteam_game, src_loc, self.steam_game)
        self.assertTrue(any(os.path.realpath(t.path) == os.path.realpath(self.steam_save) for t in targets))

        # Overlapping path must fail
        with self.assertRaises(SaveOperationError):
            tm.transfer(self.nonsteam_save, self.nonsteam_save, self.steam_game)
        with self.assertRaises(SaveOperationError):
            tm.transfer(self.nonsteam_save, os.path.join(self.nonsteam_save, "sub"), self.steam_game)

        # Transfer in merge mode with automatic safety backup
        res = tm.transfer(
            source_path=self.nonsteam_save,
            dest_path=self.steam_save,
            target_game=self.steam_game,
            clean_replace=False,
            create_safety_backup=True,
        )
        self.assertEqual(res.files_copied, 2)
        self.assertIsNotNone(res.safety_backup)
        with open(os.path.join(self.steam_save, "slot1.sav"), "rb") as fh:
            self.assertEqual(fh.read(), b"NONSTEAM_PROGRESS_V1")
        # Merge kept pre-existing extra file
        self.assertTrue(os.path.isfile(os.path.join(self.steam_save, "extra_steam.dat")))
        # Original non-Steam save untouched
        with open(os.path.join(self.nonsteam_save, "slot1.sav"), "rb") as fh:
            self.assertEqual(fh.read(), b"NONSTEAM_PROGRESS_V1")

        # Transfer in clean_replace mode removes extra_steam.dat
        res2 = tm.transfer(
            source_path=self.nonsteam_save,
            dest_path=self.steam_save,
            target_game=self.steam_game,
            clean_replace=True,
            create_safety_backup=False,
        )
        self.assertEqual(res2.files_copied, 2)
        self.assertFalse(os.path.exists(os.path.join(self.steam_save, "extra_steam.dat")))


if __name__ == "__main__":
    unittest.main()
