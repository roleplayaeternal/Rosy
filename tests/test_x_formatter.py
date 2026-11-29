from amity_engagement.formatting.x_formatter import ART_HASHTAGS, art_thread, qotd_thread, split_for_x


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


def test_art_posts_include_three_hashtags_on_each_prompt():
    posts = art_thread(
        "november", "Shadow Gardens", "Sketch an unusual garden.",
        [{"name":"Portrait studies", "prompt":"Draw a portrait with strong personality."},
         {"name":"Line art", "prompt":"Use clean line work."}],
    )
    assert len(posts) == 4
    assert all(post.endswith(ART_HASHTAGS) for post in posts)
    assert all(len(post) <= 270 for post in posts)
    assert all("#artmoots" in post for post in posts)
    assert all("#artmoots" not in post for post in qotd_thread("Who founded the city?"))


def test_art_hashtags_fit_when_prompts_split_across_x_posts():
    huge_prompt = " ".join(["detail"] * 150)
    posts = art_thread("december", "Winter", huge_prompt,
                       [{"name":"Sketch", "prompt":huge_prompt}])
    assert len(posts) > 3
    assert sum(post.endswith(ART_HASHTAGS) for post in posts) == 3
    assert all(len(post) <= 270 for post in posts)
    assert all(post.count("#artmoots") <= 1 for post in posts)
