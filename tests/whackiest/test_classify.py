from tools.whackiest.classify_staged import classify_staged
from tools.whackiest.prefixes import PREFIXES


def test_prefixes_registered():
    assert "brainwave" in PREFIXES
    assert "checkpoint" in PREFIXES


def test_classify_empty_staged(monkeypatch):
    monkeypatch.setattr(
        "tools.whackiest.classify_staged._git_staged_paths",
        lambda: [],
    )
    monkeypatch.setattr(
        "tools.whackiest.classify_staged._git_staged_diff",
        lambda: "",
    )
    result = classify_staged()
    assert result.prefix == "whack"