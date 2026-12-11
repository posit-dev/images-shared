import logging
import os
import re
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from shutil import which
from typing import Union

import git
from requests_cache import CachedSession

from posit_bakery.error import BakeryFilterError, BakeryToolNotFoundError

log = logging.getLogger(__name__)

_warned_filter_patterns: set[str] = set()


def is_delimited_regex(pattern: str) -> bool:
    """Return True when ``pattern`` is a ``/regex/`` filter."""
    if len(pattern) < 2 or not pattern.startswith("/") or not pattern.endswith("/"):
        return False
    inner = pattern[:-1]
    trailing_backslashes = len(inner) - len(inner.rstrip("\\"))
    return trailing_backslashes % 2 == 0


def compile_filter_regex(pattern: str, param_hint: str | None = None) -> re.Pattern:
    """Compile a filter's regex, raising ``BakeryFilterError`` for an empty or invalid expression."""
    body = pattern[1:-1] if is_delimited_regex(pattern) else pattern
    if not body:
        raise BakeryFilterError(f"Empty regular expression '{pattern}' would match everything.", param_hint=param_hint)
    try:
        return re.compile(body)
    except (re.error, OverflowError) as e:
        raise BakeryFilterError(f"Invalid regular expression '{pattern}': {e}", param_hint=param_hint) from e


def filter_matches(pattern: str, value: str, candidates: Iterable[str]) -> bool:
    """Match a CLI filter pattern against a value.

    ``/regex/`` is searched as a regular expression. A bare pattern equal to one of ``candidates`` must equal
    ``value``. Any other bare pattern falls back to a deprecated ``re.search``.
    """
    if is_delimited_regex(pattern):
        return compile_filter_regex(pattern).search(value) is not None
    if pattern in candidates:
        return pattern == value
    compiled = compile_filter_regex(pattern)
    if pattern not in _warned_filter_patterns:
        _warned_filter_patterns.add(pattern)
        log.warning(
            f"Filter '{pattern}' matched as a regular expression; this is deprecated. "
            f"Use an exact name or wrap a regular expression in slashes, e.g. '/{pattern}/'."
        )
    return compiled.search(value) is not None


def find_bin(context: Union[str, bytes, os.PathLike], bin_name: str, bin_env_var: str):
    """Search for a binary as an env var, in the PATH, or in the project tools directory

    :param context: The project context to search for the binary in
    :param bin_name: The name of the binary to search for
    :param bin_env_var: The environment variable to search for
    """
    context = Path(context)

    if os.environ.get(bin_env_var) is not None:
        return os.environ.get(bin_env_var)
    elif which(bin_name) is not None:
        return None
    elif (context / "tools" / bin_name).is_file():
        return str(context / "tools" / bin_name)
    else:
        log.error(
            f"Could not find {bin_name} in PATH or in project tools directory. "
            f"Either install {bin_name} or set the `{bin_env_var}` environment variable."
        )
        raise BakeryToolNotFoundError(f"Could not find tool '{bin_name}'.", bin_name)


def try_get_repo_url(context: Union[str, bytes, os.PathLike]) -> str:
    """Best guesses a repository URL for image labeling purposes based off the Git remote origin URL

    :param context: The repository root to check for a remote URL in
    :return: The guessed repository URL
    """
    url = "<REPLACE ME>"
    try:
        repo = git.Repo(context, search_parent_directories=True)
        # Use splitext since remotes should have `.git` as a suffix
        url = os.path.splitext(repo.remotes[0].config_reader.get("url"))[0]
        # If the URL is a git@ SSH URL, convert it to a https:// URL
        if url.startswith("git@"):
            url = url.removeprefix("git@")
            url = url.replace(":", "/")
        elif url.startswith("https://"):
            url = url.removeprefix("https://")
            url = url.split("@")[-1]
    except:  # noqa
        log.warning("Unable to determine repository name")
    return url


def auto_path() -> Path:
    context = Path(os.getcwd())
    return context


@cache
def cached_session() -> CachedSession:
    """Return a process-wide cached requests session.

    Memoized so backend initialization and the accompanying log chatter only
    happen once per bakery invocation.

    ``expire_after`` defaults to one hour, long enough to dedupe requests
    within a single invocation but short enough for local iteration to pick
    up new upstream releases. CI restores the underlying cache directory
    across all jobs in a workflow run (see ``setup-bakery``) so that a
    version resolved in an early job stays consistent through later jobs;
    ``BAKERY_CACHE_EXPIRE_AFTER`` lets that restored cache outlive the
    default TTL for the life of the run instead of going stale mid-workflow.
    """
    try:
        expire_after = int(os.environ.get("BAKERY_CACHE_EXPIRE_AFTER", 3600))
    except ValueError:
        expire_after = 3600

    return CachedSession(
        cache_name="bakery_cache",
        expire_after=expire_after,
        backend="filesystem",
        use_temp=True,
        allowable_methods=["GET"],
        allowable_codes=[200],
        stale_if_error=True,
    )
