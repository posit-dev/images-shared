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
