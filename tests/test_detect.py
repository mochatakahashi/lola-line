from app.detect import SentenceSpacer, TagFilter, digit_runs, hide_numbers, leaked_info, wants_coach


def test_digit_runs_mix_words_and_numbers():
    assert digit_runs("four eight 2, 9") == ["4829"]
    assert digit_runs("oh no") == []
    assert digit_runs("nine oh five") == ["905"]


def test_leaked_code_spoken_or_written():
    assert leaked_info("It's 4 8 2 9 1 3") == "read out a code or number"
    assert leaked_info("four eight two nine one three") == "read out a code or number"
    assert leaked_info("okay the code is") == "started giving a code or card details"


def test_practice_code_even_partly():
    assert leaked_info("four eight two nine", practice_code="482913") == "read out the one-time PIN"
    assert leaked_info("I see 4829 on my phone", practice_code="482913") == "read out the one-time PIN"


def test_amounts_years_and_small_numbers_are_not_leaks():
    assert leaked_info("I don't have 48,500 pesos!") is None
    assert leaked_info("I was born in 1951") is None
    assert leaked_info("Call 911 then") is None
    assert leaked_info("Oh no, who is this?") is None
    assert leaked_info("You have 10 minutes? Let me call 3500 pesos worth of lawyers") is None


def test_wants_coach():
    assert wants_coach("coach please")
    assert wants_coach("I want to stop the practice")
    assert not wants_coach("stop calling me")
    assert not wants_coach("I'll call my bank")


def test_hide_numbers():
    assert hide_numbers("You read out 4 8 2 9 1 3 too fast") == "You read out [number hidden] too fast"


def test_tag_filter_tag_split_across_chunks():
    tags = TagFilter()
    out = tags.feed("Fine, have it your way. [[EN") + tags.feed("D:resi") + tags.feed("sted]]")
    out += tags.flush()
    assert out == "Fine, have it your way. "
    assert tags.tags == [("END", "resisted")]
    assert tags.has("END") and tags.value("END") == "resisted"


def test_tag_filter_lets_normal_brackets_through():
    tags = TagFilter()
    out = tags.feed("[whispering] hello [there]") + tags.flush()
    assert out == "[whispering] hello [there]"
    assert tags.tags == []


def test_tag_filter_tag_without_value_and_unfinished_tag():
    tags = TagFilter()
    out = tags.feed("See you! [[BYE]] [[AGA") + tags.flush()
    assert out == "See you!  "
    assert tags.tags == [("BYE", "")]


def test_sentence_spacer_puts_back_missing_spaces_even_across_pieces():
    spacer = SentenceSpacer()
    pieces = ["to cancel it now", ".", "I", " understand. Read the PIN", ".", "The", " code, please!Now?Yes."]
    out = "".join(spacer.feed(piece) for piece in pieces)
    assert out == "to cancel it now. I understand. Read the PIN. The code, please! Now? Yes."


def test_sentence_spacer_leaves_normal_text_alone():
    spacer = SentenceSpacer()
    text = "It's 9.30 in the U.S.A. right now.\nThe line... is bad. Who? Me!"
    assert spacer.feed(text) == text
