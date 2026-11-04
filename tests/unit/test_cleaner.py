"""Tests du nettoyeur : pubs, filigranes, liens, notes d'auteur, crédits (E-5b)."""

from factory.ingestion.cleaner import (
    CAUSE_REPEATED,
    CAUSE_RULE,
    RemovedLine,
    clean,
    detect_repeated_headers,
    header_key,
    strip_repeated_headers,
)

CREDIT_EN = "Translator:\u00a0Strivon, Ash\u00a0\u00a0Editor:\u00a0Geoffrey_, Lancent"
CREDIT_EN_TAGGED = (
    "<b>Translator:\u00a0</b>Strivon, Ash\u00a0<i></i>\u00a0"
    "<b>Editor:\u00a0</b>Geoffrey_, Lancent"
)
WITNESS = "The translator nodded."


def _texts(n: int, head: str) -> list[str]:
    return [f"{head}\nStory line {i}.\nAnother line {i}." for i in range(n)]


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
    assert [n.text for n in notes] == ["谢谢大家的支持，明天见。"]
    assert all(n.cause == CAUSE_RULE for n in notes)


def test_author_note_multiline() -> None:
    text = "正文\n\n作者有话说：今天更新晚了。\n抱歉，明天补上。\n\n后续正文"
    cleaned, notes = clean(text)
    assert cleaned == "正文\n后续正文"
    assert [n.text for n in notes] == ["今天更新晚了。", "抱歉，明天补上。"]


def test_keeps_normal_text() -> None:
    text = "他推开门，走了进去。\n屋里很暗。"
    cleaned, notes = clean(text)
    assert cleaned == text
    assert notes == []


def test_removes_credit_line_en() -> None:
    cleaned, notes = clean(f"{CREDIT_EN}\nLake Rusty.", "en")
    assert cleaned == "Lake Rusty."
    assert notes == [RemovedLine(CREDIT_EN, CAUSE_RULE)]


def test_removes_tagged_credit_variant() -> None:
    cleaned, notes = clean(f"{CREDIT_EN_TAGGED}\nLake Rusty.", "en")
    assert cleaned == "Lake Rusty."
    assert notes == [RemovedLine(CREDIT_EN_TAGGED, CAUSE_RULE)]


def test_removes_credit_line_fr() -> None:
    cleaned, notes = clean("Traduit par Jeanne Martin\nIl entra dans la pièce.", "fr")
    assert cleaned == "Il entra dans la pièce."
    assert notes == [RemovedLine("Traduit par Jeanne Martin", CAUSE_RULE)]


def test_keeps_story_mentioning_translator() -> None:
    cleaned, notes = clean(WITNESS, "en")
    assert cleaned == WITNESS
    assert notes == []


def test_other_profile_has_no_credit_keyword() -> None:
    cleaned, notes = clean(f"{CREDIT_EN}\nLake Rusty.", "other")
    assert cleaned == f"{CREDIT_EN}\nLake Rusty."
    assert notes == []


def test_clean_is_idempotent() -> None:
    text = f"{CREDIT_EN}\n{WITNESS}\nLake Rusty."
    cleaned, notes = clean(text, "en")
    re_cleaned, re_notes = clean(cleaned, "en")
    assert re_cleaned == cleaned
    assert re_notes == []
    assert notes == [RemovedLine(CREDIT_EN, CAUSE_RULE)]


def test_header_key_neutralizes_markup_and_nbsp() -> None:
    assert header_key(CREDIT_EN) == header_key(CREDIT_EN_TAGGED)
    assert header_key(CREDIT_EN) == "Translator: Strivon, Ash Editor: Geoffrey_, Lancent"


def test_repeated_headers_20_of_20_detected() -> None:
    texts = _texts(20, "Brought to you by Fantasy Translations.")
    repeated = detect_repeated_headers(texts)
    assert repeated == {header_key("Brought to you by Fantasy Translations.")}
    cleaned, removed = strip_repeated_headers(texts[0], repeated)
    assert cleaned == "Story line 0.\nAnother line 0."
    assert removed == [
        RemovedLine("Brought to you by Fantasy Translations.", CAUSE_REPEATED)
    ]


def test_repeated_headers_2_of_20_not_detected() -> None:
    texts = _texts(20, "Chapter head kept.")
    texts[0] = "Night fell over the city.\nStory line 0."
    texts[1] = "Night fell over the city.\nStory line 1."
    repeated = detect_repeated_headers(texts)
    # 18/20 ≥ 80 % : l'en-tête répété est du paratexte ; 2/20 : le leurre non.
    assert repeated == {header_key("Chapter head kept.")}
    cleaned, removed = strip_repeated_headers(texts[0], repeated)
    assert cleaned == "Night fell over the city.\nStory line 0."
    assert removed == []
    cleaned, removed = strip_repeated_headers(texts[5], repeated)
    assert cleaned == "Story line 5.\nAnother line 5."
    assert removed == [RemovedLine("Chapter head kept.", CAUSE_REPEATED)]


def test_repeated_header_removed_only_at_head() -> None:
    repeated = {header_key("Translator: X, Y")}
    text = (
        "Lake Rusty.\nFederal Special Waste Treatment Plant.\n"
        "Growth of the plant continued.\nTranslator: X, Y"
    )
    cleaned, removed = strip_repeated_headers(text, repeated)
    assert cleaned == text
    assert removed == []


def test_repeated_header_tag_variant_shares_key() -> None:
    texts = _texts(19, CREDIT_EN) + _texts(1, CREDIT_EN_TAGGED)
    repeated = detect_repeated_headers(texts)
    assert len(repeated) == 1
    cleaned, removed = strip_repeated_headers(f"{CREDIT_EN_TAGGED}\nLake Rusty.", repeated)
    assert cleaned == "Lake Rusty."
    assert removed == [RemovedLine(CREDIT_EN_TAGGED, CAUSE_REPEATED)]


# --- Notes d'auteur par profil source (E-5) : en / fr, jamais dans `other`. ---


def test_removes_author_note_en() -> None:
    text = "Lake Rusty.\n\nAuthor's note: thanks for reading, see you tomorrow.\n\nHe slept."
    cleaned, notes = clean(text, "en")
    assert cleaned == "Lake Rusty.\nHe slept."
    assert notes == [RemovedLine("thanks for reading, see you tomorrow.", CAUSE_RULE)]


def test_removes_author_note_en_multiline() -> None:
    text = (
        "Lake Rusty.\n\nNote from the author: sorry for the delay.\n"
        "I will catch up.\n\nHe slept."
    )
    cleaned, notes = clean(text, "en")
    assert cleaned == "Lake Rusty.\nHe slept."
    assert [n.text for n in notes] == ["sorry for the delay.", "I will catch up."]


def test_author_note_marker_only_line_traced() -> None:
    # Marqueur seul : la ligne du marqueur est la trace (jamais de note vide).
    cleaned, notes = clean("Note from the author\n\nHe slept.", "en")
    assert cleaned == "He slept."
    assert notes == [RemovedLine("Note from the author", CAUSE_RULE)]


def test_removes_editor_note_en() -> None:
    cleaned, notes = clean("Editor's note: fixed a typo.\n\nLake Rusty.", "en")
    assert cleaned == "Lake Rusty."
    assert notes == [RemovedLine("fixed a typo.", CAUSE_RULE)]


def test_keeps_story_with_author_note_words_en() -> None:
    # « The author's note was harsh. » : phrase du récit, pas un marqueur.
    witness = "The author's note was harsh.\nA translator's note sat in the margin."
    cleaned, notes = clean(witness, "en")
    assert cleaned == witness
    assert notes == []


def test_removes_author_note_fr() -> None:
    cleaned, notes = clean("Note de l'auteur : merci de votre lecture.\n\nIl entra.", "fr")
    assert cleaned == "Il entra."
    assert notes == [RemovedLine("merci de votre lecture.", CAUSE_RULE)]


def test_keeps_story_with_author_note_words_fr() -> None:
    witness = "La note de l'auteur était sévère."
    cleaned, notes = clean(witness, "fr")
    assert cleaned == witness
    assert notes == []


def test_other_profile_has_no_author_note_keyword() -> None:
    text = "Author's note: thanks for reading.\nLake Rusty."
    cleaned, notes = clean(text, "other")
    assert cleaned == text
    assert notes == []
