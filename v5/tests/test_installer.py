"""Тесты движка установки NO ITMO v5 (случайный скин без повторов, реальная распаковка, сохранение конфига, ярлыки)."""

from __future__ import annotations

import json
import random
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "installer") not in sys.path:
    sys.path.insert(0, str(ROOT / "installer"))

import install_engine as eng  # noqa: E402


class TestInstallerEngine(unittest.TestCase):
    def test_random_skin_never_repeats_consecutively_and_covers_all_three(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / ".installer_state.json"
            rng = random.Random(1337)
            drops = [eng.pick_random_skin(state_path=state_path, rng=rng) for _ in range(30)]

            self.assertEqual(set(drops), set(eng.SKINS), "Все 3 скина должны выпадать")
            for a, b in zip(drops, drops[1:]):
                self.assertNotEqual(a, b, "Два запуска подряд не должны выдавать один и тот же скин")

            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["last_skin"], drops[-1])
            self.assertEqual(saved["launches"], 30)

    def test_install_from_zip_creates_files_applies_theme_and_preserves_existing_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            payload_zip = tmp_p / "payload.zip"
            fake_exe_bytes = b"NO_ITMO_FAKE_BINARY_" * 4096
            default_cfg = {"connection_mode": "server", "license_key": "", "ui": {"theme": "dark"}}
            with zipfile.ZipFile(payload_zip, "w") as zf:
                zf.writestr("RuntimeBroker.exe", fake_exe_bytes)
                zf.writestr("noitmo_config.json", json.dumps(default_cfg))
                zf.writestr("README.txt", "NO ITMO v5 README")

            install_dir = tmp_p / "InstallTarget"
            desktop_dir = tmp_p / "Desktop"
            start_dir = tmp_p / "StartMenu"
            events: list[float] = []

            # 1. Свежая установка в светлой теме
            res1 = eng.run_installation(
                install_dir,
                create_desktop_shortcut=True,
                create_start_shortcut=True,
                register_windows_app=False,
                chosen_theme="light",
                payload_override=("zip", payload_zip),
                desktop_dir_override=desktop_dir,
                start_menu_override=start_dir,
                on_progress=lambda p, _t, _d: events.append(p),
            )
            self.assertTrue(res1.exe_path.is_file())
            self.assertEqual(res1.bytes_written, len(fake_exe_bytes))
            self.assertFalse(res1.preserved_existing_config)
            self.assertGreaterEqual(len(events), 5)
            self.assertAlmostEqual(events[-1], 1.0)

            cfg_after_fresh = json.loads((install_dir / "noitmo_config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg_after_fresh["ui"]["theme"], "light")
            self.assertTrue((install_dir / "README.txt").is_file())
            self.assertTrue((install_dir / "uninstall.cmd").is_file())
            if sys.platform == "win32":
                self.assertIsNotNone(res1.desktop_shortcut)
                self.assertTrue(res1.desktop_shortcut.is_file())
                self.assertIsNotNone(res1.start_shortcut)
                self.assertTrue(res1.start_shortcut.is_file())

            # 2. Повторная установка / обновление НЕ затирает сохранённый логин и ключ!
            user_cfg = {"connection_mode": "server", "license_key": "SL-KEEP-ME-1234", "tg_username": "scandal099", "ui": {"theme": "dark"}}
            (install_dir / "noitmo_config.json").write_text(json.dumps(user_cfg), encoding="utf-8")

            res2 = eng.run_installation(
                install_dir,
                create_desktop_shortcut=False,
                create_start_shortcut=False,
                register_windows_app=False,
                chosen_theme="light",
                payload_override=("zip", payload_zip),
                desktop_dir_override=desktop_dir,
                start_menu_override=start_dir,
            )
            self.assertTrue(res2.preserved_existing_config)
            cfg_after_upgrade = json.loads((install_dir / "noitmo_config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg_after_upgrade["license_key"], "SL-KEEP-ME-1234")
            self.assertEqual(cfg_after_upgrade["tg_username"], "scandal099")

    def test_baked_sprites_all_exist_and_nonempty(self) -> None:
        baked_dir = ROOT / "installer" / "baked"
        self.assertTrue((baked_dir / "metrics.json").is_file())
        metrics = json.loads((baked_dir / "metrics.json").read_text(encoding="utf-8"))
        for key in (
            "woman_recline",
            "ak_stencil",
            "woman_kneel",
            "bullet_rifle",
            "bullet_pistol",
            "stars_noir",
            "stars_zine",
            "ak_scribble",
            "parental_stamp",
            "kitten",
            "hamster",
        ):
            self.assertIn(key, metrics)
            self.assertTrue((baked_dir / f"{key}_dark.png").is_file())
            self.assertTrue((baked_dir / f"{key}_light.png").is_file())
            self.assertGreater((baked_dir / f"{key}_dark.png").stat().st_size, 80)


if __name__ == "__main__":
    unittest.main()
