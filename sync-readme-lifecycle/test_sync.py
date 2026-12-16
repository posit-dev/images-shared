import textwrap

from sync import sync

SNIPPET = (
    "<!-- BEGIN image-lifecycle: new -->\nnew text\n<!-- END image-lifecycle -->\n"
)


def test_replace_noop_and_idempotent(tmp_path):
    marked = tmp_path / "a" / "README.md"
    marked.parent.mkdir()
    marked.write_text(
        textwrap.dedent("""\
        # Title
        <!-- BEGIN image-lifecycle: old -->
        old text
        <!-- END image-lifecycle -->
        footer
        """)
    )
    plain = tmp_path / "README.md"
    plain.write_text("# No markers\n")

    assert sync(tmp_path, SNIPPET) == [marked]
    assert marked.read_text() == f"# Title\n{SNIPPET}footer\n"
    assert plain.read_text() == "# No markers\n"
    assert sync(tmp_path, SNIPPET) == []


def test_invalid_snippet_leaves_readmes_unchanged(tmp_path):
    readme = tmp_path / "README.md"
    original = "<!-- BEGIN image-lifecycle -->\nold\n<!-- END image-lifecycle -->\n"
    readme.write_text(original)

    try:
        sync(tmp_path, "unmarked replacement\n")
    except ValueError as error:
        assert "exactly one complete lifecycle block" in str(error)
    else:
        raise AssertionError("Expected an invalid snippet to be rejected")

    assert readme.read_text() == original


def test_malformed_readme_aborts_before_any_write(tmp_path):
    valid = tmp_path / "a" / "README.md"
    valid.parent.mkdir()
    original = "<!-- BEGIN image-lifecycle -->\nold\n<!-- END image-lifecycle -->\n"
    valid.write_text(original)

    malformed = tmp_path / "z" / "README.md"
    malformed.parent.mkdir()
    malformed.write_text(
        textwrap.dedent("""\
        <!-- BEGIN image-lifecycle -->
        old
        important content
        <!-- BEGIN image-lifecycle -->
        second block
        <!-- END image-lifecycle -->
        """)
    )

    try:
        sync(tmp_path, SNIPPET)
    except ValueError as error:
        assert "unbalanced lifecycle markers" in str(error)
    else:
        raise AssertionError("Expected malformed README markers to be rejected")

    assert valid.read_text() == original
    assert "important content" in malformed.read_text()
