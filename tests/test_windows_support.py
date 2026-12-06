"""Unit tests for Windows-specific save resolution, emulator filtering, path handling & transfer logic."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from steam_save_finder.backup import BackupManager, SaveTransferManager
from steam_save_finder.manifest import Manifest
from steam_save_finder.saves import SaveLocation, SaveResolver, ci_glob
from steam_save_finder.steam import Game, Library, SteamScanner


class WindowsSupportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

        # Simulate Windows Known Folders inside temp directory
        self.roaming = os.path.join(self.root, "AppData", "Roaming")
        self.local = os.path.join(self.root, "AppData", "Local")
        self.local_low = os.path.join(self.root, "AppData", "LocalLow")
        self.docs = os.path.join(self.root, "Documents")
        self.saved_games = os.path.join(self.root, "Saved Games")
        self.pub_docs = os.path.join(self.root, "Public", "Documents")
        self.prog_data = os.path.join(self.root, "ProgramData")

        for d in (self.roaming, self.local, self.local_low, self.docs, self.saved_games, self.pub_docs, self.prog_data):
            os.makedirs(d, exist_ok=True)

        self.folder_map = {
            "roaming_appdata": self.roaming,
            "local_appdata": self.local,
            "local_appdata_low": self.local_low,
            "documents": self.docs,
            "saved_games": self.saved_games,
            "public": os.path.join(self.root, "Public"),
            "public_documents": self.pub_docs,
            "program_data": self.prog_data,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_windows_known_folder_manifest_and_heuristics(self):
        # Create a Unity save folder in LocalLow and an emulator save in Roaming
        unity_save = os.path.join(self.local_low, "RedCandleGames", "NineSols")
        os.makedirs(unity_save, exist_ok=True)
        with open(os.path.join(unity_save, "save0.sav"), "wb") as fh:
            fh.write(b"NINESOLS_DATA")

        # Emulator saves: one for our game (1809540), one for an unrelated game (999999)
        emu_mine = os.path.join(self.roaming, "GSE Saves", "1809540")
        emu_other = os.path.join(self.roaming, "GSE Saves", "999999")
        os.makedirs(emu_mine, exist_ok=True)
        os.makedirs(emu_other, exist_ok=True)
        with open(os.path.join(emu_mine, "remote.bin"), "wb") as fh:
            fh.write(b"MY_EMU_SAVE")
        with open(os.path.join(emu_other, "other.bin"), "wb") as fh:
            fh.write(b"OTHER_GAME_SAVE")

        # Non-Steam install dir with steam_appid.txt pointing to 1809540
        game_dir = os.path.join(self.root, "Games", "NineSols")
        os.makedirs(game_dir, exist_ok=True)
        with open(os.path.join(game_dir, "steam_appid.txt"), "w", encoding="utf-8") as fh:
            fh.write("1809540\n")

        scanner = SteamScanner(auto_discover=False)
        manifest = Manifest()
        manifest.games = {
            "Nine Sols": {
                "f": {
                    "<winLocalAppDataLow>/RedCandleGames/NineSols/*": [["save"], [["windows", ""]]]
                }
            }
        }
        manifest.steam = {1809540: "Nine Sols"}
        manifest.norm = {"ninesols": "Nine Sols"}
        manifest.loaded = True

        resolver = SaveResolver(scanner, manifest)
        game = Game(
            kind="shortcut",
            appid=3310989796,
            name="Nine Sols",
            runtime="windows",
            install_dir=game_dir,
            installdir_name="NineSols",
        )

        with patch("steam_save_finder.saves.get_known_folder", side_effect=lambda k: self.folder_map.get(k, "")):
            rep = resolver.resolve(game)

        self.assertEqual(rep.detected_steam_id, 1809540)
        found_paths = {os.path.realpath(l.path) for l in rep.found}
        self.assertIn(os.path.realpath(unity_save), found_paths)
        self.assertIn(os.path.realpath(emu_mine), found_paths)
        # Must NOT leak unrelated emulator game saves on Windows!
        self.assertNotIn(os.path.realpath(emu_other), found_paths)

    def test_windows_shared_folder_detection_in_transfer(self):
        shared_save = os.path.join(self.local_low, "Studio", "SharedGame")
        os.makedirs(shared_save, exist_ok=True)
        with open(os.path.join(shared_save, "slot.sav"), "wb") as fh:
            fh.write(b"DATA")

        # Steam userdata root
        steam_root = os.path.join(self.root, "Steam")
        ud = os.path.join(steam_root, "userdata", "12345")
        os.makedirs(ud, exist_ok=True)

        scanner = SteamScanner(auto_discover=False)
        scanner.roots = [steam_root]
        from steam_save_finder.steam import SteamUser
        scanner.users = [SteamUser(account_id=12345, persona="Player", most_recent=True)]

        manifest = Manifest()
        manifest.games = {
            "Shared Game": {
                "f": {"<winLocalAppDataLow>/Studio/SharedGame/*": [["save"], [["windows", ""]]]}
            }
        }
        manifest.steam = {55555: "Shared Game"}
        manifest.norm = {"sharedgame": "Shared Game"}
        manifest.loaded = True

        resolver = SaveResolver(scanner, manifest)
        bm = BackupManager(os.path.join(self.root, "backups"))
        tm = SaveTransferManager(scanner, resolver, bm)

        nonsteam = Game(kind="shortcut", appid=3000001, name="Shared Game", runtime="windows")
        steam_g = Game(kind="steam", appid=55555, name="Shared Game", runtime="windows")

        src_loc = SaveLocation(path=shared_save, source="manifest", tags={"save"}, matched=True)
        with patch("steam_save_finder.saves.get_known_folder", side_effect=lambda k: self.folder_map.get(k, "")):
            targets = tm.suggest_target_paths(nonsteam, src_loc, steam_g)

        shared_targets = [t for t in targets if t.already_shared]
        non_shared_targets = [t for t in targets if not t.already_shared]
        self.assertTrue(len(shared_targets) >= 1)
        self.assertTrue(len(non_shared_targets) >= 1)
        # Non-shared target (e.g. Steam Cloud userdata) must be sorted before already-shared target
        self.assertFalse(targets[0].already_shared)

    def test_ci_glob_handles_case_insensitivity(self):
        sub = os.path.join(self.root, "MyGames", "SubDir")
        os.makedirs(sub, exist_ok=True)
        target = os.path.join(sub, "SaveSlot1.DAT")
        with open(target, "wb") as fh:
            fh.write(b"ok")

        pattern = os.path.join(self.root, "mygames", "subdir", "*.dat")
        hits = ci_glob(pattern)
        self.assertEqual(len(hits), 1)
        self.assertEqual(os.path.realpath(hits[0]), os.path.realpath(target))


if __name__ == "__main__":
    unittest.main()
