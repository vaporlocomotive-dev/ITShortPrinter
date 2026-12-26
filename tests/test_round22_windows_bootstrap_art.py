import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
SRC_DIR = PROJECT_ROOT / "src"
for p in (str(SCRIPTS_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import _bootstrap  # noqa: E402
import art  # noqa: E402


class Round22WindowsBootstrapArtTests(unittest.TestCase):
    def test_bootstrap_project_root_ignores_empty_or_whitespace_override(self):
        with patch.dict(os.environ, {"MONEYPRINTER_ROOT": "   "}, clear=False):
            self.assertEqual(_bootstrap.project_root(), PROJECT_ROOT.resolve())

    def test_art_print_banner_reads_utf8_and_handles_missing_or_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            with patch.object(art, "ROOT_DIR", str(tmp)):
                # Missing banner.txt should not raise
                art.print_banner()

                assets = tmp / "assets"
                assets.mkdir()
                banner = assets / "banner.txt"
                banner.write_text("배너 UTF-8 OK", encoding="utf-8")
                with patch("builtins.print") as mock_print:
                    art.print_banner()
                mock_print.assert_called_once()
                self.assertIn("배너 UTF-8 OK", mock_print.call_args.args[0])

                banner.write_bytes(b"\xff\xfe\x00invalid")
                with patch("builtins.print") as mock_print_bad:
                    art.print_banner()
                mock_print_bad.assert_not_called()

    def test_windows_scripts_hardening_guards(self):
        setup_ps1 = (SCRIPTS_DIR / "setup_local_windows.ps1").read_text(encoding="utf-8")
        self.assertIn('$VenvDir.StartsWith("-")', setup_ps1)
        self.assertIn("Specified -Python", setup_ps1)
        self.assertIn("Failed to bootstrap pip with ensurepip", setup_ps1)
        self.assertIn("containing a linked path", setup_ps1)
        self.assertIn("if ($magickPath -and -not $config.imagemagick_path)", setup_ps1)
        self.assertIn("[System.IO.File]::Replace($tempConfigPath, $ConfigPath, $null)", setup_ps1)
        self.assertIn('$env:PYTHONUTF8 = "1"', setup_ps1)

        job_ps1 = (SCRIPTS_DIR / "run_two_hour_short_job_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("#Requires -Version 5.1", job_ps1)
        self.assertNotIn("Tee-Object", job_ps1)
        self.assertIn("[System.IO.StreamWriter]::new($LogPath, $false, $utf8NoBom)", job_ps1)
        self.assertIn("$global:LASTEXITCODE = 0", job_ps1)
        self.assertIn("if ($null -eq $LASTEXITCODE -or $LASTEXITCODE -eq 0)", job_ps1)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell syntax check is Windows-only")
    def test_windows_powershell_scripts_parse_cleanly(self):
        for name in ("setup_local_windows.ps1", "run_two_hour_short_job_windows.ps1"):
            script_path = SCRIPTS_DIR / name
            cmd = [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                (
                    "$errors = $null; "
                    f"[void][System.Management.Automation.Language.Parser]::ParseFile('{script_path}', [ref]$null, [ref]$errors); "
                    "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }"
                ),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual(proc.returncode, 0, f"{name} parse errors: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
