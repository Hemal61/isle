from isle.titles import short_title


def test_filler_is_dropped_and_title_is_short() -> None:
    t = short_title("Can you please move the old invoices into the archive folder and rename them by date?")
    assert t == "Move old invoices into archive"
    assert len(t.split()) <= 5


def test_greetings_and_requests_are_stripped() -> None:
    assert (
        short_title("Hi, could you please fix the failing tests in calc.py") == "Fix failing tests in calc.py"
    )
    assert short_title("I want you to write a Python script that renames photos") == "Write Python script"


def test_first_clause_only_and_no_dangling_little_words() -> None:
    assert (
        short_title("Explain the files in my working folder. Then summarize them.")
        == "Explain files in working folder"
    )
    assert not short_title("Summarize this report for the").lower().endswith(" the")


def test_code_blocks_and_empty_input() -> None:
    assert short_title("```\nprint(1)\n```") == "New chat"
    assert short_title("   ") == "New chat"
    assert short_title("why does ```x = 1``` fail") == "Why does fail"


def test_long_words_are_capped() -> None:
    assert len(short_title("x" * 200)) <= 48
