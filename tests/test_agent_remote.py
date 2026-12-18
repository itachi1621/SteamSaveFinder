"""Unit tests for the headless Remote Agent, optional PIN auth, and LAN push/pull sync."""

from __future__ import annotations

import os
import tempfile
import unittest

from steam_save_finder.agent import AgentServer
from steam_save_finder.backup import BackupManager
from steam_save_finder.config import Config
from steam_save_finder.gdrive import GoogleDriveClient
from steam_save_finder.manifest import Manifest
from steam_save_finder.remote import RemoteAgentClient, RemoteDevice, RemoteError, match_remote_games
from steam_save_finder.steam import Game, SteamScanner


class AgentRemoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

        # Remote (e.g. Steam Deck) simulated prefix + save
        self.remote_cd = os.path.join(self.root, "remote_cd")
        self.remote_save = os.path.join(
            self.remote_cd, "pfx", "drive_c", "users", "steamuser", "AppData", "LocalLow", "Studio", "TestGame"
        )
        os.makedirs(self.remote_save, exist_ok=True)
        with open(os.path.join(self.remote_save, "deck_slot.sav"), "wb") as fh:
            fh.write(b"DECK_SAVE_V1")

        # Local (e.g. PC) simulated save folder
        self.local_save = os.path.join(self.root, "local_save")
        os.makedirs(self.local_save, exist_ok=True)
        with open(os.path.join(self.local_save, "pc_slot.sav"), "wb") as fh:
            fh.write(b"PC_SAVE_V2")

        art_file = os.path.join(self.root, "header.png")
        with open(art_file, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\nFAKEPNG")

        self.remote_game = Game(
            kind="steam",
            appid=123456,
            name="Test Game",
            runtime="proton",
            compatdata=self.remote_cd,
            art={"header": art_file},
        )
        self.local_game = Game(
            kind="steam",
            appid=123456,
            name="Test Game",
            runtime="proton",
        )

        self.scanner = SteamScanner(auto_discover=False)
        self.scanner.games = [self.remote_game]
        self.manifest = Manifest()
        self.remote_backups = BackupManager(os.path.join(self.root, "remote_backups"))
        self.local_backups = BackupManager(os.path.join(self.root, "local_backups"))
        self.cfg = Config()
        self.cfg.save = lambda: None  # keep tests isolated from user's real config.json
        self.test_gdrive = GoogleDriveClient("", "", token_file=os.path.join(self.root, "test_gdrive_token.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_open_lan_agent_no_pin_push_pull_and_backup(self):
        agent = AgentServer(
            host="127.0.0.1",
            port=0,
            require_pin=False,
            device_name="Steam Deck Test",
            config=self.cfg,
            scanner=self.scanner,
            manifest=self.manifest,
            backups=self.remote_backups,
            gdrive=self.test_gdrive,
            enable_discovery=False,
        )
        agent.start()
        try:
            dev = RemoteDevice(device_id="", name="Deck", host="127.0.0.1", port=agent.bound_port)
            client = RemoteAgentClient(dev)

            info = client.get_info()
            self.assertEqual(info["name"], "Steam Deck Test")
            self.assertFalse(info["pin_required"])

            # No PIN needed
            client.pair("")
            games = client.list_games()
            self.assertEqual(len(games), 1)
            self.assertEqual(games[0]["appid"], 123456)
            self.assertIn("header", games[0]["art_slots"])

            # Fetch remote artwork and verify cached file matches
            art_path = client.fetch_art("steam", 123456, "header")
            self.assertTrue(os.path.isfile(art_path))
            with open(art_path, "rb") as fh:
                self.assertEqual(fh.read(), b"\x89PNG\r\n\x1a\nFAKEPNG")
            os.unlink(art_path)

            matched = match_remote_games(self.local_game, games)
            self.assertEqual(len(matched), 1)
            self.assertEqual(matched[0][0]["appid"], 123456)

            # Remote saves inspection
            saves = client.get_saves("steam", 123456)
            self.assertTrue(any(l["matched"] for l in saves["locations"]))

            # Trigger remote backup
            bk = client.create_backup("steam", 123456, note="test remote")
            self.assertEqual(bk["total_files"], 1)
            self.assertEqual(len(client.list_backups("steam", 123456)), 1)

            # Download remote backup .zip to arbitrary local folder (even without local game)
            dl_dir = os.path.join(self.root, "any_local_folder")
            os.makedirs(dl_dir, exist_ok=True)
            saved_bk = client.download_backup_to_dir("steam", 123456, bk["id"], dl_dir)
            self.assertTrue(os.path.isfile(saved_bk))

            # Download live remote saves as .zip to arbitrary local folder
            saved_live = client.pull_zip_to_dir("steam", 123456, "Test Game", dl_dir)
            self.assertTrue(os.path.isfile(saved_live))

            # Push Google Drive credentials + token remotely to headless agent
            st0 = client.get_gdrive_status()
            self.assertFalse(st0["signed_in"])
            st1 = client.configure_gdrive(
                "deck-cid.apps.googleusercontent.com",
                "deck-sec",
                auto_upload=True,
                token={"access_token": "tok-1", "refresh_token": "ref-1", "expires_at": 9999999999, "user_email": "deck@example.com"},
            )
            self.assertTrue(st1["configured"])
            self.assertTrue(st1["signed_in"])
            self.assertEqual(st1["user_email"], "deck@example.com")
            self.assertTrue(st1["auto_upload"])
            st2 = client.configure_gdrive(auto_upload=False)
            self.assertFalse(st2["auto_upload"])
            client.signout_gdrive()
            self.assertFalse(client.get_gdrive_status()["signed_in"])

            # Push a saved backup .zip archive back onto the remote device
            push_bk_res = client.push_backup_archive(
                saved_bk,
                "steam",
                123456,
                remote_path=self.remote_save,
                clean_replace=False,
                safety_backup=False,
            )
            self.assertEqual(push_bk_res["files_copied"], 1)

            # Remote update check endpoint responds cleanly (mocked so CI tag checkouts stay offline/deterministic)
            from unittest.mock import patch
            from steam_save_finder.updater import UpdateInfo

            fake_info = UpdateInfo(
                available=False,
                mode="git",
                current_version="v1.3.0",
                latest_version="v1.3.0",
                summary="Up to date.",
                branch="main",
            )
            with patch("steam_save_finder.agent.check_for_updates", return_value=fake_info):
                upd = client.check_remote_update()
            self.assertIn("available", upd)
            self.assertIn("current_version", upd)

            # Delete remote backup
            del_res = client.delete_backup("steam", 123456, bk["id"])
            self.assertEqual(del_res["deleted"], bk["id"])
            self.assertEqual(len(client.list_backups("steam", 123456)), 0)

            # Regression test: re-zipped extracted save folder unwraps instead of nesting
            import shutil
            import zipfile

            rezip_path = os.path.join(self.root, "Test_Game_123456_20261217_195625.zip")
            with zipfile.ZipFile(rezip_path, "w") as zf:
                zf.writestr("Test_Game_123456_20261217_195625/deck_slot.sav", b"EDITED_MONEY_15000")
                zf.writestr("__MACOSX/Test_Game_123456_20261217_195625/._deck_slot.sav", b"junk")
            res_rezip = client.push_backup_archive(
                rezip_path,
                "steam",
                123456,
                remote_path=self.remote_save,
                clean_replace=True,
                safety_backup=False,
            )
            self.assertEqual(res_rezip["files_copied"], 1)
            with open(os.path.join(self.remote_save, "deck_slot.sav"), "rb") as fh:
                self.assertEqual(fh.read(), b"EDITED_MONEY_15000")
            self.assertFalse(os.path.exists(os.path.join(self.remote_save, "Test_Game_123456_20261217_195625")))

            # Regression test: re-zipped backup (<wrapper>/loc_0/... + backup_manifest.json) unwraps cleanly
            rezip_bk = os.path.join(self.root, "custom_name.zip")
            with zipfile.ZipFile(rezip_bk, "w") as zf:
                zf.writestr("outer_dir/loc_0/deck_slot.sav", b"FROM_WRAPPED_LOC0")
                zf.writestr("outer_dir/backup_manifest.json", b'{"format_version": 1}')
            res_loc = client.push_backup_archive(
                rezip_bk,
                "steam",
                123456,
                remote_path=self.remote_save,
                clean_replace=True,
                safety_backup=False,
            )
            self.assertEqual(res_loc["files_copied"], 1)
            with open(os.path.join(self.remote_save, "deck_slot.sav"), "rb") as fh:
                self.assertEqual(fh.read(), b"FROM_WRAPPED_LOC0")
            self.assertFalse(os.path.exists(os.path.join(self.remote_save, "backup_manifest.json")))

            # Regression test: arbitrary wrapper folder whose files match root files in dest_dir unwraps on agent
            rezip_arb = os.path.join(self.root, "arbitrary.zip")
            with zipfile.ZipFile(rezip_arb, "w") as zf:
                zf.writestr("my_edited_folder/deck_slot.sav", b"MATCHED_ROOT_FILE")
            res_arb = client.push_backup_archive(
                rezip_arb,
                "steam",
                123456,
                remote_path=self.remote_save,
                clean_replace=False,
                safety_backup=False,
            )
            self.assertEqual(res_arb["files_copied"], 1)
            with open(os.path.join(self.remote_save, "deck_slot.sav"), "rb") as fh:
                self.assertEqual(fh.read(), b"MATCHED_ROOT_FILE")
            self.assertFalse(os.path.exists(os.path.join(self.remote_save, "my_edited_folder")))

            # Regression test: genuine game subfolder (Slot1/) is preserved and NOT unwrapped
            slot_zip = os.path.join(self.root, "slot_backup.zip")
            with zipfile.ZipFile(slot_zip, "w") as zf:
                zf.writestr("Slot1/slot_data.sav", b"REAL_SUBFOLDER")
            res_slot = client.push_backup_archive(
                slot_zip,
                "steam",
                123456,
                remote_path=self.remote_save,
                clean_replace=False,
                safety_backup=False,
            )
            self.assertEqual(res_slot["files_copied"], 1)
            self.assertTrue(os.path.isfile(os.path.join(self.remote_save, "Slot1", "slot_data.sav")))
            # Restore original deck_slot.sav for the pull/push assertions below
            with open(os.path.join(self.remote_save, "deck_slot.sav"), "wb") as fh:
                fh.write(b"DECK_SAVE_V1")
            shutil.rmtree(os.path.join(self.remote_save, "Slot1"))

            # Pull saves from Deck -> local PC (with safety backup of PC save)
            pull_res = client.pull_to_folder(
                "steam",
                123456,
                self.local_game,
                self.local_save,
                self.local_backups,
                clean_replace=False,
                safety_backup=True,
            )
            self.assertEqual(pull_res.files_copied, 1)
            self.assertIsNotNone(pull_res.safety_backup)
            with open(os.path.join(self.local_save, "deck_slot.sav"), "rb") as fh:
                self.assertEqual(fh.read(), b"DECK_SAVE_V1")

            # Push saves from PC -> Deck (clean_replace + automatic Deck safety backup)
            push_res = client.push_folder(
                self.local_save,
                "steam",
                123456,
                remote_path=self.remote_save,
                clean_replace=True,
                safety_backup=True,
            )
            self.assertEqual(push_res["files_copied"], 2)
            self.assertTrue(bool(push_res["safety_backup"]))
            with open(os.path.join(self.remote_save, "pc_slot.sav"), "rb") as fh:
                self.assertEqual(fh.read(), b"PC_SAVE_V2")
        finally:
            agent.stop()

    def test_pin_protected_agent_enforces_auth(self):
        agent = AgentServer(
            host="127.0.0.1",
            port=0,
            require_pin=True,
            pin="654321",
            device_name="Locked Deck",
            config=self.cfg,
            scanner=self.scanner,
            manifest=self.manifest,
            backups=self.remote_backups,
            gdrive=self.test_gdrive,
            enable_discovery=False,
        )
        agent.start()
        try:
            dev = RemoteDevice(device_id="", name="Locked Deck", host="127.0.0.1", port=agent.bound_port)
            client = RemoteAgentClient(dev)

            info = client.get_info()
            self.assertTrue(info["pin_required"])

            # Unauthenticated request must fail
            with self.assertRaises(RemoteError):
                client.list_games()

            # Wrong PIN must fail
            with self.assertRaises(RemoteError):
                client.pair("000000")

            # Correct PIN succeeds and grants token
            tok = client.pair("654321")
            self.assertTrue(bool(tok))
            games = client.list_games()
            self.assertEqual(len(games), 1)
        finally:
            agent.stop()


if __name__ == "__main__":
    unittest.main()
