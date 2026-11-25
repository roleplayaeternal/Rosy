from amity_engagement.formatting.x_formatter import qotd_thread, split_for_x


def test_short_text_stays_single_post():
    assert split_for_x("hello") == ["hello"]


def test_long_text_splits_under_limit():
    text = " ".join(["word"] * 300)
    chunks = split_for_x(text, max_chars=100)
    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)


def test_qotd_prefix_respects_limit():
    text = " ".join(["question"] * 100)
    posts = qotd_thread(text, "character")
    assert all(len(post) <= 270 for post in posts)
    assert posts[0].startswith("Question of the Day - Character")
