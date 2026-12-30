"""CLI coverage for cron ``--jitter-seconds`` (R-05 residual).

Exercises ``intellect cron create/edit/list`` through
``intellect_cli.cron.cron_command`` against an isolated cron store, plus the
real ``intellect_cli.main`` argparse wiring (the parser is captured before
any subcommand runs).
"""

from __future__ import annotations

import argparse
from argparse import Namespace

import pytest

from cron.jobs import create_job, get_job, list_jobs
from intellect_cli.cron import cron_command

_OMIT = object()


@pytest.fixture()
def cron_home(tmp_path, monkeypatch):
    """Isolated Intellect home + cron store; never touches ~/.intellect."""
    home = tmp_path / "intellect-home"
    home.mkdir()
    cron_dir = tmp_path / "cron"
    cron_dir.mkdir()
    monkeypatch.setenv("INTELLECT_HOME", str(home))
    monkeypatch.setattr("cron.jobs.CRON_DIR", cron_dir)
    monkeypatch.setattr("cron.jobs.JOBS_FILE", cron_dir / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", cron_dir / "output")
    return tmp_path


def _create_args(*, jitter=_OMIT, **overrides):
    args = dict(
        cron_command="create",
        schedule="0 9 * * *",
        prompt="digest",
        name="Jitter Job",
        deliver=None,
        repeat=None,
        skill=None,
        skills=None,
        script=None,
        workdir=None,
        profile=None,
        no_agent=False,
    )
    if jitter is not _OMIT:
        args["jitter_seconds"] = jitter
    args.update(overrides)
    return Namespace(**args)


def _edit_args(job_id, *, jitter=_OMIT, **overrides):
    args = dict(
        cron_command="edit",
        job_id=job_id,
        schedule=None,
        prompt=None,
        name=None,
        deliver=None,
        repeat=None,
        skill=None,
        skills=None,
        add_skills=None,
        remove_skills=None,
        clear_skills=False,
        script=None,
        workdir=None,
        profile=None,
        no_agent=None,
    )
    if jitter is not _OMIT:
        args["jitter_seconds"] = jitter
    args.update(overrides)
    return Namespace(**args)


class TestCronCreateJitter:
    def test_create_with_jitter_persists_and_prints(self, cron_home, capsys):
        pytest.importorskip("croniter")
        rc = cron_command(_create_args(jitter=300))
        assert rc == 0

        jobs = list_jobs()
        assert len(jobs) == 1
        assert jobs[0]["jitter_seconds"] == 300

        out = capsys.readouterr().out
        assert "Created job" in out
        assert "Jitter: 300s" in out

    def test_create_zero_jitter_omits_stored_field_and_prints_none(
        self, cron_home, capsys
    ):
        pytest.importorskip("croniter")
        rc = cron_command(_create_args(jitter=0))
        assert rc == 0

        jobs = list_jobs()
        assert len(jobs) == 1
        assert "jitter_seconds" not in jobs[0]

        out = capsys.readouterr().out
        assert "Created job" in out
        assert "Jitter: none" in out

    def test_create_without_jitter_flag_is_unchanged(self, cron_home, capsys):
        pytest.importorskip("croniter")
        # Existing callers construct a Namespace without the new attribute;
        # argparse users pass jitter_seconds=None when the flag is omitted.
        rc_legacy = cron_command(_create_args(jitter=_OMIT, name="legacy"))
        rc_explicit_none = cron_command(
            _create_args(jitter=None, name="explicit-none")
        )
        assert rc_legacy == 0
        assert rc_explicit_none == 0

        jobs = list_jobs()
        assert len(jobs) == 2
        assert all("jitter_seconds" not in job for job in jobs)

        out = capsys.readouterr().out
        assert "Created job" in out
        assert "Jitter:" not in out

    @pytest.mark.parametrize("bad", [-1, 3601])
    def test_create_invalid_jitter_is_rejected_without_saving(
        self, cron_home, capsys, bad
    ):
        pytest.importorskip("croniter")
        rc = cron_command(_create_args(jitter=bad))
        assert rc == 1

        assert list_jobs() == []
        out = capsys.readouterr().out
        assert "Failed to create job" in out
        assert "jitter_seconds" in out


class TestCronEditJitter:
    def test_edit_sets_preserves_and_clears_jitter(self, cron_home, capsys):
        pytest.importorskip("croniter")
        job = create_job(prompt="digest", schedule="0 9 * * *")

        # Set.
        rc = cron_command(_edit_args(job["id"], jitter=120, name="Edited"))
        assert rc == 0
        stored = get_job(job["id"])
        assert stored["jitter_seconds"] == 120
        assert stored["name"] == "Edited"
        out = capsys.readouterr().out
        assert "Updated job" in out
        assert "Jitter: 120s" in out

        # Omitted (legacy Namespace) leaves the value untouched.
        rc = cron_command(_edit_args(job["id"], name="Renamed"))
        assert rc == 0
        stored = get_job(job["id"])
        assert stored["jitter_seconds"] == 120
        assert stored["name"] == "Renamed"
        out = capsys.readouterr().out
        assert "Jitter: 120s" in out

        # Explicit None is also "leave unchanged".
        rc = cron_command(_edit_args(job["id"], jitter=None, name="Renamed Again"))
        assert rc == 0
        assert get_job(job["id"])["jitter_seconds"] == 120
        capsys.readouterr()

        # 0 clears the stored field.
        rc = cron_command(_edit_args(job["id"], jitter=0))
        assert rc == 0
        stored = get_job(job["id"])
        assert "jitter_seconds" not in stored
        out = capsys.readouterr().out
        assert "Jitter: none" in out

        # Omitted after clearing keeps the job clean and its output unchanged.
        rc = cron_command(_edit_args(job["id"], name="Final"))
        assert rc == 0
        stored = get_job(job["id"])
        assert "jitter_seconds" not in stored
        assert stored["name"] == "Final"
        out = capsys.readouterr().out
        assert "Jitter:" not in out

    def test_edit_omitted_jitter_on_clean_job_output_unchanged(
        self, cron_home, capsys
    ):
        pytest.importorskip("croniter")
        job = create_job(prompt="digest", schedule="0 9 * * *")
        rc = cron_command(_edit_args(job["id"], name="Only Name"))
        assert rc == 0
        stored = get_job(job["id"])
        assert stored["name"] == "Only Name"
        assert "jitter_seconds" not in stored
        out = capsys.readouterr().out
        assert "Updated job" in out
        assert "Jitter:" not in out

    @pytest.mark.parametrize("bad", [-1, 3601])
    def test_edit_invalid_jitter_is_rejected_and_preserves_existing(
        self, cron_home, capsys, bad
    ):
        pytest.importorskip("croniter")
        job = create_job(
            prompt="digest",
            schedule="0 9 * * *",
            name="Original",
            jitter_seconds=300,
        )

        rc = cron_command(
            _edit_args(job["id"], jitter=bad, name="Should Not Apply")
        )
        assert rc == 1

        stored = get_job(job["id"])
        assert stored["jitter_seconds"] == 300
        assert stored["name"] == "Original"
        out = capsys.readouterr().out
        assert "Failed to update job" in out
        assert "jitter_seconds" in out

    def test_edit_invalid_jitter_does_not_create_field(self, cron_home, capsys):
        pytest.importorskip("croniter")
        job = create_job(prompt="digest", schedule="0 9 * * *")
        rc = cron_command(_edit_args(job["id"], jitter=3601))
        assert rc == 1
        assert "jitter_seconds" not in get_job(job["id"])
        out = capsys.readouterr().out
        assert "Failed to update job" in out


@pytest.fixture()
def no_gateway(monkeypatch):
    """Keep cron_list deterministic and offline (no process scan/warning)."""
    import intellect_cli.gateway as gateway_cli

    monkeypatch.setattr(gateway_cli, "find_gateway_pids", lambda *a, **k: [])


class TestCronListJitter:
    def test_list_shows_jitter_for_configured_job(self, cron_home, no_gateway, capsys):
        pytest.importorskip("croniter")
        create_job(
            prompt="digest with jitter",
            schedule="0 9 * * *",
            name="With jitter",
            jitter_seconds=300,
        )
        create_job(
            prompt="digest without jitter",
            schedule="0 9 * * *",
            name="No jitter",
        )

        rc = cron_command(Namespace(cron_command="list"))
        assert rc == 0
        out = capsys.readouterr().out
        assert "With jitter" in out
        assert "No jitter" in out
        assert "Jitter:    300s" in out
        assert out.count("Jitter:") == 1

    def test_list_omits_jitter_for_jobs_without_it(
        self, cron_home, no_gateway, capsys
    ):
        pytest.importorskip("croniter")
        create_job(prompt="digest", schedule="0 9 * * *", name="Plain")
        rc = cron_command(Namespace(cron_command="list"))
        assert rc == 0
        out = capsys.readouterr().out
        assert "Plain" in out
        assert "Jitter:" not in out


class TestArgparseJitterWiring:
    @pytest.fixture()
    def cli_parser(self, monkeypatch):
        """Build the real ``intellect`` parser from ``main()`` without executing."""
        import intellect_cli.main as cli_main

        captured = {}
        real_parse_args = argparse.ArgumentParser.parse_args

        class _ParserCaptured(Exception):
            pass

        def _capture(self, args=None, namespace=None):
            captured["parser"] = self
            raise _ParserCaptured()

        monkeypatch.setattr(argparse.ArgumentParser, "parse_args", _capture)
        try:
            with pytest.raises(_ParserCaptured):
                cli_main.main()
        finally:
            monkeypatch.setattr(
                argparse.ArgumentParser, "parse_args", real_parse_args
            )
        return captured["parser"]

    def test_create_flag_is_parsed_and_reaches_job(
        self, cron_home, cli_parser, capsys
    ):
        pytest.importorskip("croniter")
        args = cli_parser.parse_args(
            ["cron", "create", "0 9 * * *", "digest", "--jitter-seconds", "300"]
        )
        assert args.command == "cron"
        assert args.cron_command == "create"
        assert args.jitter_seconds == 300
        assert callable(args.func)

        rc = cron_command(args)
        assert rc == 0
        jobs = list_jobs()
        assert len(jobs) == 1
        assert jobs[0]["jitter_seconds"] == 300
        out = capsys.readouterr().out
        assert "Jitter: 300s" in out

    def test_create_flag_omitted_defaults_to_none(
        self, cron_home, cli_parser, capsys
    ):
        pytest.importorskip("croniter")
        args = cli_parser.parse_args(["cron", "create", "0 9 * * *", "digest"])
        assert args.jitter_seconds is None

        rc = cron_command(args)
        assert rc == 0
        jobs = list_jobs()
        assert len(jobs) == 1
        assert "jitter_seconds" not in jobs[0]
        out = capsys.readouterr().out
        assert "Jitter:" not in out

    def test_edit_flag_sets_and_clears_jitter(self, cron_home, cli_parser, capsys):
        pytest.importorskip("croniter")
        job = create_job(
            prompt="digest", schedule="0 9 * * *", jitter_seconds=300
        )

        args = cli_parser.parse_args(
            ["cron", "edit", job["id"], "--jitter-seconds", "0"]
        )
        assert args.cron_command == "edit"
        assert args.jitter_seconds == 0
        rc = cron_command(args)
        assert rc == 0
        assert "jitter_seconds" not in get_job(job["id"])
        out = capsys.readouterr().out
        assert "Jitter: none" in out

        args = cli_parser.parse_args(
            ["cron", "edit", job["id"], "--jitter-seconds", "45"]
        )
        assert args.jitter_seconds == 45
        assert cron_command(args) == 0
        assert get_job(job["id"])["jitter_seconds"] == 45
        capsys.readouterr()

        # Omitted flag + another edit: jitter is preserved.
        args = cli_parser.parse_args(
            ["cron", "edit", job["id"], "--name", "Renamed"]
        )
        assert args.jitter_seconds is None
        assert cron_command(args) == 0
        stored = get_job(job["id"])
        assert stored["jitter_seconds"] == 45
        assert stored["name"] == "Renamed"
        out = capsys.readouterr().out
        assert "Jitter: 45s" in out

    def test_non_integer_flag_rejected_by_argparse(self, cli_parser):
        with pytest.raises(SystemExit) as exc:
            cli_parser.parse_args(
                ["cron", "create", "0 9 * * *", "digest", "--jitter-seconds", "abc"]
            )
        assert exc.value.code == 2

    @pytest.mark.parametrize("raw", ["-1", "3601"])
    def test_out_of_range_flag_parsed_then_rejected_by_cli(
        self, cron_home, cli_parser, capsys, raw
    ):
        pytest.importorskip("croniter")
        args = cli_parser.parse_args(
            ["cron", "create", "0 9 * * *", "digest", "--jitter-seconds", raw]
        )
        assert args.jitter_seconds == int(raw)

        rc = cron_command(args)
        assert rc == 1
        assert list_jobs() == []
        out = capsys.readouterr().out
        assert "Failed to create job" in out
        assert "jitter_seconds" in out
