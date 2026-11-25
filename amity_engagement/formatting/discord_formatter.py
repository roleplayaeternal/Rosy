from __future__ import annotations

from amity_engagement.content_store import ArtMonth


def qotd_text(
    x_url: str | None,
    *,
    role_id: int | None = None,
    opt_out_url: str | None = None,
) -> str:
    parts: list[str] = []
    if role_id:
        parts.append(f"<@&{role_id}>")
    if x_url:
        parts.append(x_url)
    if opt_out_url:
        parts.append(
            f"To remove this ping, follow [this link](<{opt_out_url}>) and double tap the QOTD ping reaction."
        )
    return "\n".join(parts)


def art_text(art: ArtMonth, x_url: str | None) -> str:
    lines = [
        f"{art.month.upper()} ART PROMPTS",
        "",
        "ART TRENDS THIS MONTH",
    ]
    lines.extend(f"- {trend.name}" for trend in art.trends)
    lines.extend(
        [
            "",
            f"MONTHLY PROMPT - {art.monthly_prompt_title}",
            art.monthly_prompt,
        ]
    )
    for trend in art.trends:
        lines.extend(["", trend.name.upper(), trend.prompt])
    if x_url:
        lines.extend(["", f"View the X thread: {x_url}"])
    return "\n".join(lines)


def split_discord_message(text: str, *, max_chars: int = 1900) -> list[str]:
    if len(text) <= max_chars:
        return [text]

    paragraphs = text.split("\n\n")
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        if len(paragraph) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_hard(paragraph, max_chars))
            continue

        candidate = paragraph if not current else f"{current}\n\n{paragraph}"
        if len(candidate) <= max_chars:
            current = candidate
        else:
            chunks.append(current)
            current = paragraph
    if current:
        chunks.append(current)
    return chunks


def _split_hard(text: str, max_chars: int) -> list[str]:
    lines = text.splitlines() or [text]
    chunks: list[str] = []
    current = ""
    for line in lines:
        if len(line) > max_chars:
            words = line.split()
            for word in words:
                candidate = word if not current else f"{current} {word}"
                if len(candidate) <= max_chars:
                    current = candidate
                else:
                    if current:
                        chunks.append(current)
                    current = word
            continue
        candidate = line if not current else f"{current}\n{line}"
        if len(candidate) <= max_chars:
            current = candidate
        else:
            chunks.append(current)
            current = line
    if current:
        chunks.append(current)
    return chunks
