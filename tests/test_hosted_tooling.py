"""Hosted provisioning helper: input validation, rendered unit/proxy config, pointer switching."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "ttros_hosted", Path(__file__).resolve().parents[1] / "scripts/core_deploy/hosted/ttros_hosted.py")
hosted = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hosted)


@pytest.mark.parametrize("host", ["localhost", "https://a.example.com", "A.example.com", "a.example.com:443", "a..com", ""])
def test_host_must_be_a_bare_lowercase_dns_name(host):
    assert not hosted.HOST.fullmatch(host)


def test_unit_never_carries_credentials_and_is_sandboxed():
    unit = hosted.UNIT.format(slug="acme", user="operator", root="/srv/ttros", home="/home/operator")
    assert "API_KEY" not in unit and "OPENAI" not in unit
    assert "NoNewPrivileges=yes" in unit and "ProtectSystem=strict" in unit
    assert "--password-file /srv/ttros/secrets/core_password" in unit


def test_caddy_forwards_to_loopback_only():
    assert "reverse_proxy 127.0.0.1:8010" in hosted.CADDY.format(host="a.example.com", port="8010")


def test_switch_keeps_previous_and_refuses_missing_installation(tmp_path):
    (tmp_path / "a").mkdir()
    hosted.write_env(tmp_path, {"INSTANCE": tmp_path / "a", "PORT": 1})
    hosted.write_env(tmp_path, {"INSTANCE": tmp_path / "b", "PORT": 1})
    assert hosted.read_env(tmp_path / "previous.env")["INSTANCE"] == str(tmp_path / "a")
    assert (tmp_path / "current.env").stat().st_mode & 0o077 == 0
    args = type("A", (), {"root": tmp_path, "to": "previous", "no_service": True, "service": "x"})
    hosted.switch(args)
    assert hosted.read_env(tmp_path / "current.env")["INSTANCE"] == str(tmp_path / "a")
    hosted.write_env(tmp_path, {"INSTANCE": tmp_path / "gone", "PORT": 1})
    hosted.write_env(tmp_path, {"INSTANCE": tmp_path / "a", "PORT": 1})
    with pytest.raises(hosted.Failure):
        hosted.switch(args)
