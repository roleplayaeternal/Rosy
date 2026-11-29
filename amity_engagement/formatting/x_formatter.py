from __future__ import annotations

import re


class XFormattingError(ValueError):
    pass


def split_for_x(text: str, *, max_chars: int = 270) -> list[str]:
    """Split text conservatively for normal X posts.

    X uses weighted character counting. The bot's approved prompts contain no
    URLs, so a conservative 270-code-point ceiling provides margin for most
    Unicode weighting while keeping the implementation simple.
    """
    text = re.sub(r"[ \t]+", " ", text.strip())
    if not text:
        raise XFormattingError("Cannot post empty text")
    if len(text) <= max_chars:
        return [text]

    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks: list[str] = []
    current = ""

    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_long_segment(sentence, max_chars))
            continue

        candidate = sentence if not current else f"{current} {sentence}"
        if len(candidate) <= max_chars:
            current = candidate
        else:
            chunks.append(current)
            current = sentence

    if current:
        chunks.append(current)

    if any(len(chunk) > max_chars for chunk in chunks):
        raise XFormattingError("Unable to split text within X character ceiling")
    return chunks


def _split_long_segment(segment: str, max_chars: int) -> list[str]:
    words = segment.split()
    chunks: list[str] = []
    current = ""
    for word in words:
        if len(word) > max_chars:
            raise XFormattingError(
                f"Single token exceeds X character ceiling ({len(word)} > {max_chars})"
            )
        candidate = word if not current else f"{current} {word}"
        if len(candidate) <= max_chars:
            current = candidate
        else:
            chunks.append(current)
            current = word
    if current:
        chunks.append(current)
    return chunks


def qotd_thread(question: str, category: str = "worldbuilding") -> list[str]:
    label = "Character" if category == "character" else "Worldbuilding"
    prefix = f"Question of the Day - {label}\n\n"
    first_limit = 270 - len(prefix)
    chunks = split_for_x(question, max_chars=first_limit)
    posts = [prefix + chunks[0]]
    posts.extend(chunks[1:])
    return posts


# Art tags are applied only to X posts, not Discord webhook announcements.
# Keep the tags in the final segment if a prompt spans several X posts.
ART_HASHTAGS = "#artmoots #art #drawing"


def _art_segments_with_hashtags(text: str) -> list[str]:
    suffix = "\n\n" + ART_HASHTAGS
    chunks = split_for_x(text, max_chars=270 - len(suffix))
    chunks[-1] += suffix
    return chunks


def art_thread(month_name: str, title: str, monthly_prompt: str, trends: list[dict[str, str]]) -> list[str]:
    trend_names = ", ".join(trend["name"] for trend in trends)
    header = f"{month_name.title()} Art Prompts\n\nArt trends this month: {trend_names}"
    posts = _art_segments_with_hashtags(header)

    monthly = f"Monthly Prompt - {title}\n\n{monthly_prompt}"
    posts.extend(_art_segments_with_hashtags(monthly))

    for trend in trends:
        trend_text = f"{trend['name']}\n\n{trend['prompt']}"
        posts.extend(_art_segments_with_hashtags(trend_text))

    return posts
