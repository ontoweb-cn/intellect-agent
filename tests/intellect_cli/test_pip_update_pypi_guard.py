"""RL-03: the pip update path must not upgrade when PyPI cannot answer.

`_cmd_update_pip` previously built and ran the package-manager upgrade
command unconditionally. The `intellect-agent` package is not published to
PyPI, so for installs that fell into the bare "pip" bucket the command could
only fail noisily (or touch the wrong copy). The guard: `check_via_pypi()`
returning None blocks ALL upgrade commands; a resolvable state (0 or 1)
keeps the historical behaviour (RL-02 ruling: "返回新版本号时行为与现状一致").
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest


class TestPipUpdatePyPIGuard:
    @patch("subprocess.run")
    def test_unresolvable_pypi_state_blocks_every_upgrade_command(self, mock_run):
        from intellect_cli.main import _cmd_update_pip

        with (
            patch("intellect_cli.banner.check_via_pypi", return_value=None),
            patch("shutil.which", return_value="/usr/bin/uv"),
            patch("intellect_cli.config.is_uv_tool_install", return_value=False),
        ):
            with pytest.raises(SystemExit) as exc_info:
                _cmd_update_pip(SimpleNamespace())

        assert exc_info.value.code == 1
        mock_run.assert_not_called()

    @patch("subprocess.run")
    def test_guard_message_points_at_the_source_alternative(self, mock_run, capsys):
        from intellect_cli.main import _cmd_update_pip

        with (
            patch("intellect_cli.banner.check_via_pypi", return_value=None),
            patch("shutil.which", return_value=None),
            patch("intellect_cli.config.is_uv_tool_install", return_value=False),
        ):
            with pytest.raises(SystemExit):
                _cmd_update_pip(SimpleNamespace())

        out = capsys.readouterr().out
        assert "not published to PyPI" in out
        assert "intellect update" in out

    @patch("subprocess.run")
    def test_resolvable_state_keeps_the_historical_upgrade(self, mock_run):
        """check_via_pypi() == 0 (already current) still runs the upgrade —
        same as before the guard, per the RL-03 ruling."""
        from intellect_cli.main import _cmd_update_pip

        mock_run.return_value = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with (
            patch("intellect_cli.banner.check_via_pypi", return_value=0),
            patch("shutil.which", return_value="/usr/bin/uv"),
            patch("intellect_cli.config.is_uv_tool_install", return_value=False),
        ):
            _cmd_update_pip(SimpleNamespace())

        assert mock_run.call_args_list[0][0][0][:3] == ["/usr/bin/uv", "pip", "install"]


class TestRecommendedCommandRouting:
    def test_uv_tool_install_keeps_the_direct_command(self):
        from intellect_cli import config

        with patch.object(config, "is_uv_tool_install", return_value=True):
            assert (
                config.recommended_update_command_for_method("pip")
                == "uv tool upgrade intellect-agent"
            )

    def test_every_other_pip_classification_routes_to_intellect_update(self):
        from intellect_cli import config

        with patch.object(config, "is_uv_tool_install", return_value=False):
            assert (
                config.recommended_update_command_for_method("pip")
                == "intellect update"
            )
