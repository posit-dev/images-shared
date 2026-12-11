from pathlib import Path
from unittest.mock import MagicMock

import pytest

from posit_bakery import util
from posit_bakery.error import BakeryFilterError, BakeryToolNotFoundError

pytestmark = [
    pytest.mark.unit,
]


def test_find_bin_by_environ(mocker):
    """Test finding a binary by environment variable"""
    mocker.patch.dict("posit_bakery.util.os.environ", {"GOSS_PATH": "/usr/bin/goss"})
    assert util.find_bin("/tmp", "goss", "GOSS_PATH") == "/usr/bin/goss"


def test_find_bin_by_which(mocker):
    """Test finding a binary by which"""
    mocker.patch("posit_bakery.util.which", return_value="/usr/bin/goss")
    mocker.patch("os.environ.get", side_effect=[None, None])
    assert util.find_bin("/tmp", "goss", "GOSS_PATH") is None


def test_find_bin_by_context(tmpdir, mocker):
    """Test finding a binary by context tools directory"""
    mocker.patch("posit_bakery.util.which", return_value=None)
    mocker.patch("os.environ.get", side_effect=[None, None])
    tools = Path(tmpdir) / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    b = tools / "goss"
    b.touch(exist_ok=True)
    assert util.find_bin(tmpdir, "goss", "GOSS_PATH") == str(b)


def test_find_bin_not_found(tmpdir, mocker):
    """Test trying to find a binary that does not exist raises an error"""
    mocker.patch("posit_bakery.util.which", return_value=None)
    mocker.patch("os.environ.get", side_effect=[None, None])
    with pytest.raises(BakeryToolNotFoundError):
        util.find_bin(tmpdir, "goss", "GOSS_PATH")


def test_try_get_repo_url_ssh(mocker):
    """Test parsing a URL from an SSH remote"""
    mock_remote = MagicMock(config_reader={"url": "git@github.com:posit-dev/images-shared.git"})
    mock_repo = MagicMock(remotes=[mock_remote])
    mocker.patch("posit_bakery.util.git.Repo", return_value=mock_repo)
    assert util.try_get_repo_url("/tmp") == "github.com/posit-dev/images-shared"


def test_try_get_repo_url_https(mocker):
    """Test parsing a URL from an HTTPS remote"""
    mock_remote = MagicMock(config_reader={"url": "https://github.com/posit-dev/images-shared.git"})
    mock_repo = MagicMock(remotes=[mock_remote])
    mocker.patch("posit_bakery.util.git.Repo", return_value=mock_repo)
    assert util.try_get_repo_url("/tmp") == "github.com/posit-dev/images-shared"


def test_try_get_repo_url_no_remote(mocker):
    """Test returning a placeholder URL if there is no remote"""
    mock_repo = MagicMock(remotes=[])
    mocker.patch("posit_bakery.util.git.Repo", return_value=mock_repo)
    assert util.try_get_repo_url("/tmp") == "<REPLACE ME>"


def test_cached_session_default_expire_after(mocker):
    """Test that cached_session defaults to a one hour expiration"""
    util.cached_session.cache_clear()
    mocker.patch.dict("posit_bakery.util.os.environ", {}, clear=True)
    mock_cached_session_cls = mocker.patch("posit_bakery.util.CachedSession")
    util.cached_session()
    assert mock_cached_session_cls.call_args.kwargs["expire_after"] == 3600


def test_cached_session_respects_expire_after_env_var(mocker):
    """Test that BAKERY_CACHE_EXPIRE_AFTER overrides the default expiration"""
    util.cached_session.cache_clear()
    mocker.patch.dict("posit_bakery.util.os.environ", {"BAKERY_CACHE_EXPIRE_AFTER": "86400"})
    mock_cached_session_cls = mocker.patch("posit_bakery.util.CachedSession")
    util.cached_session()
    assert mock_cached_session_cls.call_args.kwargs["expire_after"] == 86400


def test_cached_session_ignores_invalid_expire_after_env_var(mocker):
    """Test that a non-integer BAKERY_CACHE_EXPIRE_AFTER falls back to the default"""
    util.cached_session.cache_clear()
    mocker.patch.dict("posit_bakery.util.os.environ", {"BAKERY_CACHE_EXPIRE_AFTER": "not-a-number"})
    mock_cached_session_cls = mocker.patch("posit_bakery.util.CachedSession")
    util.cached_session()
    assert mock_cached_session_cls.call_args.kwargs["expire_after"] == 3600


class TestFilterMatches:
    def test_slash_regex(self):
        assert util.filter_matches("/^con/", "connect", ["connect"])
        assert not util.filter_matches("/^x/", "connect", ["connect"])

    def test_exact_name(self):
        assert util.filter_matches("connect", "connect", ["connect", "connect-content"])
        assert not util.filter_matches("connect", "connect-content", ["connect", "connect-content"])

    def test_legacy_regex_warns_once(self, caplog, monkeypatch):
        monkeypatch.setattr(util, "_warned_filter_patterns", set())
        with caplog.at_level("WARNING", logger="posit_bakery.util"):
            assert util.filter_matches("std", "Standard", ["Standard"]) is False  # case-sensitive search
            assert util.filter_matches("^con", "connect", ["connect"])
            assert util.filter_matches("^con", "connect", ["connect"])
        assert [r.message.count("'^con'") for r in caplog.records].count(1) == 1
        assert len(caplog.records) == 2
        message = next(r.message for r in caplog.records if "'^con'" in r.message)
        assert "deprecated" in message
        assert "/^con/" in message

    def test_exact_and_slash_filters_do_not_warn(self, caplog, monkeypatch):
        monkeypatch.setattr(util, "_warned_filter_patterns", set())
        with caplog.at_level("WARNING", logger="posit_bakery.util"):
            assert util.filter_matches("connect", "connect", ["connect"])
            assert util.filter_matches("/^con/", "connect", ["connect"])
        assert caplog.records == []

    @pytest.mark.parametrize("pattern", ["[", ""])
    def test_invalid_legacy_pattern_does_not_warn(self, pattern, caplog, monkeypatch):
        monkeypatch.setattr(util, "_warned_filter_patterns", set())
        with caplog.at_level("WARNING", logger="posit_bakery.util"):
            with pytest.raises(BakeryFilterError):
                util.filter_matches(pattern, "connect", ["connect"])
        assert caplog.records == []

    def test_escaped_closing_slash_is_legacy_regex(self, monkeypatch):
        monkeypatch.setattr(util, "_warned_filter_patterns", set())
        assert not util.is_delimited_regex("/foo\\/")
        assert util.is_delimited_regex("/foo\\\\/")
        assert util.filter_matches("/foo\\/", "a/foo/", ["x"])

    @pytest.mark.parametrize("pattern", ["/[/", "//", "[", "/a{4294967295}/"])
    def test_invalid_or_empty_regex_raises(self, pattern, monkeypatch):
        monkeypatch.setattr(util, "_warned_filter_patterns", set())
        with pytest.raises(BakeryFilterError):
            util.filter_matches(pattern, "connect", ["connect"])
