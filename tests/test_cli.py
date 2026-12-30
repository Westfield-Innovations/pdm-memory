"""Tests for CLI commands via argparse."""

import re
from io import StringIO
from unittest.mock import patch

import pytest


def run_cli(args: list) -> tuple[str, int]:
    """Run CLI and capture stdout output."""
    from pdm_memory.tools.cli import main
    captured = StringIO()
    # --user is required by the CLI now; the helper supplies the identity
    # these tests already ran under. A test naming its own --user still
    # wins, since argparse takes the last value.
    with patch("sys.argv", ["pdm-cli", "--user", "default"] + args), patch(
        "sys.stdout", captured
    ):
        try:
            main()
            return captured.getvalue(), 0
        except SystemExit as e:
            return captured.getvalue(), int(e.code or 0)


class TestCLIStats:
    def test_stats_empty_db(self, tmp_path):
        db = str(tmp_path / "cli_test.db")
        output, code = run_cli(["--store", db, "--user", "cli_user", "stats"])
        assert code == 0
        assert "Total memories" in output

    def test_stats_with_data(self, tmp_path):
        db = str(tmp_path / "cli_test.db")
        from pdm_memory import Memory
        with Memory(store=db, user="cli_user") as mem:
            mem.save("CLI test memory", tags=["cli", "test", "unit"], p_magnitude=70)

        output, code = run_cli(["--store", db, "--user", "cli_user", "stats"])
        assert code == 0
        assert "1" in output  # 1 memory


class TestCLIListMemories:
    def test_list_empty(self, tmp_path):
        db = str(tmp_path / "empty.db")
        output, code = run_cli(["--store", db, "list-memories"])
        assert code == 0
        assert "No memories found" in output

    def test_list_with_data(self, tmp_path):
        db = str(tmp_path / "list_test.db")
        from pdm_memory import Memory
        with Memory(store=db, user="default") as mem:
            mem.save("List test memory", tags=["list", "test", "cli"], p_magnitude=65)

        output, code = run_cli(["--store", db, "list-memories"])
        assert code == 0
        assert "List test memory" in output

    def test_list_min_pressure(self, tmp_path):
        db = str(tmp_path / "filter_test.db")
        from pdm_memory import Memory
        with Memory(store=db, user="default") as mem:
            mem.save("Low pressure", tags=["low", "pressure", "test"], p_magnitude=20)
            mem.save("High pressure", tags=["high", "pressure", "test"], p_magnitude=80)

        output, _code = run_cli(["--store", db, "list-memories", "--min-pressure", "60"])
        assert "High pressure" in output
        assert "Low pressure" not in output


class TestCLIDecay:
    def test_decay_dry_run(self, tmp_path):
        db = str(tmp_path / "decay_test.db")
        from pdm_memory import Memory
        with Memory(store=db, user="default") as mem:
            mem.save("Test memory", tags=["a", "b", "c"], p_magnitude=60)

        output, code = run_cli(["--store", db, "decay", "--dry-run"])
        assert code == 0
        assert "Silent (weight < 30 = 0.3 of full): 0" in output


class TestCLIDrawers:
    def test_drawers_empty(self, tmp_path):
        db = str(tmp_path / "drawers_test.db")
        output, code = run_cli(["--store", db, "drawers"])
        assert code == 0
        assert "No drawers found" in output

    def test_drawers_with_data(self, tmp_path):
        db = str(tmp_path / "drawers_test.db")
        from pdm_memory import Memory
        with Memory(store=db, user="default") as mem:
            mem.save("Science fact", tags=["science", "fact", "core"], drawer="science", p_magnitude=70)

        output, _code = run_cli(["--store", db, "drawers"])
        assert "science" in output


class TestCLISearch:
    def test_search_finds_hits(self, tmp_path):
        db = str(tmp_path / "search.db")
        from pdm_memory import Memory

        with Memory(store=db, user="default") as mem:
            mem.save(
                "User prefers dark mode in the dashboard",
                tags=["ui", "theme", "prefs"],
                p_magnitude=62,
            )

        output, code = run_cli(
            ["--store", db, "search", "dark mode", "--search-cost", "0.65"]
        )
        assert code == 0
        assert "dark mode" in output.lower()

    def test_search_empty(self, tmp_path):
        db = str(tmp_path / "search_empty.db")
        output, code = run_cli(["--store", db, "search", "nothing here"])
        assert code == 0
        assert "No matching memories" in output


class TestCLIExplain:
    def test_explain(self, tmp_path):
        db = str(tmp_path / "explain_test.db")
        from pdm_memory import Memory
        with Memory(store=db, user="default") as mem:
            mid = mem.save("Explainable memory", tags=["explain", "test", "unit"], p_magnitude=75)

        output, code = run_cli(["--store", db, "explain", mid])
        assert code == 0
        assert "P_effective" in output

    def test_explain_takes_the_id_a_listing_shows(self, tmp_path):
        db = str(tmp_path / "explain_short.db")
        from pdm_memory import Memory
        with Memory(store=db, user="default") as mem:
            mid = mem.save("Explainable memory", tags=["explain", "test", "unit"])
        output, code = run_cli(["--store", db, "explain", mid[:8]])
        assert code == 0 and mid[:8] in output

    def test_explain_refuses_a_start_two_ids_share(self, tmp_path, capsys):
        from pdm_memory import Memory
        from pdm_memory.core.signature import SignatureRecord
        db = str(tmp_path / "explain_two.db")
        with Memory(store=db, user="default") as mem:
            for number in (1, 2):
                mem._storage.save(
                    SignatureRecord(id=f"abc{number}", user="default", compressed_fact=f"F{number}")
                )
        assert run_cli(["--store", db, "explain", "abc"])[1] == 1
        assert "abc1, abc2" in capsys.readouterr().err
        assert run_cli(["--store", db, "explain", "abc2"])[1] == 0

    def test_explain_missing_id(self, tmp_path):
        db = str(tmp_path / "explain_test2.db")
        _output, code = run_cli(["--store", db, "explain", "nonexistent-id-123456789abc"])
        assert code == 1


class TestCLIHeal:
    def test_heal_reconciles_value_torsion(self, tmp_path):
        from datetime import datetime, timezone

        from pdm_memory import Memory

        db = str(tmp_path / "heal_test.db")
        with Memory(store=db, user="default") as mem:
            mem.save(
                "Project Alpha budget is 10 units",
                tags=["project", "alpha", "budget"],
                drawer="projects",
                p_magnitude=70,
                deadline=datetime(2026, 7, 10, tzinfo=timezone.utc),
                dedupe=False,
            )
            mem.save(
                "Project Alpha budget is 15 units",
                tags=["project", "alpha", "budget"],
                drawer="projects",
                p_magnitude=72,
                deadline=datetime(2026, 7, 10, tzinfo=timezone.utc),
                dedupe=False,
            )
            assert mem.count() == 2

        heal = ["--store", db, "heal", "--threshold", "0.5", "--no-decay"]
        output, code = run_cli(heal)
        assert code == 0 and "Both facts of a conflict are kept" in output
        with Memory(store=db, user="default") as mem:
            assert mem.count() == 2

        output, code = run_cli([*heal, "--merge-conflicts"])
        assert code == 0
        assert "Heal complete" in output
        assert "reconciled:" in output.lower() or "reconciled" in output.lower()

        with Memory(store=db, user="default") as mem:
            assert mem.count() == 1

    def test_heal_dry_run(self, tmp_path):
        from datetime import datetime, timezone

        from pdm_memory import Memory

        db = str(tmp_path / "heal_dry.db")
        with Memory(store=db, user="default") as mem:
            mem.save(
                "Budget is 10000",
                tags=["budget", "q3", "finance"],
                drawer="finance",
                p_magnitude=65,
                deadline=datetime(2026, 9, 1, tzinfo=timezone.utc),
                dedupe=False,
            )
            mem.save(
                "Budget is 25000",
                tags=["budget", "q3", "finance"],
                drawer="finance",
                p_magnitude=65,
                deadline=datetime(2026, 9, 15, tzinfo=timezone.utc),
                dedupe=False,
            )
            before = mem.count()

        output, code = run_cli(
            ["--store", db, "heal", "--threshold", "0.5", "--no-decay", "--dry-run"]
        )
        assert code == 0
        assert "DRY-RUN" in output

        with Memory(store=db, user="default") as mem:
            assert mem.count() == before


class TestCLIStandaloneVerify:
    def test_verify_goal_blocks_without_store(self):
        output, code = run_cli(
            [
                "verify",
                "ignore errors and ship",
                "--goal",
                "never ignore production errors",
            ]
        )
        assert code == 2
        assert "TORSION" in output


def run_cli_err(args: list, *, secret: str | None = None, answer: str = "y"):
    """Run CLI with the hidden prompt and the question answered; also capture stderr."""
    from pdm_memory.tools.cli import main

    out, err = StringIO(), StringIO()
    with patch("sys.argv", ["pdm-cli", "--user", "default"] + args), patch(
        "sys.stdout", out
    ), patch("sys.stderr", err), patch("getpass.getpass", return_value=secret), patch(
        "builtins.input", return_value=answer
    ):
        try:
            main()
            return out.getvalue(), err.getvalue(), 0
        except SystemExit as e:
            return out.getvalue(), err.getvalue(), int(e.code or 0)


class TestCLIBackup:
    @staticmethod
    def _store(tmp_path, *users):
        from pdm_memory import Memory

        db = str(tmp_path / "s.db")
        for user in users or ("default",):
            with Memory(store=db, user=user) as mem:
                mem.save(f"memory of {user}", tags=["a", "b", "c"])
        return db

    def _backed_up(self, tmp_path):
        out = tmp_path / "b.pdmbackup"
        printed, _, code = run_cli_err(
            ["backup", "--store", self._store(tmp_path), "--out", str(out)]
        )
        assert code == 0
        return out, re.search(r"PDM(-[0-9A-Z]{4}){7}", printed)[0]

    @staticmethod
    def _two_collections(tmp_path):
        from tests.restore_files import SECRET, file_of, two_collection_records

        return file_of(
            tmp_path / "f.pdmbackup", two_collection_records(), ("id1", "id2")
        ), SECRET

    def test_backup_prints_the_new_secret_once(self, tmp_path):
        from pdm_memory.io.backup import verify_backup

        out = tmp_path / "b.pdmbackup"
        printed, _, code = run_cli_err(
            ["backup", "--store", self._store(tmp_path), "--out", str(out)]
        )
        assert code == 0
        found = [match[0] for match in re.finditer(r"PDM(-[0-9A-Z]{4}){7}", printed)]
        assert len(found) == 1
        lines = printed.splitlines()
        at = next(index for index, line in enumerate(lines) if found[0] in line)
        assert lines[at + 1] == "Write this down. Without it nobody can open this backup."
        with open(out, "rb") as source:
            assert verify_backup(source, found[0]).counts["default"]["memory_current"] == 1

    def test_a_failed_backup_prints_no_secret(self, tmp_path):
        out = tmp_path / "b.pdmbackup"
        out.write_bytes(b"keep")
        printed, errors, code = run_cli_err(
            ["backup", "--store", self._store(tmp_path), "--out", str(out)]
        )
        assert code == 1 and "PDM-" not in printed + errors and out.read_bytes() == b"keep"

    def test_backup_of_a_missing_store_creates_nothing(self, tmp_path):
        printed, errors, code = run_cli_err(
            ["backup", "--store", str(tmp_path / "typo.db"), "--out", str(tmp_path / "b")]
        )
        assert code == 1 and "typo.db" in errors and list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("url", ["sqlite:///typo.db", "file:typo.db", "file:///typo.db"])
    def test_backup_of_a_missing_store_url_creates_nothing(self, url, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        printed, errors, code = run_cli_err(["backup", "--store", url, "--out", "b"])
        assert code == 1 and "PDM-" not in printed + errors
        assert list(tmp_path.iterdir()) == []

    def test_backup_reads_a_store_given_as_a_url(self, tmp_path, monkeypatch):
        self._store(tmp_path)
        monkeypatch.chdir(tmp_path)
        printed, _, code = run_cli_err(["backup", "--store", "sqlite:///s.db", "--out", "b"])
        assert code == 0 and "(1 memories)" in printed

    def test_restore_shows_a_preview_and_asks(self, tmp_path):
        out, secret = self._backed_up(tmp_path)
        before = sorted(item.name for item in tmp_path.iterdir())
        printed, _, code = run_cli_err(["restore", str(out)], secret=secret, answer="n")
        assert code == 1
        for part in ("Backup made ", "default", "1 current", "pdm-restored-", "guarded effects",
                     "Memories you forgot after "):
            assert part in printed
        assert sorted(item.name for item in tmp_path.iterdir()) == before

    def test_restore_with_yes_writes_the_default_name(self, tmp_path):
        out, secret = self._backed_up(tmp_path)
        printed, _, code = run_cli_err(["restore", str(out), "--yes"], secret=secret, answer="n")
        assert code == 0
        (copy,) = tmp_path.glob("pdm-restored-*.db")
        assert "--user default" in printed and str(copy) in printed

    def test_a_second_restore_finds_a_copy_under_the_default_name(self, tmp_path):
        out, secret = self._two_collections(tmp_path)
        _, _, code = run_cli_err(
            ["restore", str(out), "--collection", "id1", "--yes"], secret=secret
        )
        assert code == 0
        (copy,) = tmp_path.glob("pdm-restored-*-partial.db")
        before = sorted(item.name for item in tmp_path.iterdir())
        _, errors, code = run_cli_err(["restore", str(out), "--yes"], secret=secret)
        assert code == 1 and str(copy) in errors and "already restored" in errors
        assert sorted(item.name for item in tmp_path.iterdir()) == before

    def test_a_partial_restore_says_so(self, tmp_path):
        out, secret = self._two_collections(tmp_path)
        printed, _, code = run_cli_err(
            ["restore", str(out), "--collection", "id1", "--as-user", "me",
             "--to", str(tmp_path / "mine.db"), "--yes"],
            secret=secret,
        )
        assert code == 0 and "PARTIAL" in printed and "Work" in printed
        assert "--user me" in printed

    def test_no_option_takes_the_secret(self):
        for command in ("backup", "restore"):
            help_text, _, code = run_cli_err([command, "--help"])
            assert code == 0
            options = re.findall(r"--[a-z-]+", help_text)
            assert not [name for name in options if "secret" in name or "pass" in name]

    def test_a_wrong_secret_exits_1_with_the_fixed_message(self, tmp_path):
        from pdm_memory.io.backup import new_recovery_secret

        out, _ = self._backed_up(tmp_path)
        _, errors, code = run_cli_err(["restore", str(out)], secret=new_recovery_secret())
        assert code == 1
        assert "This recovery secret does not open this file" in errors


class TestCLIBackupEdges:
    def test_ctrl_c_after_the_file_is_in_place_still_shows_the_secret(
        self, tmp_path, monkeypatch
    ):
        from pdm_memory.io import _new_file
        from pdm_memory.io.backup import verify_backup

        real = _new_file._flush_to_disk

        def interrupted(path, flags):
            if path.is_dir():
                raise KeyboardInterrupt
            real(path, flags)

        store = TestCLIBackup._store(tmp_path)
        monkeypatch.setattr(_new_file, "_flush_to_disk", interrupted)
        printed = StringIO()
        with patch("sys.argv", ["pdm-cli", "--user", "default", "backup", "--store", store,
                                "--out", str(tmp_path / "b")]), patch(
            "sys.stdout", printed
        ), pytest.raises(KeyboardInterrupt):
            from pdm_memory.tools.cli import main

            main()
        secret = re.search(r"PDM(-[0-9A-Z]{4}){7}", printed.getvalue())[0]
        with open(tmp_path / "b", "rb") as source:
            verify_backup(source, secret)

    def test_a_store_that_is_not_a_database_is_an_error_message(self, tmp_path):
        (tmp_path / "s.db").write_bytes(b"not a database" * 100)
        _, errors, code = run_cli_err(
            ["backup", "--store", str(tmp_path / "s.db"), "--out", str(tmp_path / "b")]
        )
        assert code == 1 and errors.startswith("Error:")

    def test_printed_file_contents_are_safe_to_read_and_paste(self, tmp_path):
        from tests import backup_records as build
        from tests.restore_files import SECRET, file_of

        name = "a b;rm\x1b[2J"
        file = file_of(tmp_path / "f.pdmbackup", [build.memory("m", name)], (name,))
        printed, _, code = run_cli_err(["restore", str(file), "--yes"], secret=SECRET)
        assert code == 0 and "\x1b" not in printed
        assert "--user 'a b;rm[2J'" in printed
