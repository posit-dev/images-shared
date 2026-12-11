import hashlib
import json
import os
import shlex
import shutil
import subprocess
import tarfile
import textwrap

import jinja2
import pytest
from ruamel.yaml import YAML
from jinja2 import PackageLoader, StrictUndefined

from posit_bakery.config.templating import jinja2_env
from posit_bakery.error import BakeryTemplateError


LINK_TOOLS = ("ln", "readlink")


def link_run(root, directory, bins):
    """Expected output of link.run_link_default() for a version directory."""
    return textwrap.dedent(
        f"""\
        RUN ln -sfn {directory} {root}/default && \\
            for bin in {" ".join(bins)}; do \\
                case "$(readlink /usr/local/bin/$bin || true)" in \\
                    {root}/*) ;; \\
                    *) if [ -e /usr/local/bin/$bin ]; then echo "Keeping existing /usr/local/bin/$bin" >&2; continue; fi ;; \\
                esac; \\
                ln -sf {root}/default/bin/$bin /usr/local/bin/$bin; \\
            done"""
    )


def run_link_script(tmp_path, template, opt_from, setup=None, on_path=()):
    """Render a macro and run its final RUN as a shell script against a fake /opt tree and /usr/local/bin.

    Shared by the Python and R link_to_path tests. PATH is restricted to the few tools the script needs so the host's
    own interpreters are not found; `on_path` names are created as executables elsewhere on that PATH.

    :param opt_from: The absolute directory in the script to redirect to ``tmp_path / "opt"``, e.g. "/opt/python".
    :param setup: Optional callable receiving ``(opt, local_bin)`` to populate the fake filesystem.
    :return: The completed process and the fake /usr/local/bin path.
    """
    rendered = (
        jinja2_env(loader=PackageLoader("posit_bakery.config.templating", "macros"), undefined=StrictUndefined)
        .from_string(template)
        .render()
    )
    script = rendered[rendered.rindex("RUN ") + 4 :].replace("\\\n", "\n")
    opt, local_bin, tools = tmp_path / "opt", tmp_path / "local-bin", tmp_path / "tools"
    for d in (opt, local_bin, tools):
        d.mkdir()
    if setup:
        setup(opt, local_bin)
    script = script.replace(opt_from, str(opt)).replace("/usr/local/bin", str(local_bin))
    for tool in LINK_TOOLS:
        found = shutil.which(tool)
        assert found, f"{tool} not found on host"
        (tools / tool).symlink_to(found)
    for name in on_path:
        (tools / name).touch(mode=0o755)
    result = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, env={"PATH": str(tools)})
    return result, local_bin


@pytest.fixture
def environment_with_macros():
    return jinja2_env(
        loader=PackageLoader("posit_bakery.config.templating", "macros"),
        autoescape=jinja2.select_autoescape(
            default_for_string=False,
            default=False,
        ),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )


def test_import_all_macros_no_errors(environment_with_macros):
    """Test that all macro files can be imported without errors."""
    template = textwrap.dedent(
        """\
        {%- import "apt.j2" as apt -%}
        {%- import "dnf.j2" as dnf -%}
        {%- import "pebble.j2" as pebble -%}
        {%- import "python.j2" as python -%}
        {%- import "quarto.j2" as quarto -%}
        {%- import "r.j2" as r -%}
        """
    )
    environment_with_macros.from_string(template).render()


class TestAptMacros:
    @pytest.mark.parametrize(
        "repo,expected_url",
        [
            pytest.param("pro", "https://dl.posit.co/public/pro/setup.deb.sh", id="pro"),
            pytest.param("open", "https://dl.posit.co/public/open/setup.deb.sh", id="open"),
        ],
    )
    def test_setup_posit_repo(self, environment_with_macros, repo, expected_url):
        template = f'{{%- import "apt.j2" as apt -%}}\n{{{{ apt.setup_posit_repo("{repo}") }}}}\n'
        expected = f"bash -c \"$(curl -1fsSL '{expected_url}')\"\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_setup_posit_repo_with_codename(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "apt.j2" as apt -%}
            {{ apt.setup_posit_repo("pro", codename="noble") }}
            """
        )
        expected = textwrap.dedent(
            """\
            codename=noble bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.deb.sh')"
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "repo,expected_url",
        [
            pytest.param("pro", "https://dl.posit.co/public/pro/setup.deb.sh", id="pro"),
            pytest.param("open", "https://dl.posit.co/public/open/setup.deb.sh", id="open"),
        ],
    )
    def test_run_setup_posit_repo(self, environment_with_macros, repo, expected_url):
        template = f'{{%- import "apt.j2" as apt -%}}\n{{{{ apt.run_setup_posit_repo("{repo}") }}}}\n'
        expected = f"RUN bash -c \"$(curl -1fsSL '{expected_url}')\"\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_setup_posit_repo_with_codename(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "apt.j2" as apt -%}
            {{ apt.run_setup_posit_repo("pro", codename="noble") }}
            """
        )
        expected = textwrap.dedent(
            """\
            RUN codename=noble bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.deb.sh')"
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_setup_posit_repo_rejects_invalid(self, environment_with_macros):
        template = '{%- import "apt.j2" as apt -%}\n{{ apt.setup_posit_repo("foo") }}'
        with pytest.raises(Exception, match="Invalid repo"):
            environment_with_macros.from_string(template).render()

    def test_clean_command(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "apt.j2" as apt -%}
            {{ apt.clean_command() }}
            """
        )
        expected = textwrap.dedent(
            """\
            apt-get clean -yqq && \\
            rm -rf /var/lib/apt/lists/*
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "clean,expected",
        [
            pytest.param(
                True,
                textwrap.dedent(
                    """\
                    apt-get update -yqq --fix-missing && \\
                    apt-get upgrade -yqq && \\
                    apt-get dist-upgrade -yqq && \\
                    apt-get autoremove -yqq --purge && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="clean-true",
            ),
            pytest.param(
                False,
                textwrap.dedent(
                    """\
                    apt-get update -yqq --fix-missing && \\
                    apt-get upgrade -yqq && \\
                    apt-get dist-upgrade -yqq && \\
                    apt-get autoremove -yqq --purge"""
                ),
                id="clean-false",
            ),
        ],
    )
    def test_update_upgrade(self, environment_with_macros, clean, expected):
        template = '{%- import "apt.j2" as apt -%}\n{{ apt.update_upgrade(' + str(clean) + ") }}"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_update_upgrade(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "apt.j2" as apt -%}
            {{ apt.run_update_upgrade() }}
            """
        )
        expected = textwrap.dedent(
            """\
            RUN apt-get update -yqq --fix-missing && \\
                apt-get upgrade -yqq && \\
                apt-get dist-upgrade -yqq && \\
                apt-get autoremove -yqq --purge && \\
                apt-get clean -yqq && \\
                rm -rf /var/lib/apt/lists/*
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                ("'ca-certificates'", True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        ca-certificates && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="single-string-update-clean",
            ),
            pytest.param(
                ("'ca-certificates,git,g++'", True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        ca-certificates \\
                        git \\
                        g++ && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="delimited-string-update-clean",
            ),
            pytest.param(
                (["ca-certificates"], True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        ca-certificates && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="single-array-update-clean",
            ),
            pytest.param(
                (["ca-certificates", "git", "g++"], True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        ca-certificates \\
                        git \\
                        g++ && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="multi-array-update-clean",
            ),
            pytest.param(
                ("'ca-certificates'", False, True),
                textwrap.dedent(
                    """\
                    apt-get install -yqq --no-install-recommends \\
                        ca-certificates && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="single-string-noupdate-clean",
            ),
            pytest.param(
                ("'ca-certificates'", True, False),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        ca-certificates"""
                ),
                id="single-string-update-noclean",
            ),
            pytest.param(
                ("'ca-certificates'", False, False),
                textwrap.dedent(
                    """\
                    apt-get install -yqq --no-install-recommends \\
                        ca-certificates"""
                ),
                id="single-string-noupdate-noclean",
            ),
        ],
    )
    def test_install_packages_from_list(self, environment_with_macros, input, expected):
        template = (
            '{%- import "apt.j2" as apt -%}\n'
            "{{ apt.install_packages_from_list(" + ", ".join([str(i) for i in input]) + ") }}"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "update,clean,expected",
        [
            pytest.param(
                True,
                True,
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="update-clean",
            ),
            pytest.param(
                False,
                True,
                textwrap.dedent(
                    """\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="noupdate-clean",
            ),
            pytest.param(
                True,
                False,
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends"""
                ),
                id="update-noclean",
            ),
            pytest.param(
                False,
                False,
                textwrap.dedent(
                    """\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends"""
                ),
                id="noupdate-noclean",
            ),
        ],
    )
    def test_install_packages_from_file(self, environment_with_macros, update, clean, expected):
        template = (
            '{%- import "apt.j2" as apt -%}\n'
            "{{ apt.install_packages_from_file(package_file, " + f"{str(update)}, {str(clean)}" + ") }}"
        )
        rendered = environment_with_macros.from_string(template).render(package_file="/tmp/packages.txt")
        assert rendered == expected

    def test_install_packages_from_file_strips_comments(self, environment_with_macros, tmp_path):
        package_file = tmp_path / "packages.txt"
        package_file.write_text(
            textwrap.dedent("""\
                # Build tools
                curl  # inline comment

                  gnupg
                """)
        )
        template = '{%- import "apt.j2" as apt -%}\n{{ apt.install_packages_from_file(package_file, False, False) }}'
        rendered = environment_with_macros.from_string(template).render(package_file=str(package_file))
        command = rendered.replace("apt-get install", "echo")
        result = subprocess.run(["sh", "-c", command], capture_output=True, text=True, check=True)
        assert result.stdout == "-yqq --no-install-recommends curl gnupg\n"

        # All-comment file: install is skipped rather than run with no packages.
        package_file.write_text("# nothing\n\n")
        result = subprocess.run(["sh", "-c", command], capture_output=True, text=True, check=True)
        assert result.stdout == ""

        # Missing file still fails the command.
        package_file.unlink()
        assert subprocess.run(["sh", "-c", command], capture_output=True).returncode != 0

        # A directory at the path fails instead of silently installing nothing.
        package_file.mkdir()
        assert subprocess.run(["sh", "-c", command], capture_output=True).returncode != 0

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt'", True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-singlefile-update-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt, /tmp/optional.txt'", True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    test -f /tmp/optional.txt && sed 's/#.*//' /tmp/optional.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-multistringfile-update-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], ["/tmp/packages.txt", "/tmp/optional.txt"], True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    test -f /tmp/optional.txt && sed 's/#.*//' /tmp/optional.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-multistringfile-update-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], None, True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-nofile-update-clean",
            ),
            pytest.param(
                (None, "'/tmp/packages.txt'", True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="nopackages-file-update-clean",
            ),
            pytest.param(
                (None, "'/tmp/packages.txt'", True, True),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-nofile-update-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt'", False, True),
                textwrap.dedent(
                    """\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-singlefile-noupdate-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt'", True, False),
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends

                    """
                ),
                id="packages-singlefile-update-noclean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt'", False, False),
                textwrap.dedent(
                    """\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends

                    """
                ),
                id="packages-singlefile-noupdate-noclean",
            ),
        ],
    )
    def test_install(self, environment_with_macros, input, expected):
        template = '{%- import "apt.j2" as apt -%}\n{{ apt.install(' + ", ".join([str(i) for i in input]) + ") }}\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt'"),
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            curl \\
                            ca-certificates \\
                            gnupg \\
                            tar && \\
                        test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-singlefile",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt, /tmp/optional.txt'"),
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            curl \\
                            ca-certificates \\
                            gnupg \\
                            tar && \\
                        test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                        test -f /tmp/optional.txt && sed 's/#.*//' /tmp/optional.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-multistringfile",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], ["/tmp/packages.txt", "/tmp/optional.txt"]),
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            curl \\
                            ca-certificates \\
                            gnupg \\
                            tar && \\
                        test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                        test -f /tmp/optional.txt && sed 's/#.*//' /tmp/optional.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-multistringfile",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], None),
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            curl \\
                            ca-certificates \\
                            gnupg \\
                            tar && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-nofile",
            ),
            pytest.param(
                (None, "'/tmp/packages.txt'"),
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="nopackages-file",
            ),
            pytest.param(
                (None, "'/tmp/packages.txt'"),
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r apt-get install -yqq --no-install-recommends && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="packages-nofile",
            ),
        ],
    )
    def test_run_install(self, environment_with_macros, input, expected):
        template = '{%- import "apt.j2" as apt -%}\n{{ apt.run_install(' + ", ".join([str(i) for i in input]) + ") }}\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "clean,pro_repo,open_repo,expected",
        [
            pytest.param(
                True,
                True,
                False,
                textwrap.dedent(
                    """\
                    echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                    apt-get update -yqq --fix-missing && \\
                    apt-get upgrade -yqq && \\
                    apt-get dist-upgrade -yqq && \\
                    apt-get autoremove -yqq --purge && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    apt-get install -yqq --no-install-recommends locales && \\
                    localedef -i en_US -f UTF-8 en_US.UTF-8 && \\
                    sed -i '$a\\' /etc/locale.gen && \\
                    (grep -qxF 'en_US.UTF-8 UTF-8' /etc/locale.gen || echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen) && \\
                    bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.deb.sh')" && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="pro-only-clean",
            ),
            pytest.param(
                False,
                True,
                False,
                textwrap.dedent(
                    """\
                    echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                    apt-get update -yqq --fix-missing && \\
                    apt-get upgrade -yqq && \\
                    apt-get dist-upgrade -yqq && \\
                    apt-get autoremove -yqq --purge && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    apt-get install -yqq --no-install-recommends locales && \\
                    localedef -i en_US -f UTF-8 en_US.UTF-8 && \\
                    sed -i '$a\\' /etc/locale.gen && \\
                    (grep -qxF 'en_US.UTF-8 UTF-8' /etc/locale.gen || echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen) && \\
                    bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.deb.sh')"
                    """
                ),
                id="pro-only-noclean",
            ),
            pytest.param(
                True,
                True,
                True,
                textwrap.dedent(
                    """\
                    echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                    apt-get update -yqq --fix-missing && \\
                    apt-get upgrade -yqq && \\
                    apt-get dist-upgrade -yqq && \\
                    apt-get autoremove -yqq --purge && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    apt-get install -yqq --no-install-recommends locales && \\
                    localedef -i en_US -f UTF-8 en_US.UTF-8 && \\
                    sed -i '$a\\' /etc/locale.gen && \\
                    (grep -qxF 'en_US.UTF-8 UTF-8' /etc/locale.gen || echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen) && \\
                    bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.deb.sh')" && \\
                    bash -c "$(curl -1fsSL 'https://dl.posit.co/public/open/setup.deb.sh')" && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="both-repos-clean",
            ),
            pytest.param(
                True,
                False,
                True,
                textwrap.dedent(
                    """\
                    echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                    apt-get update -yqq --fix-missing && \\
                    apt-get upgrade -yqq && \\
                    apt-get dist-upgrade -yqq && \\
                    apt-get autoremove -yqq --purge && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    apt-get install -yqq --no-install-recommends locales && \\
                    localedef -i en_US -f UTF-8 en_US.UTF-8 && \\
                    sed -i '$a\\' /etc/locale.gen && \\
                    (grep -qxF 'en_US.UTF-8 UTF-8' /etc/locale.gen || echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen) && \\
                    bash -c "$(curl -1fsSL 'https://dl.posit.co/public/open/setup.deb.sh')" && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="open-only-clean",
            ),
            pytest.param(
                True,
                False,
                False,
                textwrap.dedent(
                    """\
                    echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                    apt-get update -yqq --fix-missing && \\
                    apt-get upgrade -yqq && \\
                    apt-get dist-upgrade -yqq && \\
                    apt-get autoremove -yqq --purge && \\
                    apt-get install -yqq --no-install-recommends \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    apt-get install -yqq --no-install-recommends locales && \\
                    localedef -i en_US -f UTF-8 en_US.UTF-8 && \\
                    sed -i '$a\\' /etc/locale.gen && \\
                    (grep -qxF 'en_US.UTF-8 UTF-8' /etc/locale.gen || echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen) && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*
                    """
                ),
                id="no-repos-clean",
            ),
        ],
    )
    def test_setup(self, environment_with_macros, clean, pro_repo, open_repo, expected):
        template = (
            '{%- import "apt.j2" as apt -%}\n'
            f"{{{{ apt.setup({clean}, pro_repo={pro_repo}, open_repo={open_repo}) }}}}\n"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_setup(self, environment_with_macros):
        template = '{%- import "apt.j2" as apt -%}\n{{ apt.run_setup() }}\n'
        rendered = environment_with_macros.from_string(template).render()
        expected = textwrap.dedent(
            """\
            RUN echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                apt-get update -yqq --fix-missing && \\
                apt-get upgrade -yqq && \\
                apt-get dist-upgrade -yqq && \\
                apt-get autoremove -yqq --purge && \\
                apt-get install -yqq --no-install-recommends \\
                    curl \\
                    ca-certificates \\
                    gnupg \\
                    tar && \\
                apt-get install -yqq --no-install-recommends locales && \\
                localedef -i en_US -f UTF-8 en_US.UTF-8 && \\
                sed -i '$a\\' /etc/locale.gen && \\
                (grep -qxF 'en_US.UTF-8 UTF-8' /etc/locale.gen || echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen) && \\
                apt-get clean -yqq && \\
                rm -rf /var/lib/apt/lists/*
            ENV LANG=en_US.UTF-8
            ENV LANGUAGE=en_US:en
            ENV LC_ALL=en_US.UTF-8
            """
        )
        assert rendered == expected

    def test_run_setup_both_repos(self, environment_with_macros):
        template = '{%- import "apt.j2" as apt -%}\n{{ apt.run_setup(pro_repo=True, open_repo=True) }}\n'
        rendered = environment_with_macros.from_string(template).render()
        expected = textwrap.dedent(
            """\
            RUN echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                apt-get update -yqq --fix-missing && \\
                apt-get upgrade -yqq && \\
                apt-get dist-upgrade -yqq && \\
                apt-get autoremove -yqq --purge && \\
                apt-get install -yqq --no-install-recommends \\
                    curl \\
                    ca-certificates \\
                    gnupg \\
                    tar && \\
                apt-get install -yqq --no-install-recommends locales && \\
                localedef -i en_US -f UTF-8 en_US.UTF-8 && \\
                sed -i '$a\\' /etc/locale.gen && \\
                (grep -qxF 'en_US.UTF-8 UTF-8' /etc/locale.gen || echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen) && \\
                bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.deb.sh')" && \\
                bash -c "$(curl -1fsSL 'https://dl.posit.co/public/open/setup.deb.sh')" && \\
                apt-get clean -yqq && \\
                rm -rf /var/lib/apt/lists/*
            ENV LANG=en_US.UTF-8
            ENV LANGUAGE=en_US:en
            ENV LC_ALL=en_US.UTF-8
            """
        )
        assert rendered == expected

    def test_run_setup_with_codename(self, environment_with_macros):
        template = '{%- import "apt.j2" as apt -%}\n{{ apt.run_setup(codename="noble", pro_repo=True) }}\n'
        rendered = environment_with_macros.from_string(template).render()
        expected = textwrap.dedent(
            """\
            RUN echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                apt-get update -yqq --fix-missing && \\
                apt-get upgrade -yqq && \\
                apt-get dist-upgrade -yqq && \\
                apt-get autoremove -yqq --purge && \\
                apt-get install -yqq --no-install-recommends \\
                    curl \\
                    ca-certificates \\
                    gnupg \\
                    tar && \\
                apt-get install -yqq --no-install-recommends locales && \\
                localedef -i en_US -f UTF-8 en_US.UTF-8 && \\
                sed -i '$a\\' /etc/locale.gen && \\
                (grep -qxF 'en_US.UTF-8 UTF-8' /etc/locale.gen || echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen) && \\
                codename=noble bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.deb.sh')" && \\
                apt-get clean -yqq && \\
                rm -rf /var/lib/apt/lists/*
            ENV LANG=en_US.UTF-8
            ENV LANGUAGE=en_US:en
            ENV LC_ALL=en_US.UTF-8
            """
        )
        assert rendered == expected

    @pytest.mark.parametrize("locale", [False, None], ids=["false", "none"])
    def test_setup_locale_disabled(self, environment_with_macros, locale):
        template = f'{{%- import "apt.j2" as apt -%}}\n{{{{ apt.setup(locale={locale}) }}}}\n'
        rendered = environment_with_macros.from_string(template).render()
        expected = textwrap.dedent(
            """\
            echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
            apt-get update -yqq --fix-missing && \\
            apt-get upgrade -yqq && \\
            apt-get dist-upgrade -yqq && \\
            apt-get autoremove -yqq --purge && \\
            apt-get install -yqq --no-install-recommends \\
                curl \\
                ca-certificates \\
                gnupg \\
                tar && \\
            apt-get clean -yqq && \\
            rm -rf /var/lib/apt/lists/*
            """
        )
        assert rendered == expected

    @pytest.mark.parametrize("locale", [False, None], ids=["false", "none"])
    def test_run_setup_locale_disabled(self, environment_with_macros, locale):
        template = f'{{%- import "apt.j2" as apt -%}}\n{{{{ apt.run_setup(locale={locale}) }}}}\n'
        rendered = environment_with_macros.from_string(template).render()
        expected = textwrap.dedent(
            """\
            RUN echo 'Acquire::Retries "3"; Acquire::http::Timeout "30"; Acquire::https::Timeout "30";' > /etc/apt/apt.conf.d/99-retries && \\
                apt-get update -yqq --fix-missing && \\
                apt-get upgrade -yqq && \\
                apt-get dist-upgrade -yqq && \\
                apt-get autoremove -yqq --purge && \\
                apt-get install -yqq --no-install-recommends \\
                    curl \\
                    ca-certificates \\
                    gnupg \\
                    tar && \\
                apt-get clean -yqq && \\
                rm -rf /var/lib/apt/lists/*
            """
        )
        assert rendered == expected


class TestDnfMacros:
    def test_clean_command(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "dnf.j2" as dnf -%}
            {{ dnf.clean_command() }}
            """
        )
        expected = textwrap.dedent(
            """\
            dnf clean all -yq
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "repo,expected_url",
        [
            pytest.param("pro", "https://dl.posit.co/public/pro/setup.rpm.sh", id="pro"),
            pytest.param("open", "https://dl.posit.co/public/open/setup.rpm.sh", id="open"),
        ],
    )
    def test_setup_posit_repo(self, environment_with_macros, repo, expected_url):
        template = f'{{%- import "dnf.j2" as dnf -%}}\n{{{{ dnf.setup_posit_repo("{repo}") }}}}\n'
        expected = f"bash -c \"$(curl -1fsSL '{expected_url}')\"\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "repo,expected_url",
        [
            pytest.param("pro", "https://dl.posit.co/public/pro/setup.rpm.sh", id="pro"),
            pytest.param("open", "https://dl.posit.co/public/open/setup.rpm.sh", id="open"),
        ],
    )
    def test_run_setup_posit_repo(self, environment_with_macros, repo, expected_url):
        template = f'{{%- import "dnf.j2" as dnf -%}}\n{{{{ dnf.run_setup_posit_repo("{repo}") }}}}\n'
        expected = f"RUN bash -c \"$(curl -1fsSL '{expected_url}')\"\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_setup_posit_repo_rejects_invalid(self, environment_with_macros):
        template = '{%- import "dnf.j2" as dnf -%}\n{{ dnf.setup_posit_repo("foo") }}'
        with pytest.raises(Exception, match="Invalid repo"):
            environment_with_macros.from_string(template).render()

    @pytest.mark.parametrize(
        "clean,expected",
        [
            pytest.param(
                True,
                textwrap.dedent(
                    """\
                    dnf upgrade -yq && \\
                    dnf clean all -yq
                    """
                ),
                id="clean-true",
            ),
            pytest.param(
                False,
                textwrap.dedent(
                    """\
                    dnf upgrade -yq
                    """
                ),
                id="clean-false",
            ),
        ],
    )
    def test_update_upgrade(self, environment_with_macros, clean, expected):
        template = '{%- import "dnf.j2" as dnf -%}\n{{ dnf.update_upgrade(' + str(clean) + ") }}\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_update_upgrade(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "dnf.j2" as dnf -%}
            {{ dnf.run_update_upgrade() }}
            """
        )
        expected = textwrap.dedent(
            """\
            RUN dnf upgrade -yq && \\
                dnf clean all -yq
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                ("'ca-certificates'", True),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        ca-certificates && \\
                    dnf clean all -yq
                    """
                ),
                id="single-string-clean",
            ),
            pytest.param(
                ("'ca-certificates,git,g++'", True),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        ca-certificates \\
                        git \\
                        g++ && \\
                    dnf clean all -yq
                    """
                ),
                id="delimited-string-clean",
            ),
            pytest.param(
                (["ca-certificates"], True),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        ca-certificates && \\
                    dnf clean all -yq
                    """
                ),
                id="single-array-clean",
            ),
            pytest.param(
                (["ca-certificates", "git", "g++"], True),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        ca-certificates \\
                        git \\
                        g++ && \\
                    dnf clean all -yq
                    """
                ),
                id="multi-array-clean",
            ),
            pytest.param(
                ("'ca-certificates'", False),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        ca-certificates
                    """
                ),
                id="single-string-noclean",
            ),
        ],
    )
    def test_install_packages_from_list(self, environment_with_macros, input, expected):
        template = (
            '{%- import "dnf.j2" as dnf -%}\n'
            "{{ dnf.install_packages_from_list(" + ", ".join([str(i) for i in input]) + ") }}\n"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "clean,expected",
        [
            pytest.param(
                True,
                textwrap.dedent(
                    """\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq && \\
                    dnf clean all -yq
                    """
                ),
                id="clean",
            ),
            pytest.param(
                False,
                textwrap.dedent(
                    """\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq
                    """
                ),
                id="noclean",
            ),
        ],
    )
    def test_install_packages_from_file(self, environment_with_macros, clean, expected):
        template = (
            '{%- import "dnf.j2" as dnf -%}\n'
            "{{ dnf.install_packages_from_file(package_file, " + f"{str(clean)}" + ") }}\n"
        )
        rendered = environment_with_macros.from_string(template).render(package_file="/tmp/packages.txt")
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt'", True),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq && \\
                    dnf clean all -yq
                    """
                ),
                id="packages-singlefile-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt, /tmp/optional.txt'", True),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq && \\
                    test -f /tmp/optional.txt && sed 's/#.*//' /tmp/optional.txt | xargs -r dnf install -yq && \\
                    dnf clean all -yq
                    """
                ),
                id="packages-multistringfile-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], ["/tmp/packages.txt", "/tmp/optional.txt"], True),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq && \\
                    test -f /tmp/optional.txt && sed 's/#.*//' /tmp/optional.txt | xargs -r dnf install -yq && \\
                    dnf clean all -yq
                    """
                ),
                id="packages-multilistfile-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], None, True),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    dnf clean all -yq
                    """
                ),
                id="packages-nofile-clean",
            ),
            pytest.param(
                (None, "'/tmp/packages.txt'", True),
                textwrap.dedent(
                    """\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq && \\
                    dnf clean all -yq
                    """
                ),
                id="nopackages-file-clean",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt'", False),
                textwrap.dedent(
                    """\
                    dnf install -yq \\
                        curl \\
                        ca-certificates \\
                        gnupg \\
                        tar && \\
                    test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq

                    """
                ),
                id="packages-singlefile-noclean",
            ),
        ],
    )
    def test_install(self, environment_with_macros, input, expected):
        template = '{%- import "dnf.j2" as dnf -%}\n{{ dnf.install(' + ", ".join([str(i) for i in input]) + ") }}\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], "'/tmp/packages.txt'"),
                textwrap.dedent(
                    """\
                    RUN dnf install -yq \\
                            curl \\
                            ca-certificates \\
                            gnupg \\
                            tar && \\
                        test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq && \\
                        dnf clean all -yq
                    """
                ),
                id="packages-singlefile",
            ),
            pytest.param(
                (["curl", "ca-certificates", "gnupg", "tar"], None),
                textwrap.dedent(
                    """\
                    RUN dnf install -yq \\
                            curl \\
                            ca-certificates \\
                            gnupg \\
                            tar && \\
                        dnf clean all -yq
                    """
                ),
                id="packages-nofile",
            ),
            pytest.param(
                (None, "'/tmp/packages.txt'"),
                textwrap.dedent(
                    """\
                    RUN test -f /tmp/packages.txt && sed 's/#.*//' /tmp/packages.txt | xargs -r dnf install -yq && \\
                        dnf clean all -yq
                    """
                ),
                id="nopackages-file",
            ),
        ],
    )
    def test_run_install(self, environment_with_macros, input, expected):
        template = '{%- import "dnf.j2" as dnf -%}\n{{ dnf.run_install(' + ", ".join([str(i) for i in input]) + ") }}\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "clean,expected",
        [
            pytest.param(
                True,
                textwrap.dedent(
                    """\
                    dnf upgrade -yq && \\
                    dnf install -yq --allowerasing \\
                        curl \\
                        ca-certificates \\
                        findutils \\
                        gnupg \\
                        tar && \\
                    bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.rpm.sh')" && \\
                    dnf clean all -yq
                    """
                ),
                id="clean",
            ),
            pytest.param(
                False,
                textwrap.dedent(
                    """\
                    dnf upgrade -yq && \\
                    dnf install -yq --allowerasing \\
                        curl \\
                        ca-certificates \\
                        findutils \\
                        gnupg \\
                        tar && \\
                    bash -c "$(curl -1fsSL 'https://dl.posit.co/public/pro/setup.rpm.sh')"
                    """
                ),
                id="noclean",
            ),
        ],
    )
    def test_setup(self, environment_with_macros, clean, expected):
        template = '{%- import "dnf.j2" as dnf -%}\n' + "{{ dnf.setup(" + str(clean) + ", pro_repo=True) }}\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_setup(self, environment_with_macros):
        template = '{%- import "dnf.j2" as dnf -%}\n{{ dnf.run_setup() }}\n'
        rendered = environment_with_macros.from_string(template).render()
        expected = textwrap.dedent(
            """\
            RUN dnf upgrade -yq && \\
                dnf install -yq --allowerasing \\
                    curl \\
                    ca-certificates \\
                    findutils \\
                    gnupg \\
                    tar && \\
                dnf clean all -yq
            """
        )
        assert rendered == expected


class TestGossMacros:
    def test_build_arg_env_var(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "goss.j2" as goss -%}
            {{ goss.build_arg_env_var("PYTHON_VERSION") }}
            """
        )
        expected = textwrap.dedent(
            """\
            {{ .Env.BUILD_ARG_PYTHON_VERSION }}
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize("binaries", ['["python", "pip"]', '"python, pip"'])
    def test_path_link_checks(self, environment_with_macros, binaries):
        template = textwrap.dedent(
            """\
            {%- import "goss.j2" as goss -%}
            command:{{ goss.path_link_checks(BINARIES, "/opt/python/3.14.10") }}
            """
        ).replace("BINARIES", binaries)
        expected = textwrap.dedent(
            """\
            command:
              python-on-path-is-newest:
                exec: test "$(readlink -f "$(command -v python)")" = "$(readlink -f /opt/python/3.14.10/bin/python)"
                exit-status: 0
              pip-on-path-is-newest:
                exec: test "$(readlink -f "$(command -v pip)")" = "$(readlink -f /opt/python/3.14.10/bin/pip)"
                exit-status: 0
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected
        parsed = YAML(typ="safe").load(rendered)
        assert set(parsed["command"]) == {"python-on-path-is-newest", "pip-on-path-is-newest"}

    def test_path_link_checks_single_string(self, environment_with_macros):
        template = (
            '{%- import "goss.j2" as goss -%}command:{{ goss.path_link_checks("python", "/opt/python/3.14.10") }}'
        )
        parsed = YAML(typ="safe").load(environment_with_macros.from_string(template).render())
        assert list(parsed["command"]) == ["python-on-path-is-newest"]

    def test_path_link_checks_empty_list_renders_no_entries(self, environment_with_macros):
        """An empty binary list yields a bare `command:` key (null), so callers should not pass one."""
        template = '{%- import "goss.j2" as goss -%}command:{{ goss.path_link_checks([], "/opt/python/3.14.10") }}'
        rendered = environment_with_macros.from_string(template).render()
        assert YAML(typ="safe").load(rendered) == {"command": None}

    @pytest.mark.parametrize(
        "link_to,expected_status",
        [
            pytest.param("3.14.10", 0, id="link-is-newest"),
            pytest.param("3.13.7", 1, id="link-is-older"),
            pytest.param(None, 1, id="link-missing"),
        ],
    )
    def test_path_link_checks_exec_runs(self, environment_with_macros, tmp_path, link_to, expected_status):
        """Run the generated exec line in sh with a temporary PATH."""
        template = '{%- import "goss.j2" as goss -%}command:{{ goss.path_link_checks("python", DIR) }}'.replace(
            "DIR", f'"{tmp_path}/opt/python/3.14.10"'
        )
        parsed = YAML(typ="safe").load(environment_with_macros.from_string(template).render())
        exec_line = parsed["command"]["python-on-path-is-newest"]["exec"]
        for version in ("3.14.10", "3.13.7"):
            (tmp_path / "opt" / "python" / version / "bin").mkdir(parents=True)
            (tmp_path / "opt" / "python" / version / "bin" / "python").touch(mode=0o755)
        path_dir = tmp_path / "path"
        path_dir.mkdir()
        readlink = shutil.which("readlink")
        assert readlink, "readlink not found on host"
        (path_dir / "readlink").symlink_to(readlink)
        if link_to:
            (path_dir / "python").symlink_to(tmp_path / "opt" / "python" / link_to / "bin" / "python")
        result = subprocess.run(["/bin/sh", "-c", exec_line], env={"PATH": str(path_dir)}, capture_output=True)
        assert result.returncode == expected_status, result.stderr

    def test_path_link_targets(self, environment_with_macros, tmp_path):
        template = '{%- import "goss.j2" as goss -%}command:{{ goss.path_link_targets(BINS, DIR) }}'.replace(
            "BINS", '["python", "pip"]'
        ).replace("DIR", f'"{tmp_path}/opt/python/3.14.10"')
        parsed = YAML(typ="safe").load(environment_with_macros.from_string(template).render())
        assert set(parsed["command"]) == {"python-link-targets-newest", "pip-link-targets-newest"}
        exec_line = parsed["command"]["python-link-targets-newest"]["exec"]
        assert parsed["command"]["python-link-targets-newest"]["exit-status"] == 0
        # Run against a fake /usr/local/bin by redirecting the path in the exec line.
        target = tmp_path / "opt" / "python" / "3.14.10" / "bin" / "python"
        for link, expected in (("good", 0), ("wrong", 1), ("missing", 1)):
            local_bin = tmp_path / link
            local_bin.mkdir()
            if link == "good":
                (local_bin / "python").symlink_to(target)
            elif link == "wrong":
                (local_bin / "python").symlink_to("/opt/python/3.13.7/bin/python")
            script = exec_line.replace("/usr/local/bin", str(local_bin))
            result = subprocess.run(["/bin/sh", "-c", script], env={"PATH": "/usr/bin:/bin"}, capture_output=True)
            assert result.returncode == expected, link


def test_pebble_install_rejects_unsupported_arch(environment_with_macros):
    template = textwrap.dedent(
        """\
        {%- import "pebble.j2" as pebble -%}
        {{ pebble.install() }}
        """
    )
    rendered = environment_with_macros.from_string(template).render()
    arg, run = rendered.split("\n", 1)
    assert arg == "ARG TARGETARCH"
    assert run.startswith("RUN --mount=type=secret,id=github_token,required=false ")
    result = subprocess.run(
        ["sh", "-c", run.removeprefix("RUN --mount=type=secret,id=github_token,required=false ")],
        env={**os.environ, "TARGETARCH": "s390x"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert result.stderr == "Unsupported Pebble architecture: s390x\n"


PEBBLE_ASSET = "pebble_v1.2.3_linux_amd64.tar.gz"


def run_pebble_install(environment, tmp_path, shell, token, api_exit=0, tarball=None, stub_cat_exit=None):
    """Run the rendered install script with a fake curl that records each call's argv and stdin separately.

    Returns the process result, call directory, install prefix, and TMPDIR (which contains a space).
    """
    rendered = environment.from_string('{%- import "pebble.j2" as pebble -%}{{ pebble.install() }}').render()
    script = rendered.split("\n", 1)[1].removeprefix("RUN --mount=type=secret,id=github_token,required=false ")
    secret = tmp_path / "github_token"
    if token is not None:
        secret.write_text(token + "\n" * bool(token))
    prefix = tmp_path / "prefix"
    script = script.replace("/run/secrets/github_token", shlex.quote(str(secret)))
    script = script.replace("/usr/local", shlex.quote(str(prefix)))

    digest = "sha256:" + hashlib.sha256(tarball.read_bytes() if tarball else b"").hexdigest()
    release = json.dumps({"tag_name": "v1.2.3", "assets": [{"name": PEBBLE_ASSET, "digest": digest}]})
    calls = tmp_path / "calls"
    calls.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    asset_cmd = f'cp {shlex.quote(str(tarball))} "$out"' if tarball else "exit 22"
    fake_curl = bin_dir / "curl"
    fake_curl.write_text(
        textwrap.dedent(
            f"""\
            #!/bin/sh
            d={shlex.quote(str(calls))}
            n=$(( $(ls "$d" | grep -c argv) + 1 ))
            printf '%s\\n' "$@" > "$d/$n.argv"
            for a in "$@"; do [ "$a" = @- ] && cat > "$d/$n.stdin"; done
            while [ $# -gt 0 ]; do
              case "$1" in -o) out="$2" ;; http*) url="$1" ;; esac
              shift
            done
            case "$url" in
              *api.github.com*) [ {api_exit} -eq 0 ] || exit {api_exit}; echo '{release}' > "$out" ;;
              *) {asset_cmd} ;;
            esac
            """
        )
    )
    fake_curl.chmod(0o755)
    if stub_cat_exit is not None:
        (bin_dir / "cat").write_text(f"#!/bin/sh\nexit {stub_cat_exit}\n")
        (bin_dir / "cat").chmod(0o755)

    tmpdir = tmp_path / "tmp dir"
    tmpdir.mkdir()
    result = subprocess.run(
        [*shell, script],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "TARGETARCH": "amd64", "TMPDIR": str(tmpdir)},
        capture_output=True,
        text=True,
    )
    return result, calls, prefix, tmpdir


PEBBLE_SHELLS = pytest.mark.parametrize(
    "shell", [["bash", "-euxo", "pipefail", "-c"], ["sh", "-xc"]], ids=["bash-strict", "sh-xtrace"]
)


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the rendered script")
@PEBBLE_SHELLS
@pytest.mark.parametrize("token", ["s3cret", "", None], ids=["token", "empty-file", "missing-file"])
def test_pebble_install_authenticates_only_api_request(environment_with_macros, tmp_path, shell, token):
    # The asset download fails so the test also checks that the temp dir is cleaned up on failure.
    result, calls, prefix, tmpdir = run_pebble_install(environment_with_macros, tmp_path, shell, token)

    assert result.returncode == 22
    assert (calls / "1.argv").read_text().splitlines()[:5] == [
        "-q",
        "-fsS",
        "-H",
        "@-",
        "https://api.github.com/repos/canonical/pebble/releases/latest",
    ]
    assert (calls / "1.argv").read_text().splitlines()[5] == "-o"
    assert (calls / "1.stdin").read_text() == ("Authorization: Bearer s3cret\n" if token == "s3cret" else "\n")
    asset_argv = (calls / "2.argv").read_text().splitlines()
    assert asset_argv[0] == "-fsSL"
    assert "-H" not in asset_argv and not any("Authorization" in a for a in asset_argv)
    assert not (calls / "2.stdin").exists()
    argv_and_output = "".join(f.read_text() for f in calls.glob("*.argv")) + result.stdout + result.stderr
    assert "s3cret" not in argv_and_output
    assert list(tmpdir.iterdir()) == []


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the rendered script")
@PEBBLE_SHELLS
def test_pebble_install_api_failure_stops_before_asset(environment_with_macros, tmp_path, shell):
    result, calls, prefix, tmpdir = run_pebble_install(environment_with_macros, tmp_path, shell, "s3cret", api_exit=22)

    assert result.returncode == 22
    assert [f.name for f in calls.glob("*.argv")] == ["1.argv"]
    assert list(tmpdir.iterdir()) == []


@PEBBLE_SHELLS
def test_pebble_install_secret_read_failure_makes_no_request(environment_with_macros, tmp_path, shell):
    result, calls, prefix, tmpdir = run_pebble_install(
        environment_with_macros, tmp_path, shell, "s3cret", stub_cat_exit=17
    )

    assert result.returncode == 17
    assert list(calls.iterdir()) == []


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the rendered script")
def test_pebble_install_installs_verified_archive(environment_with_macros, tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    (content / "pebble").write_text("#!/bin/sh\n")
    (content / "COPYING").write_text("GPL\n")
    tarball = tmp_path / PEBBLE_ASSET
    with tarfile.open(tarball, "w:gz") as tar:
        tar.add(content / "pebble", "pebble")
        tar.add(content / "COPYING", "COPYING")

    result, calls, prefix, tmpdir = run_pebble_install(
        environment_with_macros, tmp_path, ["bash", "-euxo", "pipefail", "-c"], "s3cret", tarball=tarball
    )

    assert result.returncode == 0, result.stderr
    assert (prefix / "bin" / "pebble").read_text() == "#!/bin/sh\n"
    assert (prefix / "share" / "doc" / "pebble" / "COPYING").read_text() == "GPL\n"
    assert list(tmpdir.iterdir()) == []


def test_pebble_service_macros(environment_with_macros):
    template = textwrap.dedent(
        """\
        {%- import "pebble.j2" as pebble -%}
        {{ pebble.configure("app files/service.yaml", "app:app") }}
        USER app
        {{ pebble.entrypoint() }}
        """
    )
    expected = textwrap.dedent(
        """\
        ENV PEBBLE=/var/lib/posit-pebble
        RUN command -v pebble >/dev/null || { echo "Pebble must be installed and on PATH" >&2; exit 1; }; \\
            install -d -m 0755 "$PEBBLE/layers" && chmod 0750 "$PEBBLE" && \\
            chown "app:app" "$PEBBLE"
        COPY --chmod=0644 ["app files/service.yaml", "/var/lib/posit-pebble/layers/001-product.yaml"]
        USER app
        ENTRYPOINT ["pebble", "run", "--verbose"]
        """
    )
    rendered = environment_with_macros.from_string(template).render()
    assert rendered == expected

    run = rendered.split("\nCOPY ", 1)[0].split("\nRUN ", 1)[1]
    result = subprocess.run(["/bin/sh", "-c", run], env={"PATH": "/nonexistent"}, capture_output=True, text=True)
    assert result.returncode == 1
    assert result.stderr == "Pebble must be installed and on PATH\n"


class TestPythonMacros:
    def test_declare_build_arg_default(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.declare_build_arg() }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG PYTHON_VERSION
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_declare_build_arg_alternate_name(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.declare_build_arg(name="MY_VERSION_OVERRIDE") }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG MY_VERSION_OVERRIDE
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_declare_build_arg_with_default(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.declare_build_arg(default="3.13.7") }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG PYTHON_VERSION=3.13.7
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_arg(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.build_arg() }}
            """
        )
        expected = textwrap.dedent(
            """\
            $PYTHON_VERSION
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_arg_alternate_name(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.build_arg("MY_VERSION_OVERRIDE") }}
            """
        )
        expected = textwrap.dedent(
            """\
            $MY_VERSION_OVERRIDE
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_stage(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.build_stage(["3.12.11", "3.11.9"]) }}
            """
        )
        expected = textwrap.dedent(
            """\
            FROM ghcr.io/astral-sh/uv:debian-slim AS python-builder

            ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
            ENV UV_PYTHON_INSTALL_DIR=/opt/python
            ENV UV_PYTHON_PREFERENCE=only-managed
            RUN uv python install --python-downloads-json-url https://raw.githubusercontent.com/astral-sh/uv/refs/heads/main/crates/uv-python-managed/download-metadata.json 3.12.11 3.11.9
            RUN mv /opt/python/cpython-3.12.11-linux-*/ /opt/python/3.12.11 && \\
                mv /opt/python/cpython-3.11.9-linux-*/ /opt/python/3.11.9

            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_stage_string_input(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.build_stage("3.12.11, 3.11.9") }}
            """
        )
        expected = textwrap.dedent(
            """\
            FROM ghcr.io/astral-sh/uv:debian-slim AS python-builder

            ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
            ENV UV_PYTHON_INSTALL_DIR=/opt/python
            ENV UV_PYTHON_PREFERENCE=only-managed
            RUN uv python install --python-downloads-json-url https://raw.githubusercontent.com/astral-sh/uv/refs/heads/main/crates/uv-python-managed/download-metadata.json 3.12.11 3.11.9
            RUN mv /opt/python/cpython-3.12.11-linux-*/ /opt/python/3.12.11 && \\
                mv /opt/python/cpython-3.11.9-linux-*/ /opt/python/3.11.9

            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_stage_with_build_arg(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.build_stage(python.build_arg(), prerun=python.declare_build_arg()) }}
            """
        )
        expected = textwrap.dedent(
            """\
            FROM ghcr.io/astral-sh/uv:debian-slim AS python-builder

            ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
            ENV UV_PYTHON_INSTALL_DIR=/opt/python
            ENV UV_PYTHON_PREFERENCE=only-managed

            ARG PYTHON_VERSION
            RUN uv python install --python-downloads-json-url https://raw.githubusercontent.com/astral-sh/uv/refs/heads/main/crates/uv-python-managed/download-metadata.json $PYTHON_VERSION
            RUN mv /opt/python/cpython-$PYTHON_VERSION-linux-*/ /opt/python/$PYTHON_VERSION

            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_get_version_directory(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.get_version_directory("3.12.11") }}"""
        )
        expected = "/opt/python/3.12.11"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_copy_from_build_stage(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.copy_from_build_stage() }}"""
        )
        expected = "COPY --from=python-builder /opt/python /opt/python"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    PYTHON_LINK_COPY = "COPY --from=python-builder /opt/python /opt/python\n\n"

    @staticmethod
    def _python_link_run(directory):
        return link_run("/opt/python", directory, ["python", "python3", "pip", "pip3"])

    @pytest.mark.parametrize(
        "versions,directory",
        [
            pytest.param('["3.12.11", "3.13.7"]', "/opt/python/3.13.7", id="list"),
            pytest.param('["3.13.7", "3.9.20"]', "/opt/python/3.13.7", id="numeric-ordering"),
            pytest.param('["3.13.7", "3.14.0rc1"]', "/opt/python/3.13.7", id="stable-beats-prerelease"),
            pytest.param('"3.12.11,3.13.7"', "/opt/python/3.13.7", id="string"),
            pytest.param('["3.12.11"]', "/opt/python/3.12.11", id="single"),
            pytest.param('"${PYTHON_VERSION}"', "/opt/python/${PYTHON_VERSION}", id="placeholder"),
            pytest.param("python.build_arg()", "/opt/python/$PYTHON_VERSION", id="build-arg"),
        ],
    )
    def test_copy_from_build_stage_link_to_path_with_versions(self, environment_with_macros, versions, directory):
        template = (
            '{%- import "python.j2" as python -%}\n'
            "{{ python.copy_from_build_stage(versions=" + versions + ", link_to_path=True) }}"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == self.PYTHON_LINK_COPY + self._python_link_run(directory)

    @pytest.mark.parametrize("versions", ["[]", "''"])
    def test_copy_from_build_stage_link_to_path_empty_versions_raises(self, environment_with_macros, versions):
        """An empty versions value is an error from maxVersion."""
        template = (
            '{%- import "python.j2" as python -%}'
            "{{ python.copy_from_build_stage(versions=" + versions + ", link_to_path=True) }}"
        )
        with pytest.raises(BakeryTemplateError, match="maxVersion"):
            environment_with_macros.from_string(template).render()

    def test_copy_from_build_stage_versions_ignored_without_link(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.copy_from_build_stage(versions=["3.12.11", "3.13.7"]) }}"""
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == "COPY --from=python-builder /opt/python /opt/python"

    @pytest.mark.parametrize("call", ["", "versions=None, "])
    def test_copy_from_build_stage_link_to_path_without_versions_raises(self, environment_with_macros, call):
        template = (
            '{%- import "python.j2" as python -%}{{ python.copy_from_build_stage(' + call + "link_to_path=True) }}"
        )
        with pytest.raises(BakeryTemplateError, match="versions.*required"):
            environment_with_macros.from_string(template).render()

    def test_copy_from_build_stage_zero_args_unchanged(self, environment_with_macros):
        template = '{%- import "python.j2" as python -%}{{ python.copy_from_build_stage(link_to_path=False) }}'
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == "COPY --from=python-builder /opt/python /opt/python"

    @pytest.mark.parametrize(
        "python_version,break_system_packages,expected",
        [
            pytest.param(
                "3.12.11",
                True,
                "/opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages",
                id="with-break-system-packages",
            ),
            pytest.param(
                "3.12.11",
                False,
                "/opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade",
                id="without-break-system-packages",
            ),
        ],
    )
    def test_pip_install_command(self, environment_with_macros, python_version, break_system_packages, expected):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.pip_install_command(python_version, break_system_packages) }}"""
        )
        rendered = environment_with_macros.from_string(template).render(
            python_version=python_version, break_system_packages=break_system_packages
        )
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                ("'3.12.11'", ["numpy", "pandas"], None, True),
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                        numpy \\
                        pandas"""
                ),
                id="only-packages-list",
            ),
            pytest.param(
                ("'3.12.11'", "'numpy,pandas'", None, True),
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                        numpy \\
                        pandas"""
                ),
                id="only-packages-string",
            ),
            pytest.param(
                ("'3.12.11'", None, ["/tmp/requirements.txt"], True),
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                        -r /tmp/requirements.txt && \\
                    rm -f /tmp/requirements.txt"""
                ),
                id="only-requirements-list-clean",
            ),
            pytest.param(
                ("'3.12.11'", None, "'/tmp/requirements.txt'", True),
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                        -r /tmp/requirements.txt && \\
                    rm -f /tmp/requirements.txt"""
                ),
                id="only-requirements-string-clean",
            ),
            pytest.param(
                ("'3.12.11'", None, ["/tmp/requirements.txt"], False),
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                        -r /tmp/requirements.txt"""
                ),
                id="only-requirements-list-noclean",
            ),
            pytest.param(
                ("'3.12.11'", ["numpy", "pandas"], ["/tmp/requirements.txt"], True),
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                        numpy \\
                        pandas \\
                        -r /tmp/requirements.txt && \\
                    rm -f /tmp/requirements.txt"""
                ),
                id="packages-and-requirements-clean",
            ),
            pytest.param(
                ("'3.12.11'", ["numpy", "pandas"], ["/tmp/requirements.txt", "/tmp/dev-requirements.txt"], True),
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                        numpy \\
                        pandas \\
                        -r /tmp/requirements.txt \\
                        -r /tmp/dev-requirements.txt && \\
                    rm -f /tmp/requirements.txt /tmp/dev-requirements.txt"""
                ),
                id="packages-and-multiple-requirements-clean",
            ),
            pytest.param(
                ("'3.12.11'", ["numpy", "pandas"], ["/tmp/requirements.txt"], False),
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                        numpy \\
                        pandas \\
                        -r /tmp/requirements.txt"""
                ),
                id="packages-and-requirements-noclean",
            ),
        ],
    )
    def test_install_packages(self, environment_with_macros, input, expected):
        template = (
            '{%- import "python.j2" as python -%}\n'
            "{{ python.install_packages(" + ", ".join([str(i) for i in input]) + ") }}"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                (["3.12.11", "3.11.9"], ["numpy", "pandas"], None, True),
                textwrap.dedent(
                    """\
                    RUN /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            numpy \\
                            pandas
                    RUN /opt/python/3.11.9/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            numpy \\
                            pandas"""
                ),
                id="multi-version-packages",
            ),
            pytest.param(
                ("'3.12.11,3.11.9'", ["numpy", "pandas"], None, True),
                textwrap.dedent(
                    """\
                    RUN /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            numpy \\
                            pandas
                    RUN /opt/python/3.11.9/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            numpy \\
                            pandas"""
                ),
                id="string-version-packages",
            ),
            pytest.param(
                (["3.12.11", "3.11.9"], None, "'/tmp/requirements.txt'", True),
                textwrap.dedent(
                    """\
                    RUN /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            -r /tmp/requirements.txt && \\
                        rm -f /tmp/requirements.txt
                    RUN /opt/python/3.11.9/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            -r /tmp/requirements.txt && \\
                        rm -f /tmp/requirements.txt"""
                ),
                id="multi-version-requirements-clean",
            ),
            pytest.param(
                (["3.12.11", "3.11.9"], ["numpy", "pandas"], "'/tmp/requirements.txt'", True),
                textwrap.dedent(
                    """\
                    RUN /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            numpy \\
                            pandas \\
                            -r /tmp/requirements.txt && \\
                        rm -f /tmp/requirements.txt
                    RUN /opt/python/3.11.9/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            numpy \\
                            pandas \\
                            -r /tmp/requirements.txt && \\
                        rm -f /tmp/requirements.txt"""
                ),
                id="multi-version-packages-requirements-clean",
            ),
            pytest.param(
                (["3.12.11", "3.11.9"], ["numpy", "pandas"], "'/tmp/requirements.txt'", False),
                textwrap.dedent(
                    """\
                    RUN /opt/python/3.12.11/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            numpy \\
                            pandas \\
                            -r /tmp/requirements.txt
                    RUN /opt/python/3.11.9/bin/pip install --no-cache-dir --upgrade --break-system-packages \\
                            numpy \\
                            pandas \\
                            -r /tmp/requirements.txt"""
                ),
                id="multi-version-packages-requirements-noclean",
            ),
        ],
    )
    def test_run_install_packages(self, environment_with_macros, input, expected):
        template = (
            '{%- import "python.j2" as python -%}\n'
            "{{ python.run_install_packages(" + ", ".join([str(i) for i in input]) + ") }}"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_symlink_version(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.symlink_version("3.12.11", "/opt/python/default") }}"""
        )
        expected = "ln -s /opt/python/3.12.11 /opt/python/default"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_symlink_binary(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.symlink_binary("3.12.11", "python", "/usr/local/bin/python3.12") }}"""
        )
        expected = "ln -s /opt/python/3.12.11/bin/python /usr/local/bin/python3.12"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_symlink_binaries(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            RUN {{ python.symlink_version("3.12.11", "/opt/python/default") }} && \\
                {{ python.symlink_binary("3.12.11", "python", "/usr/local/bin/python3.12") }} && \\
                {{ python.symlink_binary("3.12.11", "pip", "/usr/local/bin/pip3.12") }}
            """
        )
        expected = textwrap.dedent(
            """\
            RUN ln -s /opt/python/3.12.11 /opt/python/default && \\
                ln -s /opt/python/3.12.11/bin/python /usr/local/bin/python3.12 && \\
                ln -s /opt/python/3.12.11/bin/pip /usr/local/bin/pip3.12
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_jupyterlab_workbench_default(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.install_jupyterlab_workbench("3.12.11") }}
            """
        )
        expected = textwrap.dedent(
            """\
            /opt/python/3.12.11/bin/python -m venv /opt/python/jupyter && \\
            /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
            /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade \\
                "jupyterlab" \\
                notebook \\
                "pwb_jupyterlab" && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/tests && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/galata && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/tornado/test && \\
            rm -f /opt/python/jupyter/lib/python*/site-packages/jupyterlab/staging/yarn.lock && \\
            ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_jupyterlab_workbench_version_pins(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.install_jupyterlab_workbench("3.12.11", jupyterlab_version_pin="<5", pwb_jupyterlab_version_pin="<2") }}
            """
        )
        expected = textwrap.dedent(
            """\
            /opt/python/3.12.11/bin/python -m venv /opt/python/jupyter && \\
            /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
            /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade \\
                "jupyterlab<5" \\
                notebook \\
                "pwb_jupyterlab<2" && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/tests && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/galata && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/tornado/test && \\
            rm -f /opt/python/jupyter/lib/python*/site-packages/jupyterlab/staging/yarn.lock && \\
            ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_jupyterlab_workbench_extra_packages(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.install_jupyterlab_workbench("3.12.11", extra_packages=["numpy", "pandas"]) }}
            """
        )
        expected = textwrap.dedent(
            """\
            /opt/python/3.12.11/bin/python -m venv /opt/python/jupyter && \\
            /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
            /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade \\
                "jupyterlab" \\
                notebook \\
                "pwb_jupyterlab" \\
                numpy \\
                pandas && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/tests && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/galata && \\
            rm -rf /opt/python/jupyter/lib/python*/site-packages/tornado/test && \\
            rm -f /opt/python/jupyter/lib/python*/site-packages/jupyterlab/staging/yarn.lock && \\
            ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_jupyterlab_workbench_custom_venv_name(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.install_jupyterlab_workbench("3.12.11", jupyter_venv_name="lab") }}
            """
        )
        expected = textwrap.dedent(
            """\
            /opt/python/3.12.11/bin/python -m venv /opt/python/lab && \\
            /opt/python/lab/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
            /opt/python/lab/bin/pip install --no-cache-dir --upgrade \\
                "jupyterlab" \\
                notebook \\
                "pwb_jupyterlab" && \\
            rm -rf /opt/python/lab/lib/python*/site-packages/jupyterlab/tests && \\
            rm -rf /opt/python/lab/lib/python*/site-packages/jupyterlab/galata && \\
            rm -rf /opt/python/lab/lib/python*/site-packages/tornado/test && \\
            rm -f /opt/python/lab/lib/python*/site-packages/jupyterlab/staging/yarn.lock && \\
            ln -s /opt/python/lab/bin/jupyter /usr/local/bin/jupyter
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "strip_tests,strip_staging,expected",
        [
            pytest.param(
                True,
                True,
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/python -m venv /opt/python/jupyter && \\
                    /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
                    /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade \\
                        "jupyterlab" \\
                        notebook \\
                        "pwb_jupyterlab" && \\
                    rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/tests && \\
                    rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/galata && \\
                    rm -rf /opt/python/jupyter/lib/python*/site-packages/tornado/test && \\
                    rm -f /opt/python/jupyter/lib/python*/site-packages/jupyterlab/staging/yarn.lock && \\
                    ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
                    """
                ),
                id="strip-both",
            ),
            pytest.param(
                True,
                False,
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/python -m venv /opt/python/jupyter && \\
                    /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
                    /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade \\
                        "jupyterlab" \\
                        notebook \\
                        "pwb_jupyterlab" && \\
                    rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/tests && \\
                    rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/galata && \\
                    rm -rf /opt/python/jupyter/lib/python*/site-packages/tornado/test && \\
                    ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
                    """
                ),
                id="strip-tests-only",
            ),
            pytest.param(
                False,
                True,
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/python -m venv /opt/python/jupyter && \\
                    /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
                    /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade \\
                        "jupyterlab" \\
                        notebook \\
                        "pwb_jupyterlab" && \\
                    rm -f /opt/python/jupyter/lib/python*/site-packages/jupyterlab/staging/yarn.lock && \\
                    ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
                    """
                ),
                id="strip-staging-only",
            ),
            pytest.param(
                False,
                False,
                textwrap.dedent(
                    """\
                    /opt/python/3.12.11/bin/python -m venv /opt/python/jupyter && \\
                    /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
                    /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade \\
                        "jupyterlab" \\
                        notebook \\
                        "pwb_jupyterlab" && \\
                    ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
                    """
                ),
                id="strip-neither",
            ),
        ],
    )
    def test_install_jupyterlab_workbench_strip_toggles(
        self, environment_with_macros, strip_tests, strip_staging, expected
    ):
        template = textwrap.dedent(
            f"""\
            {{%- import "python.j2" as python -%}}
            {{{{ python.install_jupyterlab_workbench("3.12.11", strip_tests={strip_tests}, strip_staging={strip_staging}) }}}}
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_install_jupyterlab_workbench_default(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.run_install_jupyterlab_workbench("3.12.11") }}
            """
        )
        expected = textwrap.dedent(
            """\
            RUN /opt/python/3.12.11/bin/python -m venv /opt/python/jupyter && \\
                /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
                /opt/python/jupyter/bin/pip install --no-cache-dir --upgrade \\
                    "jupyterlab" \\
                    notebook \\
                    "pwb_jupyterlab" && \\
                rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/tests && \\
                rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/galata && \\
                rm -rf /opt/python/jupyter/lib/python*/site-packages/tornado/test && \\
                rm -f /opt/python/jupyter/lib/python*/site-packages/jupyterlab/staging/yarn.lock && \\
                ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_install_jupyterlab_workbench_passes_args_through(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.run_install_jupyterlab_workbench("3.12.11", jupyter_venv_name="lab", jupyterlab_version_pin="<5", strip_tests=False, strip_staging=False) }}
            """
        )
        expected = textwrap.dedent(
            """\
            RUN /opt/python/3.12.11/bin/python -m venv /opt/python/lab && \\
                /opt/python/lab/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \\
                /opt/python/lab/bin/pip install --no-cache-dir --upgrade \\
                    "jupyterlab<5" \\
                    notebook \\
                    "pwb_jupyterlab" && \\
                ln -s /opt/python/lab/bin/jupyter /usr/local/bin/jupyter
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    UV_PYTHON_INSTALL = (
        "uv python install --no-bin --no-cache --install-dir /opt/python --python-downloads-json-url "
        "https://raw.githubusercontent.com/astral-sh/uv/refs/heads/main/crates/uv-python-managed/download-metadata.json"
    )

    @pytest.mark.parametrize(
        "call,url",
        [
            pytest.param("python.run_install_uv()", "https://astral.sh/uv/install.sh", id="latest"),
            pytest.param('python.run_install_uv("0.13.12")', "https://astral.sh/uv/0.13.12/install.sh", id="pinned"),
            pytest.param(
                'python.run_install_uv(python.build_arg("UV_VERSION"))',
                "https://astral.sh/uv/$UV_VERSION/install.sh",
                id="build-arg",
            ),
        ],
    )
    def test_run_install_uv(self, environment_with_macros, call, url):
        template = '{%- import "python.j2" as python -%}{{ ' + call + " }}"
        expected = textwrap.dedent(
            f"""\
            ADD {url} /tmp/uv-install.sh
            RUN UV_UNMANAGED_INSTALL=/usr/local/bin sh /tmp/uv-install.sh && \\
                rm -f /tmp/uv-install.sh"""
        )
        assert environment_with_macros.from_string(template).render() == expected

    def test_install_python(self, environment_with_macros):
        template = '{%- import "python.j2" as python -%}{{ python.install_python("3.12.11") }}'
        expected = textwrap.dedent(
            f"""\
            {self.UV_PYTHON_INSTALL} 3.12.11 && \\
            mv -T /opt/python/cpython-3.12.11-linux-*/ /opt/python/3.12.11 && \\
            find /opt/python -maxdepth 1 -name 'cpython-*' -xtype l -delete"""
        )
        assert environment_with_macros.from_string(template).render() == expected

    @pytest.mark.parametrize("versions", ['["3.12.11", "3.13.7"]', '"3.12.11, 3.13.7"'])
    def test_run_install_python(self, environment_with_macros, versions):
        template = '{%- import "python.j2" as python -%}{{ python.run_install_python(' + versions + ") }}"
        expected = textwrap.dedent(
            f"""\
            RUN {self.UV_PYTHON_INSTALL} 3.12.11 && \\
                mv -T /opt/python/cpython-3.12.11-linux-*/ /opt/python/3.12.11 && \\
                find /opt/python -maxdepth 1 -name 'cpython-*' -xtype l -delete
            RUN {self.UV_PYTHON_INSTALL} 3.13.7 && \\
                mv -T /opt/python/cpython-3.13.7-linux-*/ /opt/python/3.13.7 && \\
                find /opt/python -maxdepth 1 -name 'cpython-*' -xtype l -delete"""
        )
        assert environment_with_macros.from_string(template).render() == expected

    def test_run_install_python_build_arg(self, environment_with_macros):
        template = '{%- import "python.j2" as python -%}{{ python.run_install_python(python.build_arg()) }}'
        rendered = environment_with_macros.from_string(template).render()
        assert rendered.startswith(f"RUN {self.UV_PYTHON_INSTALL} $PYTHON_VERSION && \\\n")
        assert "mv -T /opt/python/cpython-$PYTHON_VERSION-linux-*/ /opt/python/$PYTHON_VERSION" in rendered

    @pytest.mark.parametrize(
        "versions,directory",
        [
            pytest.param('["3.12.11", "3.13.7"]', "/opt/python/3.13.7", id="list"),
            pytest.param("python.build_arg()", "/opt/python/$PYTHON_VERSION", id="build-arg"),
        ],
    )
    def test_run_install_python_link_to_path(self, environment_with_macros, versions, directory):
        template = (
            '{%- import "python.j2" as python -%}{{ python.run_install_python(' + versions + ", link_to_path=True) }}"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered.endswith("\n\n" + self._python_link_run(directory))

    def test_uv_pip_install_command(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.uv_pip_install_command("3.12.11") }}
            {{ python.uv_pip_install_command("3.12.11", break_system_packages=False) }}"""
        )
        expected = textwrap.dedent(
            """\
            uv pip install --no-cache --compile-bytecode --upgrade --python /opt/python/3.12.11/bin/python --break-system-packages
            uv pip install --no-cache --compile-bytecode --upgrade --python /opt/python/3.12.11/bin/python"""
        )
        assert environment_with_macros.from_string(template).render() == expected

    def test_uv_install_packages(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.uv_install_packages("3.12.11", packages="numpy,pandas", requirements_files="/tmp/requirements.txt") }}"""
        )
        expected = textwrap.dedent(
            """\
            uv pip install --no-cache --compile-bytecode --upgrade --python /opt/python/3.12.11/bin/python --break-system-packages \\
                numpy \\
                pandas \\
                -r /tmp/requirements.txt && \\
            rm -f /tmp/requirements.txt"""
        )
        assert environment_with_macros.from_string(template).render() == expected

    def test_run_uv_install_packages_cleans_after_last_version(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.run_uv_install_packages(["3.12.11", "3.13.7"], requirements_file="/tmp/requirements.txt") }}"""
        )
        expected = textwrap.dedent(
            """\
            RUN uv pip install --no-cache --compile-bytecode --upgrade --python /opt/python/3.12.11/bin/python --break-system-packages \\
                    -r /tmp/requirements.txt
            RUN uv pip install --no-cache --compile-bytecode --upgrade --python /opt/python/3.13.7/bin/python --break-system-packages \\
                    -r /tmp/requirements.txt && \\
                rm -f /tmp/requirements.txt"""
        )
        assert environment_with_macros.from_string(template).render() == expected

    def test_run_uv_install_jupyterlab_workbench(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "python.j2" as python -%}
            {{ python.run_uv_install_jupyterlab_workbench(["3.12.11", "3.13.7"], jupyterlab_version_pin="<5", pwb_jupyterlab_version_pin="<2", extra_packages=["ipykernel"], strip_staging=False) }}
            """
        )
        expected = textwrap.dedent(
            """\
            RUN uv venv --no-cache --python /opt/python/3.12.11/bin/python /opt/python/jupyter && \\
                uv pip install --no-cache --compile-bytecode --upgrade --python /opt/python/jupyter/bin/python \\
                    pip \\
                    setuptools \\
                    wheel \\
                    "jupyterlab<5" \\
                    notebook \\
                    "pwb_jupyterlab<2" \\
                    ipykernel && \\
                rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/tests && \\
                rm -rf /opt/python/jupyter/lib/python*/site-packages/jupyterlab/galata && \\
                rm -rf /opt/python/jupyter/lib/python*/site-packages/tornado/test && \\
                ln -s /opt/python/jupyter/bin/jupyter /usr/local/bin/jupyter
            """
        )
        assert environment_with_macros.from_string(template).render() == expected


class TestQuartoMacros:
    def test_declare_build_arg_default(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.declare_build_arg() }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG QUARTO_VERSION
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_declare_build_arg_alternate_name(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.declare_build_arg(name="MY_VERSION_OVERRIDE") }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG MY_VERSION_OVERRIDE
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_declare_build_arg_with_default(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.declare_build_arg(default="1.8.26") }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG QUARTO_VERSION=1.8.26
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_arg(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.build_arg() }}
            """
        )
        expected = textwrap.dedent(
            """\
            $QUARTO_VERSION
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_arg_alternate_name(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.build_arg("MY_VERSION_OVERRIDE") }}
            """
        )
        expected = textwrap.dedent(
            """\
            $MY_VERSION_OVERRIDE
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_get_directory(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.get_directory("1.8.24") }}"""
        )
        expected = "/opt/quarto"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_get_version_directory(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.get_version_directory("1.8.24") }}"""
        )
        expected = "/opt/quarto"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_github_token_secret_mount(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.github_token_secret_mount() }}"""
        )
        expected = "--mount=type=secret,id=github_token,required=false"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "update_path,home_path,expected",
        [
            pytest.param(
                True,
                None,
                "(if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; CI=true /opt/quarto/1.8.24/bin/quarto install tinytex --no-prompt --update-path)",
                id="with-update-path",
            ),
            pytest.param(
                False,
                None,
                "(if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; CI=true /opt/quarto/1.8.24/bin/quarto install tinytex --no-prompt)",
                id="without-update-path",
            ),
            pytest.param(
                False,
                "/root",
                '(if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; HOME="/root" CI=true /opt/quarto/1.8.24/bin/quarto install tinytex --no-prompt) && "/root"/.TinyTeX/bin/*/tlmgr conf texmf TEXMFVAR \'~/.texlive/texmf-var\'',
                id="with-home-path",
            ),
            pytest.param(
                True,
                "/root",
                '(if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; HOME="/root" CI=true /opt/quarto/1.8.24/bin/quarto install tinytex --no-prompt --update-path) && "/root"/.TinyTeX/bin/*/tlmgr conf texmf TEXMFVAR \'~/.texlive/texmf-var\'',
                id="with-home-path-and-update-path",
            ),
        ],
    )
    def test_install_tinytex_command(self, environment_with_macros, update_path, home_path, expected):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.install_tinytex_command("/opt/quarto/1.8.24/bin/quarto", update_path, home_path) }}"""
        )
        rendered = environment_with_macros.from_string(template).render(update_path=update_path, home_path=home_path)
        assert rendered == expected

    @pytest.mark.parametrize("token", ["ghp_dummy_s3cret", "ghp_dummy_s3cret\n", None])
    def test_install_tinytex_command_never_traces_token(self, environment_with_macros, tmp_path, token):
        rendered = environment_with_macros.from_string(
            '{%- import "quarto.j2" as quarto -%}{{ quarto.install_tinytex_command(quarto_bin) }}'
        ).render(quarto_bin=str(tmp_path / "quarto"))
        secret = tmp_path / "github_token"
        if token:
            secret.write_text(token)
        # Stub quarto records the GH_TOKEN it received without echoing it.
        stub = tmp_path / "quarto"
        stub.write_text('#!/bin/sh\nprintf "%s" "${GH_TOKEN:-}" > "$0.env"\n')
        stub.chmod(0o755)

        result = subprocess.run(
            ["bash", "-euxo", "pipefail", "-c", rendered.replace("/run/secrets/github_token", str(secret))],
            capture_output=True,
            text=True,
        )

        assert result.returncode == 0, result.stderr
        assert "s3cret" not in result.stdout + result.stderr
        assert "install tinytex" in result.stderr  # the quarto command itself is still traced
        assert (tmp_path / "quarto.env").read_text() == (token or "").strip()

    @pytest.mark.parametrize(
        "with_tinytex,tinytex_update_path,tinytex_home_path,expected",
        [
            pytest.param(
                False,
                False,
                None,
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        quarto=1.8.24 && \\
                    apt-mark hold quarto && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="without-tinytex",
            ),
            pytest.param(
                False,
                True,
                None,
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        quarto=1.8.24 && \\
                    apt-mark hold quarto && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/*"""
                ),
                id="without-tinytex-update-path-no-effect",
            ),
            pytest.param(
                True,
                False,
                None,
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        quarto=1.8.24 \\
                        xz-utils && \\
                    apt-mark hold quarto && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/* && \\
                    (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; CI=true /opt/quarto/bin/quarto install tinytex --no-prompt)"""
                ),
                id="with-tinytex",
            ),
            pytest.param(
                True,
                True,
                None,
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        quarto=1.8.24 \\
                        xz-utils && \\
                    apt-mark hold quarto && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/* && \\
                    (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; CI=true /opt/quarto/bin/quarto install tinytex --no-prompt --update-path)"""
                ),
                id="with-tinytex-update-path",
            ),
            pytest.param(
                True,
                False,
                "/root",
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        quarto=1.8.24 \\
                        xz-utils && \\
                    apt-mark hold quarto && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/* && \\
                    (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; HOME="/root" CI=true /opt/quarto/bin/quarto install tinytex --no-prompt) && "/root"/.TinyTeX/bin/*/tlmgr conf texmf TEXMFVAR '~/.texlive/texmf-var'"""
                ),
                id="with-tinytex-home-path",
            ),
            pytest.param(
                True,
                True,
                "/root",
                textwrap.dedent(
                    """\
                    apt-get update -yqq && \\
                    apt-get install -yqq --no-install-recommends \\
                        quarto=1.8.24 \\
                        xz-utils && \\
                    apt-mark hold quarto && \\
                    apt-get clean -yqq && \\
                    rm -rf /var/lib/apt/lists/* && \\
                    (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; HOME="/root" CI=true /opt/quarto/bin/quarto install tinytex --no-prompt --update-path) && "/root"/.TinyTeX/bin/*/tlmgr conf texmf TEXMFVAR '~/.texlive/texmf-var'"""
                ),
                id="with-tinytex-home-path-update-path",
            ),
        ],
    )
    def test_install(self, environment_with_macros, with_tinytex, tinytex_update_path, tinytex_home_path, expected):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.install(version, with_tinytex, tinytex_update_path, tinytex_home_path) }}"""
        )
        rendered = environment_with_macros.from_string(template).render(
            version="1.8.24",
            with_tinytex=with_tinytex,
            tinytex_update_path=tinytex_update_path,
            tinytex_home_path=tinytex_home_path,
        )
        assert rendered == expected

    def test_install_rhel(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.install("1.8.24", os_family="rhel") }}"""
        )
        expected = textwrap.dedent(
            """\
            dnf install -yq \\
                quarto-1.8.24 \\
                'dnf-command(versionlock)' && \\
            dnf versionlock add quarto && \\
            dnf clean all -yq"""
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_rhel_with_tinytex(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.install("1.8.24", with_tinytex=True, os_family="rhel") }}"""
        )
        expected = textwrap.dedent(
            """\
            dnf install -yq \\
                quarto-1.8.24 \\
                'dnf-command(versionlock)' \\
                xz && \\
            dnf versionlock add quarto && \\
            dnf clean all -yq && \\
            (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; CI=true /opt/quarto/bin/quarto install tinytex --no-prompt)"""
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_rejects_invalid_os_family(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.install("1.8.24", os_family="sles") }}"""
        )
        with pytest.raises(Exception, match="Unsupported os_family"):
            environment_with_macros.from_string(template).render()

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                (["1.8.24"], False, False, None),
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            quarto=1.8.24 && \\
                        apt-mark hold quarto && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*"""
                ),
                id="single-version-no-tinytex",
            ),
            pytest.param(
                (["1.8.24"], True, False, None),
                textwrap.dedent(
                    """\
                    RUN --mount=type=secret,id=github_token,required=false apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            quarto=1.8.24 \\
                            xz-utils && \\
                        apt-mark hold quarto && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/* && \\
                        (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; CI=true /opt/quarto/bin/quarto install tinytex --no-prompt)"""
                ),
                id="single-version-with-tinytex",
            ),
            pytest.param(
                (["1.8.24"], True, True, None),
                textwrap.dedent(
                    """\
                    RUN --mount=type=secret,id=github_token,required=false apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            quarto=1.8.24 \\
                            xz-utils && \\
                        apt-mark hold quarto && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/* && \\
                        (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; CI=true /opt/quarto/bin/quarto install tinytex --no-prompt --update-path)"""
                ),
                id="single-version-with-tinytex-update-path",
            ),
            pytest.param(
                (["1.8.24"], True, False, "/root"),
                textwrap.dedent(
                    """\
                    RUN --mount=type=secret,id=github_token,required=false apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            quarto=1.8.24 \\
                            xz-utils && \\
                        apt-mark hold quarto && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/* && \\
                        (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; HOME="/root" CI=true /opt/quarto/bin/quarto install tinytex --no-prompt) && "/root"/.TinyTeX/bin/*/tlmgr conf texmf TEXMFVAR '~/.texlive/texmf-var'"""
                ),
                id="single-version-with-tinytex-home-path",
            ),
            pytest.param(
                (["1.8.24"], True, True, "/root"),
                textwrap.dedent(
                    """\
                    RUN --mount=type=secret,id=github_token,required=false apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            quarto=1.8.24 \\
                            xz-utils && \\
                        apt-mark hold quarto && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/* && \\
                        (if [ -s /run/secrets/github_token ]; then read -r GH_TOKEN < /run/secrets/github_token || true; export GH_TOKEN; fi; HOME="/root" CI=true /opt/quarto/bin/quarto install tinytex --no-prompt --update-path) && "/root"/.TinyTeX/bin/*/tlmgr conf texmf TEXMFVAR '~/.texlive/texmf-var'"""
                ),
                id="single-version-with-tinytex-home-path-update-path",
            ),
        ],
    )
    def test_run_install(self, environment_with_macros, input, expected):
        template = (
            '{%- import "quarto.j2" as quarto -%}\n'
            "{{ quarto.run_install(" + ", ".join([repr(i) for i in input]) + ") }}"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_install_rejects_multiple_versions(self, environment_with_macros):
        template = '{%- import "quarto.j2" as quarto -%}\n{{ quarto.run_install(["1.8.24", "1.7.8"]) }}'
        with pytest.raises(Exception, match="Only one Quarto version"):
            environment_with_macros.from_string(template).render()

    def test_symlink_version(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.symlink_version("1.8.24", "/opt/quarto/default") }}"""
        )
        expected = "ln -s /opt/quarto /opt/quarto/default"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_symlink_binary(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "quarto.j2" as quarto -%}
            {{ quarto.symlink_binary("1.8.24", "quarto", "/usr/local/bin/quarto") }}"""
        )
        expected = "ln -s /opt/quarto/bin/quarto /usr/local/bin/quarto"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected


class TestRMacros:
    def test_declare_build_arg_default(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.declare_build_arg() }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG R_VERSION
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_declare_build_arg_alternate_name(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.declare_build_arg(name="MY_VERSION_OVERRIDE") }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG MY_VERSION_OVERRIDE
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_declare_build_arg_with_default(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.declare_build_arg(default="4.4.0") }}
            """
        )
        expected = textwrap.dedent(
            """\
            ARG R_VERSION=4.4.0
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_arg(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.build_arg() }}
            """
        )
        expected = textwrap.dedent(
            """\
            $R_VERSION
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_build_arg_alternate_name(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.build_arg("MY_VERSION_OVERRIDE") }}
            """
        )
        expected = textwrap.dedent(
            """\
            $MY_VERSION_OVERRIDE
            """
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_get_version_directory(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.get_version_directory("4.4.3") }}"""
        )
        expected = "/opt/R/4.4.3"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install(self, environment_with_macros):
        template = '{%- import "r.j2" as r -%}\n{{ r.install("4.4.3") }}'
        expected = textwrap.dedent(
            """\
            apt-get update -yqq && \\
            apt-get install -yqq --no-install-recommends \\
                r-4.4.3 && \\
            apt-get clean -yqq && \\
            rm -rf /var/lib/apt/lists/*"""
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_rhel(self, environment_with_macros):
        template = '{%- import "r.j2" as r -%}\n{{ r.install("4.4.3", os_family="rhel") }}'
        expected = textwrap.dedent(
            """\
            dnf install -yq \\
                R-4.4.3 && \\
            dnf clean all -yq"""
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_rejects_invalid_os_family(self, environment_with_macros):
        template = '{%- import "r.j2" as r -%}\n{{ r.install("4.4.3", os_family="sles") }}'
        with pytest.raises(Exception, match="Unsupported os_family"):
            environment_with_macros.from_string(template).render()

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                ["4.4.3"],
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            r-4.4.3 && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*"""
                ),
                id="single-version",
            ),
            pytest.param(
                ["4.4.3", "4.3.3"],
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            r-4.4.3 && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            r-4.3.3 && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*"""
                ),
                id="multiple-versions",
            ),
            pytest.param(
                "'4.4.3,4.3.3'",
                textwrap.dedent(
                    """\
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            r-4.4.3 && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*
                    RUN apt-get update -yqq && \\
                        apt-get install -yqq --no-install-recommends \\
                            r-4.3.3 && \\
                        apt-get clean -yqq && \\
                        rm -rf /var/lib/apt/lists/*"""
                ),
                id="string-versions",
            ),
        ],
    )
    def test_run_install(self, environment_with_macros, input, expected):
        template = '{%- import "r.j2" as r -%}\n{{ r.run_install(' + str(input) + ") }}"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_install_link_to_path_off_by_default(self, environment_with_macros):
        template = '{%- import "r.j2" as r -%}\n{{ r.run_install(["4.4.3", "4.5.0"]) }}'
        rendered = environment_with_macros.from_string(template).render()
        assert "ln -s" not in rendered

    @pytest.mark.parametrize(
        "versions,directory",
        [
            pytest.param('["4.4.3", "4.5.0"]', "/opt/R/4.5.0", id="list"),
            pytest.param('["4.5.0", "4.4.3"]', "/opt/R/4.5.0", id="list-reversed"),
            pytest.param('["4.9.0", "4.10.0"]', "/opt/R/4.10.0", id="numeric-ordering"),
            pytest.param('"4.4.3, 4.5.0"', "/opt/R/4.5.0", id="string"),
            pytest.param('["4.4.3"]', "/opt/R/4.4.3", id="single"),
            pytest.param("r.build_arg()", "/opt/R/$R_VERSION", id="build-arg-placeholder"),
        ],
    )
    def test_run_install_link_to_path(self, environment_with_macros, versions, directory):
        template = '{%- import "r.j2" as r -%}\n{{ r.run_install(' + versions + ", link_to_path=True) }}"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered.endswith("\n\n" + link_run("/opt/R", directory, ["R", "Rscript"]))
        assert rendered.count("ln -sfn") == 1

    @pytest.mark.parametrize("versions", ["[]", "''"])
    def test_run_install_link_to_path_empty_versions_raises(self, environment_with_macros, versions):
        template = '{%- import "r.j2" as r -%}{{ r.run_install(' + versions + ", link_to_path=True) }}"
        with pytest.raises(BakeryTemplateError, match="maxVersion"):
            environment_with_macros.from_string(template).render()

    def test_run_install_link_to_path_rhel(self, environment_with_macros):
        template = '{%- import "r.j2" as r -%}\n{{ r.run_install(["4.4.3"], os_family="rhel", link_to_path=True) }}'
        expected = textwrap.dedent(
            """\
            RUN dnf install -yq \\
                    R-4.4.3 && \\
                dnf clean all -yq

            """
        ) + link_run("/opt/R", "/opt/R/4.4.3", ["R", "Rscript"])
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_run_install_rhel(self, environment_with_macros):
        template = '{%- import "r.j2" as r -%}\n{{ r.run_install(["4.4.3"], os_family="rhel") }}'
        expected = textwrap.dedent(
            """\
            RUN dnf install -yq \\
                    R-4.4.3 && \\
                dnf clean all -yq"""
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "_os,expected",
        [
            pytest.param(
                None,
                "https://p3m.dev/cran/latest",
                id="no-os",
            ),
            pytest.param(
                {"Name": "gentoo"},
                "https://p3m.dev/cran/latest",
                id="unsupported-os",
            ),
            pytest.param(
                {"Name": "ubuntu", "Codename": "jammy"},
                "https://p3m.dev/cran/__linux__/jammy/latest",
                id="ubuntu-jammy",
            ),
            pytest.param(
                {"Name": "ubuntu", "Codename": "noble"},
                "https://p3m.dev/cran/__linux__/noble/latest",
                id="ubuntu-noble",
            ),
            pytest.param(
                {"Name": "debian", "Codename": "bookworm"},
                "https://p3m.dev/cran/__linux__/bookworm/latest",
                id="debian-bookworm",
            ),
            pytest.param(
                {"Name": "debian", "Codename": "trixie"},
                "https://p3m.dev/cran/__linux__/trixie/latest",
                id="debian-trixie",
            ),
            pytest.param(
                {"Name": "rhel", "Version": "8"},
                "https://p3m.dev/cran/__linux__/rhel8/latest",
                id="rhel-8",
            ),
        ],
    )
    def test_get_p3m_cran_repo(self, environment_with_macros, _os, expected):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.get_p3m_cran_repo(os_release) }}"""
        )
        rendered = environment_with_macros.from_string(template).render(os_release=_os)
        assert rendered == expected

    @pytest.mark.parametrize(
        "_os,expected",
        [
            pytest.param(
                None,
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "odbc"), repos="https://p3m.dev/cran/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "odbc"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="no-os",
            ),
            pytest.param(
                {"Name": "gentoo"},
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "odbc"), repos="https://p3m.dev/cran/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "odbc"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="unsupported-os",
            ),
            pytest.param(
                {"Name": "ubuntu", "Codename": "jammy"},
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "odbc"), repos="https://p3m.dev/cran/__linux__/jammy/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "odbc"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="ubuntu-jammy",
            ),
            pytest.param(
                {"Name": "ubuntu", "Codename": "noble"},
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "odbc"), repos="https://p3m.dev/cran/__linux__/noble/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "odbc"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="ubuntu-noble",
            ),
            pytest.param(
                {"Name": "debian", "Codename": "bookworm"},
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "odbc"), repos="https://p3m.dev/cran/__linux__/bookworm/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "odbc"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="debian-bookworm",
            ),
            pytest.param(
                {"Name": "debian", "Codename": "trixie"},
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "odbc"), repos="https://p3m.dev/cran/__linux__/trixie/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "odbc"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="debian-trixie",
            ),
            pytest.param(
                {"Name": "rhel", "Version": "8"},
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "odbc"), repos="https://p3m.dev/cran/__linux__/rhel8/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "odbc"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="rhel-8",
            ),
        ],
    )
    def test_get_p3m_cran_repo_from_parent_template(self, environment_with_macros, _os, expected):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{- r.install_packages('4.4.3', packages=['dplyr', 'odbc'], _os=os_release) -}}"""
        )
        rendered = environment_with_macros.from_string(template).render(os_release=_os)
        assert rendered.strip() == expected.strip()

    @pytest.mark.skipif(shutil.which("Rscript") is None, reason="Rscript is not installed")
    @pytest.mark.parametrize("packages,returncode_ok", [("nonexistentpkgxyz", False), ("fakepkg", True)])
    def test_install_expression_runs(self, environment_with_macros, tmp_path, packages, returncode_ok):
        # An empty local repo keeps the test offline: unknown packages fail fast as "not available".
        (tmp_path / "repo/src/contrib").mkdir(parents=True)
        # fakepkg is a minimal installable source package so the success path runs without network.
        pkg_dir = tmp_path / "fakepkg"
        pkg_dir.mkdir()
        (pkg_dir / "DESCRIPTION").write_text(
            "Package: fakepkg\nVersion: 0.0.1\nTitle: Fake\nDescription: Fake.\nLicense: GPL-2\n"
        )
        (pkg_dir / "NAMESPACE").touch()
        with tarfile.open(tmp_path / "repo/src/contrib/fakepkg_0.0.1.tar.gz", "w:gz") as tar:
            tar.add(pkg_dir, arcname="fakepkg")
        (tmp_path / "repo/src/contrib/PACKAGES").write_text("Package: fakepkg\nVersion: 0.0.1\n\n")
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.install_expression('c("' ~ packages ~ '")', repo_url) }}"""
        )
        expression = "options(pkgType = 'source'); " + environment_with_macros.from_string(template).render(
            packages=packages, repo_url=f'"file://{tmp_path}/repo"'
        )
        result = subprocess.run(
            ["Rscript", "--vanilla", "-e", expression],
            capture_output=True,
            env={**os.environ, "R_LIBS_USER": str(tmp_path), "LANGUAGE": "en"},
        )
        assert (result.returncode == 0) == returncode_ok, result.stderr.decode()

    def test_r_expression(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.r_expression("4.4.3", 'install.packages("dplyr", repos="https://p3m.dev/cran/latest", clean = TRUE)') }}"""
        )
        expected = '/opt/R/4.4.3/bin/R --vanilla -e \'install.packages("dplyr", repos="https://p3m.dev/cran/latest", clean = TRUE)\''
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                ("'4.4.3'", ["dplyr"], None),
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr"), repos="https://p3m.dev/cran/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="single-package-list",
            ),
            pytest.param(
                ("'4.4.3'", "'dplyr'", None),
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr"), repos="https://p3m.dev/cran/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="single-package-string",
            ),
            pytest.param(
                ("'4.4.3'", ["dplyr", "ggplot2"], None),
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "ggplot2"), repos="https://p3m.dev/cran/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "ggplot2"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="multi-package-list",
            ),
            pytest.param(
                ("'4.4.3'", "'dplyr,ggplot2'", None),
                '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(c("dplyr", "ggplot2"), repos="https://p3m.dev/cran/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(c("dplyr", "ggplot2"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\'',
                id="multi-package-string",
            ),
        ],
    )
    def test_install_packages_from_list(self, environment_with_macros, input, expected):
        template = (
            '{%- import "r.j2" as r -%}\n{{ r.install_packages_from_list(' + ", ".join([str(i) for i in input]) + ") }}"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_install_packages_from_file(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.install_packages_from_file("4.4.3", "/tmp/packages.txt") }}"""
        )
        expected = '/opt/R/4.4.3/bin/R --vanilla -e \'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)\' && \\\n/opt/R/4.4.3/bin/R --vanilla -e \'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))\''
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                ("'4.4.3'", ["dplyr", "ggplot2"], None, None, True),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot2"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot2"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'

                    """
                ),
                id="only-packages-list",
            ),
            pytest.param(
                ("'4.4.3'", None, ["/tmp/packages.txt"], None, True),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    rm -f /tmp/packages.txt
                    """
                ),
                id="single-file-list-clean",
            ),
            pytest.param(
                ("'4.4.3'", None, "'/tmp/packages.txt'", None, True),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    rm -f /tmp/packages.txt
                    """
                ),
                id="single-file-string-clean",
            ),
            pytest.param(
                ("'4.4.3'", None, "'/tmp/packages.txt'", None, False),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'
                    """
                ),
                id="single-file-string-noclean",
            ),
            pytest.param(
                ("'4.4.3'", None, ["/tmp/packages.txt", "/tmp/extra.txt"], None, True),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/extra.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/extra.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    rm -f /tmp/packages.txt /tmp/extra.txt
                    """
                ),
                id="multi-file-list-clean",
            ),
            pytest.param(
                ("'4.4.3'", None, "'/tmp/packages.txt,/tmp/extra.txt'", None, True),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/extra.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/extra.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    rm -f /tmp/packages.txt /tmp/extra.txt
                    """
                ),
                id="multi-file-string-clean",
            ),
            pytest.param(
                ("'4.4.3'", None, ["/tmp/packages.txt", "/tmp/extra.txt"], None, False),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/extra.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/extra.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'
                    """
                ),
                id="multi-file-list-noclean",
            ),
            pytest.param(
                ("'4.4.3'", None, "'/tmp/packages.txt,/tmp/extra.txt'", None, False),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/extra.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/extra.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'
                    """
                ),
                id="multi-file-string-noclean",
            ),
            pytest.param(
                ("'4.4.3'", ["dplyr", "ggplot"], ["/tmp/packages.txt"], None, True),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    rm -f /tmp/packages.txt
                    """
                ),
                id="packages-and-file-list-clean",
            ),
            pytest.param(
                ("'4.4.3'", ["dplyr", "ggplot"], ["/tmp/packages.txt"], None, False),
                textwrap.dedent(
                    """\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                    /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'
                    """
                ),
                id="packages-and-file-list-noclean",
            ),
        ],
    )
    def test_install_packages(self, environment_with_macros, input, expected):
        template = '{%- import "r.j2" as r -%}\n{{ r.install_packages(' + ", ".join([str(i) for i in input]) + ") }}\n"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    @pytest.mark.parametrize(
        "input,expected",
        [
            pytest.param(
                ("'4.4.3'", ["dplyr", "ggplot2"], None, None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot2"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot2"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'
                    """
                ),
                id="only-packages-list",
            ),
            pytest.param(
                ("'4.4.3,4.3.3'", ["dplyr", "ggplot2"], None, None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot2"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot2"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'

                    RUN /opt/R/4.3.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot2"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.3.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot2"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'
                    """
                ),
                id="multi-version-string-packages-list",
            ),
            pytest.param(
                (["4.4.3", "4.3.3"], ["dplyr", "ggplot2"], None, None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot2"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot2"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'

                    RUN /opt/R/4.3.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot2"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.3.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot2"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))'
                    """
                ),
                id="multi-version-list-packages-list",
            ),
            pytest.param(
                ("'4.4.3'", None, ["/tmp/packages.txt"], None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        rm -f /tmp/packages.txt"""
                ),
                id="single-file-list",
            ),
            pytest.param(
                ("'4.4.3'", None, "'/tmp/packages.txt'", None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        rm -f /tmp/packages.txt"""
                ),
                id="single-file-string",
            ),
            pytest.param(
                ("'4.4.3'", None, ["/tmp/packages.txt", "/tmp/extra.txt"], None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/extra.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/extra.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        rm -f /tmp/packages.txt /tmp/extra.txt"""
                ),
                id="multi-file-list",
            ),
            pytest.param(
                (["4.4.3", "4.3.3"], None, ["/tmp/packages.txt", "/tmp/extra.txt"], None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/extra.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/extra.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        rm -f /tmp/packages.txt /tmp/extra.txt
                    RUN /opt/R/4.3.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.3.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        /opt/R/4.3.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/extra.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.3.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/extra.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        rm -f /tmp/packages.txt /tmp/extra.txt"""
                ),
                id="multi-version-multi-file-list",
            ),
            pytest.param(
                ("'4.4.3'", None, "'/tmp/packages.txt,/tmp/extra.txt'", None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/extra.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/extra.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        rm -f /tmp/packages.txt /tmp/extra.txt"""
                ),
                id="multi-file-string",
            ),
            pytest.param(
                ("'4.4.3'", ["dplyr", "ggplot"], ["/tmp/packages.txt"], None),
                textwrap.dedent(
                    """\
                    RUN /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(c("dplyr", "ggplot"), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(c("dplyr", "ggplot"), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'options(warn = 2); install.packages(scan("/tmp/packages.txt", what = "", quiet = TRUE), repos="https://p3m.dev/cran/latest", clean = TRUE)' && \\
                        /opt/R/4.4.3/bin/R --vanilla -e 'not_installed <- setdiff(scan("/tmp/packages.txt", what = "", quiet = TRUE), rownames(installed.packages())); if (length(not_installed)) stop("Failed to install R packages: ", paste(not_installed, collapse = ", "))' && \\
                        rm -f /tmp/packages.txt"""
                ),
                id="packages-and-file-list",
            ),
        ],
    )
    def test_run_install_packages(self, environment_with_macros, input, expected):
        template = (
            '{%- import "r.j2" as r -%}\n{{ r.run_install_packages(' + ", ".join([str(i) for i in input]) + ") }}"
        )
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_symlink_version(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.symlink_version("4.4.3", "/opt/R/default") }}"""
        )
        expected = "ln -s /opt/R/4.4.3 /opt/R/default"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected

    def test_symlink_binary(self, environment_with_macros):
        template = textwrap.dedent(
            """\
            {%- import "r.j2" as r -%}
            {{ r.symlink_binary("4.4.3", "R", "/usr/local/bin/R") }}"""
        )
        expected = "ln -s /opt/R/4.4.3/bin/R /usr/local/bin/R"
        rendered = environment_with_macros.from_string(template).render()
        assert rendered == expected


class TestLinkGuardShellLogic:
    """Run link.run_link_default() against a temp /opt and /usr/local/bin for each starting state."""

    @staticmethod
    def _run(tmp_path, setup, version="4.4.3"):
        template = '{%- import "r.j2" as r -%}{{ r.run_link_to_path("' + version + '") }}'
        return run_link_script(tmp_path, template, "/opt/R", lambda opt, b: setup(b))

    @staticmethod
    def _assert_default(tmp_path, local_bin, version, bins=("R", "Rscript")):
        opt = tmp_path / "opt"
        assert (opt / "default").readlink() == opt / version
        for name in bins:
            assert (local_bin / name).readlink() == opt / "default" / "bin" / name

    @pytest.mark.parametrize(
        "template,opt_from,bins,version",
        [
            pytest.param(
                '{%- import "r.j2" as r -%}{{ r.run_install("4.4.3", link_to_path=True) }}',
                "/opt/R",
                ["R", "Rscript"],
                "4.4.3",
                id="r",
            ),
            pytest.param(
                '{%- import "python.j2" as python -%}{{ python.copy_from_build_stage("3.13.7", link_to_path=True) }}',
                "/opt/python",
                ["python", "python3", "pip", "pip3"],
                "3.13.7",
                id="python",
            ),
        ],
    )
    def test_binary_elsewhere_on_path_is_shadowed(self, tmp_path, template, opt_from, bins, version):
        result, local_bin = run_link_script(tmp_path, template, opt_from, on_path=bins)
        assert result.returncode == 0, result.stderr
        self._assert_default(tmp_path, local_bin, version, bins)

    def test_nothing_present_creates_links(self, tmp_path):
        result, local_bin = self._run(tmp_path, lambda b: None)
        assert result.returncode == 0, result.stderr
        self._assert_default(tmp_path, local_bin, "4.4.3")

    def test_rerun_with_newer_version_moves_default(self, tmp_path):
        """A child image that installs a newer version and re-runs the step gets the new default."""

        def parent_image(opt, local_bin):
            (opt / "4.4.3" / "bin").mkdir(parents=True)
            (opt / "default").symlink_to(opt / "4.4.3")
            for name in ("R", "Rscript"):
                (opt / "4.4.3" / "bin" / name).touch()
                (local_bin / name).symlink_to(opt / "default" / "bin" / name)

        template = '{%- import "r.j2" as r -%}{{ r.run_link_to_path("4.5.1") }}'
        result, local_bin = run_link_script(tmp_path, template, "/opt/R", parent_image)
        assert result.returncode == 0, result.stderr
        assert "Keeping existing" not in result.stderr
        self._assert_default(tmp_path, local_bin, "4.5.1")

    def test_link_into_versioned_directory_is_refreshed(self, tmp_path):
        """A link the image owns, e.g. straight to an older version, is re-pointed through default."""

        def old_link(opt, local_bin):
            (opt / "4.3.0" / "bin").mkdir(parents=True)
            (opt / "4.3.0" / "bin" / "R").touch()
            (local_bin / "R").symlink_to(opt / "4.3.0" / "bin" / "R")

        template = '{%- import "r.j2" as r -%}{{ r.run_link_to_path("4.4.3") }}'
        result, local_bin = run_link_script(tmp_path, template, "/opt/R", old_link)
        assert result.returncode == 0, result.stderr
        assert "Keeping existing" not in result.stderr
        self._assert_default(tmp_path, local_bin, "4.4.3")

    def test_valid_symlink_is_kept(self, tmp_path):
        target = tmp_path / "keep"
        target.touch()
        result, local_bin = self._run(tmp_path, lambda b: (b / "R").symlink_to(target))
        assert result.returncode == 0, result.stderr
        assert "Keeping existing" in result.stderr
        assert (local_bin / "R").readlink() == target
        assert (local_bin / "Rscript").readlink() == tmp_path / "opt" / "default" / "bin" / "Rscript"

    def test_real_file_is_kept(self, tmp_path):
        result, local_bin = self._run(tmp_path, lambda b: (b / "R").write_text("real"))
        assert result.returncode == 0, result.stderr
        assert "Keeping existing" in result.stderr
        assert not (local_bin / "R").is_symlink()
        assert (local_bin / "R").read_text() == "real"

    def test_dangling_symlink_is_replaced(self, tmp_path):
        result, local_bin = self._run(tmp_path, lambda b: (b / "R").symlink_to("/nonexistent"))
        assert result.returncode == 0, result.stderr
        self._assert_default(tmp_path, local_bin, "4.4.3")
