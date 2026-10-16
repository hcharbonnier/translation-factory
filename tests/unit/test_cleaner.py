"""Tests du nettoyeur : pubs, filigranes, liens, notes d'auteur."""

from factory.ingestion.cleaner import clean


def test_removes_urls() -> None:
    text = "正文\nhttp://example.com/ads\n更多正文"
    cleaned, notes = clean(text)
    assert cleaned == "正文\n更多正文"
    assert notes == []


def test_removes_ad_lines() -> None:
    text = "正文\n求月票!\n求订阅\n加入书签\n更多正文"
    cleaned, notes = clean(text)
    assert cleaned == "正文\n更多正文"


def test_removes_watermarks() -> None:
    text = "笔趣阁 正文 第 12 页"
    cleaned, notes = clean(text)
    assert "笔趣阁" not in cleaned
    assert "第 12 页" not in cleaned
    assert "正文" in cleaned


def test_extracts_author_note() -> None:
    text = "正文\n\n作者的话：谢谢大家的支持，明天见。\n\n后续正文"
    cleaned, notes = clean(text)
    assert cleaned == "正文\n后续正文"
    assert notes == ["谢谢大家的支持，明天见。"]


def test_author_note_multiline() -> None:
    text = "正文\n\n作者有话说：今天更新晚了。\n抱歉，明天补上。\n\n后续正文"
    cleaned, notes = clean(text)
    assert cleaned == "正文\n后续正文"
    assert notes == ["今天更新晚了。", "抱歉，明天补上。"]


def test_keeps_normal_text() -> None:
    text = "他推开门，走了进去。\n屋里很暗。"
    cleaned, notes = clean(text)
    assert cleaned == text
    assert notes == []
