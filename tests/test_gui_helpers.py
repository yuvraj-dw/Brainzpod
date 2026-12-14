import brainzpod_gui as gui


def test_parse_ansi_splits_and_styles():
    segments = gui.parse_ansi("\x1b[1;32mDone\x1b[0m rest")

    assert segments[0][0] == "Done"
    assert segments[0][1]["bold"] is True
    assert segments[0][1]["fg"] == gui.ANSI_BASE[2]
    assert segments[1][0] == " rest"
    assert segments[1][1]["fg"] is None


def test_parse_ansi_truecolor_and_256():
    truecolor = gui.parse_ansi("\x1b[38;2;18;52;86mX")
    assert truecolor[0][1]["fg"] == "#123456"

    indexed = gui.parse_ansi("\x1b[38;5;196mX")
    assert indexed[0][1]["fg"] == gui.XTERM[196]


def test_parse_ansi_drops_cursor_sequences():
    segments = gui.parse_ansi("\x1b[2K\x1b[1Aplain\x1b[?25l")
    assert "".join(text for text, _ in segments) == "plain"


def test_parse_ansi_plain_text_is_one_segment():
    segments = gui.parse_ansi("hello")
    assert len(segments) == 1
    assert segments[0][0] == "hello"
    assert segments[0][1]["bold"] is False
    assert segments[0][1]["fg"] is None


def test_heuristic_tags():
    assert gui.heuristic_tag("✓ Saved") == "ok"
    assert gui.heuristic_tag("Download failed: timeout") == "err"
    assert gui.heuristic_tag("WARNING: skipped") == "warn"
    assert gui.heuristic_tag("[3/20] Artist - Title") == "accent"
    assert gui.heuristic_tag("Syncing Playlist: Weekly") == "head"
    assert gui.heuristic_tag("just a line") is None


def test_display_arg_quotes_spaces():
    assert gui._display_arg("Muse") == "Muse"
    assert gui._display_arg("Black Holes") == '"Black Holes"'
