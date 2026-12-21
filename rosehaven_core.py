"""Pure-Python JSON publication plan compiler for the Rosehaven Discord extension.

No Discord client, Word parser, or network access is needed to validate a manifest.
The schema is documented in README-rosehaven-publisher.md.
"""
from __future__ import annotations

import hashlib
import copy
import json
import re
from dataclasses import dataclass, field, replace
from typing import Any

SCHEMA_VERSION = 1
IDENTIFIER = re.compile(r"^[a-z][a-z0-9_-]*$")
TEMPLATE = re.compile(r"\{\{(url|asset|external|manual):([a-zA-Z0-9_.-]+)\}\}")
ANY_TEMPLATE = re.compile(r"\{\{[^{}]+\}\}")
EMPTY_LINK = re.compile(r"\[[^\]\n]+\]\(\s*\)")
EXAMPLE_REFS = ("PASTE", "REPLACE", "YOUR_")
# Guild-specific custom emojis are not interpreted from :name: in bot messages.
# Resolve these names to Discord's <:name:id> or <a:name:id> markup.
# ROSY-ANY-EMOJI: any Discord emoji name (2-32 letters, digits, underscores), not only
# rh... names. Write \:name: to keep plain colon text.
CUSTOM_EMOJI = re.compile(r"(?<![<\w\\]):([A-Za-z0-9_]{2,32}):")


def custom_emoji_names(text: str) -> set[str]:
    return set(CUSTOM_EMOJI.findall(text))


def render_custom_emojis(text: str, emoji_markup: dict[str, str]) -> str:
    def convert(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in emoji_markup:
            raise PublicationError(
                f"Custom emoji :{name}: cannot be resolved. Check guild emoji names "
                "and re-run /publish_preview before publishing."
            )
        return emoji_markup[name]
    return CUSTOM_EMOJI.sub(convert, text)



class PublicationError(ValueError):
    pass


def fingerprint(document: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(document, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def utf16_length(text: str) -> int:
    # Discord messages have a 2,000-character limit. UTF-16 measurement is conservative.
    return len(text.encode("utf-16-le")) // 2


def validate_id(value: Any, subject: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise PublicationError(f"{subject} must be a lowercase identifier (letters, digits, '-' or '_'; start with a letter)")
    return value


def snowflake(value: Any, label: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise PublicationError(f"{label} must be a numeric Discord ID")
    result = str(value)
    if not result.isdigit() or int(result) == 0:
        raise PublicationError(f"{label} is not a valid positive Discord ID: {value!r}")
    return result


def external_map(document: dict[str, Any], name: str) -> dict[str, str]:
    values = document.get(name, {})
    if not isinstance(values, dict):
        raise PublicationError(f"{name} must be an object")
    for key, value in values.items():
        validate_id(key, f"{name} key")
        if not isinstance(value, str) or not value.startswith(("https://", "http://")):
            raise PublicationError(f"{name}.{key} must be an absolute http(s) URL")
    return values


def render_tokens(text: str, anchors: dict[str, str], assets: dict[str, str],
                  external: dict[str, str], *, mock: bool = False,
                  manual: dict[str, str] | None = None) -> str:
    def substitute(match: re.Match[str]) -> str:
        kind, key = match.groups()
        if kind == "asset":
            if key not in assets:
                raise PublicationError(f"Unknown asset {key}")
            return assets[key]
        if kind == "external":
            if key not in external:
                raise PublicationError(f"Unknown external link {key}")
            return external[key]
        if kind == "manual":
            if mock:
                # Manual URLs may have the accepted canary subdomain and a trailing slash.
                return "https://canary.discord.com/channels/18446744073709551615/18446744073709551615/18446744073709551615/"
            if manual is None or key not in manual:
                raise PublicationError(f"Missing manually registered link '{key}'. Use /publish_bind at the pause.")
            return manual[key]
        if mock:
            return "https://discord.com/channels/18446744073709551615/18446744073709551615/18446744073709551615"
        if key not in anchors:
            raise PublicationError(f"Unpublished or unknown message link: {key}")
        return anchors[key]

    result = TEMPLATE.sub(substitute, text)
    unknown = ANY_TEMPLATE.search(result)
    if unknown:
        raise PublicationError(f"Unsupported placeholder: {unknown.group(0)}")
    if EMPTY_LINK.search(result):
        raise PublicationError("Empty Discord Markdown hyperlink [text]() remains")
    return result


def _check_text(text: Any, label: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise PublicationError(f"{label} must contain nonempty Markdown text")
    return text


def _split_large_paragraph(paragraph: str, limit: int, measure) -> list[str]:
    """Last-resort word/line splitting for a single over-limit paragraph."""
    remaining = paragraph
    parts = []
    while measure(remaining) > limit:
        # The next paragraph cannot fit whole. Prefer a newline or space boundary.
        best = 0
        for match in re.finditer(r"\n+", remaining):
            if measure(remaining[:match.start()]) <= limit and match.start() > best:
                best = match.start()
        if not best:
            for match in re.finditer(r"\s+", remaining):
                if measure(remaining[:match.start()]) <= limit and match.start() > best:
                    best = match.start()
                if measure(remaining[:match.start()]) > limit:
                    break
        if not best:
            raise PublicationError("One uninterrupted word/URL/code token exceeds the message limit; split it manually")
        chunk = remaining[:best].rstrip()
        if not chunk:
            raise PublicationError("Cannot split paragraph without empty message")
        parts.append(chunk)
        remaining = remaining[best:].lstrip()
    if remaining:
        parts.append(remaining)
    return parts


def split_body(text: str, limit: int, measure) -> tuple[list[str], bool]:
    """Preserve paragraph boundaries; never move part of a fitting paragraph."""
    paragraphs = re.split(r"\n\s*\n", text.strip())
    chunks: list[str] = []
    current = ""
    had_forced = False
    for paragraph in paragraphs:
        paragraph = paragraph.strip("\n")
        if not paragraph.strip():
            continue
        if measure(paragraph) > limit:
            had_forced = True
            if current:
                chunks.append(current)
                current = ""
            pieces = _split_large_paragraph(paragraph, limit, measure)
            chunks.extend(pieces[:-1])
            current = pieces[-1]
            continue
        proposed = f"{current}\n\n{paragraph}" if current else paragraph
        if measure(proposed) <= limit:
            current = proposed
        else:
            chunks.append(current)
            current = paragraph
    if current:
        chunks.append(current)
    return chunks, had_forced


@dataclass
class Step:
    kind: str
    key: str
    stage: str
    resource: str | None = None
    destination: str | None = None
    content: str = ""
    anchor: str | None = None
    notice: str = ""
    bindings: list[str] = field(default_factory=list)
    embed_url: str | None = None
    reservation: bool = False

    def as_dict(self) -> dict[str, Any]:
        result = vars(self).copy()
        # Legacy frozen plans and comparison keys remain byte-compatible.
        if not self.reservation:
            result.pop("reservation")
        return result


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    declared_anchors: set[str] = field(default_factory=set)

    @property
    def message_count(self) -> int:
        return sum(step.kind == "send" for step in self.steps)

    def summary(self) -> str:
        counts: dict[str, int] = {}
        for step in self.steps:
            counts[step.stage] = counts.get(step.stage, 0) + 1
        summary = [
            f"Planned messages: {self.message_count}",
            f"Early forum reservations (included in message count): {sum(s.reservation for s in self.steps)}",
            f"Pause checkpoints: {sum(s.kind == 'pause' for s in self.steps)}",
            f"Errors: {len(self.issues)}; warnings: {len(self.warnings)}",
            "Stages: " + ", ".join(f"{k}={v}" for k, v in counts.items()),
        ]
        if self.issues:
            summary += ["", "ERRORS (publishing is blocked):", *[f"- {e}" for e in self.issues]]
        if self.warnings:
            summary += ["", "WARNINGS:", *[f"- {w}" for w in self.warnings]]
        summary += ["", "ORDERED STEPS:"]
        for index, step in enumerate(self.steps, 1):
            desc = f"{index:04d} [{step.stage}] {step.kind} {step.key}"
            if step.reservation:
                desc += " [RESERVE FORUM POST]"
            if step.destination:
                desc += f" -> {step.destination}"
            if step.anchor:
                desc += f" (anchor={step.anchor})"
            if step.kind == "pause":
                desc += f" PAUSE: {step.notice}"
            summary.append(desc)
        return "\n".join(summary) + "\n"


def validate_destinations(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    destinations = document.get("destinations")
    if not isinstance(destinations, dict) or not destinations:
        raise PublicationError("destinations must be a nonempty object")
    for key, dest in destinations.items():
        validate_id(key, "destination key")
        if not isinstance(dest, dict):
            raise PublicationError(f"destinations.{key} must be an object")
        kind = dest.get("type")
        if kind in ("channel", "auto"):
            snowflake(dest.get("channel_id"), f"destinations.{key}.channel_id")
            if kind == "auto":
                if "forum_per_resource" in dest and not isinstance(dest["forum_per_resource"], bool):
                    raise PublicationError(f"destinations.{key}.forum_per_resource must be boolean")
                settings = dest.get("create_thread", {})
                if not isinstance(settings, dict):
                    raise PublicationError(f"destinations.{key}.create_thread must be an object")
                if "name" in settings:
                    _check_text(settings["name"], f"destinations.{key}.create_thread.name")
                    if len(settings["name"]) > 100:
                        raise PublicationError(f"destinations.{key}: thread name too long")
                if "tag_ids" in settings:
                    if not isinstance(settings["tag_ids"], list):
                        raise PublicationError(f"destinations.{key}.create_thread.tag_ids must be a list")
                    for item in settings["tag_ids"]:
                        snowflake(item, f"destinations.{key}.create_thread.tag_ids")
        elif kind == "thread":
            snowflake(dest.get("thread_id"), f"destinations.{key}.thread_id")
        elif kind == "forum":
            snowflake(dest.get("forum_id"), f"destinations.{key}.forum_id")
            if dest.get("thread_id"):
                snowflake(dest["thread_id"], f"destinations.{key}.thread_id")
            elif isinstance(dest.get("create_thread"), dict):
                settings = dest["create_thread"]
                _check_text(settings.get("name"), f"destinations.{key}.create_thread.name")
                if len(settings["name"]) > 100:
                    raise PublicationError(f"destinations.{key}: thread name too long")
                if "tag_ids" in settings:
                    if not isinstance(settings["tag_ids"], list):
                        raise PublicationError(f"destinations.{key}.tag_ids must be a list")
                    for item in settings["tag_ids"]:
                        snowflake(item, f"destinations.{key}.create_thread.tag_ids")
            else:
                raise PublicationError(f"destinations.{key}: forum requires thread_id OR create_thread")
        else:
            raise PublicationError(f"destinations.{key}.type must be channel, auto, thread, or forum")
    return destinations


def compile_plan(document: dict[str, Any], *,
                 known_anchors: set[str] | None = None,
                 known_manual: set[str] | None = None,
                 verify_links: bool = True) -> Plan:
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION:
        raise PublicationError(f"Invalid manifest (schema_version must equal {SCHEMA_VERSION})")
    snowflake(document.get("guild_id"), "guild_id")
    assets = external_map(document, "assets")
    external = external_map(document, "external_links")
    destinations = validate_destinations(document)
    settings = document.get("settings", {})
    if not isinstance(settings, dict):
        raise PublicationError("settings must be an object")
    for flag in ("dependency_order", "reserve_forum_posts"):
        if flag in settings and type(settings[flag]) is not bool:
            raise PublicationError(f"settings.{flag} must be true/false")
    dependency_order = settings.get("dependency_order") or settings.get("reserve_forum_posts")
    # A separate image message immediately precedes every automatically
    # generated resource index.  Keeping this in the indexes stage ensures
    # the divider stays attached to its index even for phase:navigation runs.
    hierarchical_indexes = settings.get("hierarchical_indexes", False)
    if type(hierarchical_indexes) is not bool:
        raise PublicationError("settings.hierarchical_indexes must be true/false")
    index_divider_asset = settings.get("index_divider_asset")
    if index_divider_asset is not None:
        index_divider_asset = validate_id(index_divider_asset, "settings.index_divider_asset")
        if index_divider_asset not in assets:
            raise PublicationError(f"settings.index_divider_asset: unknown asset {index_divider_asset}")
    limit = settings.get("message_character_limit", 1900)
    if type(limit) is not int or not 500 <= limit <= 2000:
        raise PublicationError("message_character_limit must be 500..2000")
    delay = settings.get("message_delay_seconds", 3)
    if type(delay) not in (int, float) or not 0.5 <= delay <= 60:
        raise PublicationError("message_delay_seconds must be 0.5..60")
    late_links = document.get("manual_links", [])
    if not isinstance(late_links, list) or any(not isinstance(k, str) for k in late_links):
        raise PublicationError("manual_links must be an array of stable link names")
    for key in late_links:
        validate_id(key, "manual_links name")
    if len(set(late_links)) != len(late_links):
        raise PublicationError("Duplicate name in manual_links")
    resources = document.get("resources")
    if not isinstance(resources, list) or not resources or len(resources) > 200:
        raise PublicationError("resources must be an ordered list of 1..200 resources")
    required = settings.get("reservation_required", [])
    if (not isinstance(required, list) or any(not isinstance(r, str) for r in required)
            or len(required) != len(set(required))):
        raise PublicationError("settings.reservation_required must be a list of unique resource IDs")
    resource_ids = {r.get("id") for r in resources if isinstance(r, dict) and isinstance(r.get("id"), str)}
    if set(required) - resource_ids:
        raise PublicationError("settings.reservation_required contains unknown resources: " + ", ".join(sorted(set(required) - resource_ids)))
    plan = Plan()
    used_resources: set[str] = set()
    by_resource: dict[str, list[dict[str, Any]]] = {}
    resource_dest: dict[str, str] = {}
    doc_titles: dict[str, str] = {}
    audience: dict[str, str] = {}
    index_titles: dict[str, str] = {}
    footer_blocks: dict[str, list[dict[str, Any]]] = {}
    first_anchors: set[str] = set()

    def measure(text: str) -> int:
        mock = render_tokens(text, {}, assets, external, mock=True)
        # Conservative estimate: animated mentions are one character longer.
        # A 20-digit snowflake covers the entire unsigned 64-bit ID range.
        mock = CUSTOM_EMOJI.sub(lambda m: f"<a:{m.group(1)}:18446744073709551615>", mock)
        return utf16_length(mock)

    def add_send(key: str, stage: str, resource: str, dest: str, text: str,
                 anchor: str | None = None, paragraph_split: bool = False,
                 safe_chunks: list[str] | None = None,
                 embed_url: str | None = None) -> None:
        _check_text(text, key)
        if safe_chunks is not None:
            chunks = safe_chunks
        elif paragraph_split:
            chunks, forced = split_body(text, limit, measure)
            if forced:
                plan.warnings.append(f"{key}: a single paragraph exceeded the limit and was split at whitespace; review Markdown continuity")
        else:
            chunks = [text]
        for n, chunk in enumerate(chunks):
            try:
                actual_size = measure(chunk)
                if actual_size > limit:
                    raise PublicationError(f"Over limit ({actual_size} > {limit})")
                if len(chunk) > 20000:
                    raise PublicationError("Oversized source block")
                plan.steps.append(Step(kind="send", key=f"{key}.{n}", stage=stage,
                                       resource=resource, destination=dest, content=chunk,
                                       anchor=anchor if n == 0 else None,
                                       embed_url=embed_url if n == 0 else None))
                if n == 0 and anchor:
                    if anchor in plan.declared_anchors:
                        plan.issues.append(f"Duplicate anchor {anchor}")
                    plan.declared_anchors.add(anchor)
            except PublicationError as exc:
                plan.issues.append(f"{key}.{n}: {exc}")

    for resource in resources:
        if not isinstance(resource, dict):
            plan.issues.append("A resource entry is not an object")
            continue
        try:
            rid = validate_id(resource.get("id"), "resource.id")
            if rid in used_resources:
                raise PublicationError(f"Duplicate resource ID {rid}")
            used_resources.add(rid)
            dest = validate_id(resource.get("destination"), f"{rid}.destination")
            if "forum_tag_ids" in resource:
                tags = resource["forum_tag_ids"]
                if not isinstance(tags, list):
                    raise PublicationError(f"{rid}.forum_tag_ids must be a list")
                for tag in tags: snowflake(tag, f"{rid}.forum_tag_ids")
            if dest not in destinations:
                raise PublicationError(f"Unknown destination {dest}")
            label = _check_text(resource.get("title"), f"{rid}.title")
            visibility = resource.get("audience", "public")
            if visibility not in ("public", "staff"):
                raise PublicationError(f"{rid}.audience must be public or staff")
            blocks = resource.get("blocks")
            if not isinstance(blocks, list) or not blocks or len(blocks) > 1000:
                raise PublicationError(f"{rid}.blocks must be an array of 1..1000 blocks")
            footer = resource.get("footer", [])
            if not isinstance(footer, list):
                raise PublicationError(f"{rid}.footer must be a list")
            by_resource[rid] = blocks
            footer_blocks[rid] = footer
            doc_titles[rid] = label
            audience[rid] = visibility
            resource_dest[rid] = dest
            index_titles[rid] = resource.get("index_title", "# > **__`INDEX`__**")
            seen_block_ids: set[str] = set()
            first_send = False
            for block in blocks:
                if not isinstance(block, dict):
                    raise PublicationError(f"{rid}: a block is not an object")
                bid = validate_id(block.get("id"), f"{rid}.block.id")
                if bid in seen_block_ids:
                    raise PublicationError(f"Duplicate block ID {rid}.{bid}")
                seen_block_ids.add(bid)
                kind = block.get("type")
                if kind == "pause":
                    bindings = block.get("binds", [])
                    if (not isinstance(bindings, list) or any(k not in late_links for k in bindings)):
                        raise PublicationError(f"{rid}.{bid}: binds must name entries from manual_links")
                    plan.steps.append(Step(kind="pause", key=f"{rid}.{bid}", stage="substantive",
                                           resource=rid, destination=dest,
                                           notice=_check_text(block.get("message"), f"{rid}.{bid}.message"),
                                           bindings=bindings))
                    continue
                if kind == "index" or kind == "footer":
                    raise PublicationError(f"{rid}.{bid}: use make_index/index_title and footer, not a block in substantive content")
                if kind in ("title", "heading", "text", "body"):
                    content = _check_text(block.get("text"), f"{rid}.{bid}.text")
                    embed_asset = block.get("embed_asset")
                    embed_url = None
                    if embed_asset is not None:
                        if kind != "title" or first_send:
                            raise PublicationError(f"{rid}.{bid}: embed_asset is only supported on the opening title")
                        asset_name = validate_id(embed_asset, f"{rid}.{bid}.embed_asset")
                        if asset_name not in assets:
                            raise PublicationError(f"{rid}.{bid}: unknown embedded image asset {asset_name}")
                        embed_url = assets[asset_name]
                    anchor = f"{rid}.{bid}"
                    if not first_send:
                        # Resource anchors point at the initial (usually styled title) message.
                        first_anchors.add(rid)
                    add_send(f"{rid}.{bid}", "substantive", rid, dest, content,
                             anchor=anchor, paragraph_split=kind in ("body", "text"),
                             embed_url=embed_url)
                    first_send = True
                elif kind in ("image", "divider"):
                    asset_name = validate_id(block.get("asset"), f"{rid}.{bid}.asset")
                    if asset_name not in assets:
                        raise PublicationError(f"Unknown image asset {asset_name}")
                    if not first_send:
                        first_anchors.add(rid)
                    add_send(f"{rid}.{bid}", "substantive", rid, dest,
                             f"{{{{asset:{asset_name}}}}}", anchor=f"{rid}.{bid}")
                    first_send = True
                else:
                    raise PublicationError(f"{rid}.{bid}: unsupported block.type {kind!r}")
            if not first_send:
                raise PublicationError(f"{rid} contains no messages")
        except PublicationError as exc:
            plan.issues.append(str(exc))

    plan.declared_anchors |= first_anchors
    for rid in used_resources:
        # Reserved index anchor is only added when the resource requested an index.
        pass

    # All INDEX messages are delayed until every substantive resource exists.
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        rid = resource.get("id")
        if rid not in by_resource or not resource.get("make_index", False):
            continue
        entries: list[tuple[str, str, bool]] = []
        for block in by_resource[rid]:
            if block.get("type") != "heading" or block.get("in_index", True) is False:
                continue
            label = block.get("index_label")
            if not isinstance(label, str) or not label.strip():
                # The JSON should explicitly tell us the unformatted index label.
                plan.issues.append(f"{rid}.{block['id']}: heading needs index_label (unformatted name) for automatic TOC")
                continue
            # Discord supports three heading levels. The manifest uses level
            # two for main sections and level three for their subsections.
            is_subsection = hierarchical_indexes and bool(re.match(r"^###\s", block.get("text", "")))
            entries.append((label.strip(), f"{rid}.{block['id']}", is_subsection))
        if not entries:
            plan.warnings.append(f"{rid}: make_index is true but no indexable headings were found")
            continue
        # Split only between COMPLETE Markdown link lines. For an oversized
        # index, keep its title in step .0, as the original paragraph-based
        # compiler did. That preserves existing message keys and write-once
        # publication state while preventing hyperlink corruption.
        # Keep main section numbering independent of subsection links.
        # Each group holds a main heading and its indented children, so that
        # an oversized directory can be split without orphaning its entries.
        groups: list[list[str]] = []
        section_number = 0
        for label, anchor, is_subsection in entries:
            if is_subsection:
                if not groups:
                    plan.issues.append(f"{rid}.{anchor}: subsection has no indexed parent heading")
                    continue
                groups[-1].append(f"  - [{label}]({{{{url:{anchor}}}}})")
            else:
                section_number += 1
                groups.append([f"{section_number}. ***__[{label}]({{{{url:{anchor}}}}})__***"])
        index_lines = [line for group in groups for line in group]
        index_body = index_titles[rid] + "\n\n" + "\n".join(index_lines)
        if measure(index_body) <= limit:
            safe_index_chunks = [index_body]
        else:
            safe_index_chunks = [index_titles[rid]]
            current_index = ""
            # With the opt-in disabled, every group contains a single line,
            # preserving the legacy split behavior for existing manifests.
            for group in groups:
                if any(measure(line) > limit for line in group):
                    plan.issues.append(f"{rid}.index: one index entry exceeds message limit")
                    continue
                group_text = "\n".join(group)
                proposed = f"{current_index}\n{group_text}" if current_index else group_text
                if measure(proposed) <= limit:
                    current_index = proposed
                    continue
                if current_index:
                    safe_index_chunks.append(current_index)
                    current_index = ""
                if measure(group_text) <= limit:
                    current_index = group_text
                    continue
                # A single large group needs its own pages. Repeat the
                # linked parent only on continuation pages, never leave an
                # indented child at the start of a standalone message.
                parent = group[0]
                continuation = parent + " (continued)"
                current_index = parent
                for line in group[1:]:
                    proposed = f"{current_index}\n{line}"
                    if measure(proposed) <= limit:
                        current_index = proposed
                    else:
                        safe_index_chunks.append(current_index)
                        current_index = f"{continuation}\n{line}"
                        if measure(current_index) > limit:
                            plan.issues.append(f"{rid}.index: subsection cannot fit with its parent")
                # current_index is flushed or combined with the next group.
            if current_index:
                safe_index_chunks.append(current_index)
        if index_divider_asset:
            add_send(f"{rid}.index-divider", "indexes", rid, resource_dest[rid],
                     f"{{{{asset:{index_divider_asset}}}}}")
        add_send(f"{rid}.index", "indexes", rid, resource_dest[rid], safe_index_chunks[0],
                 anchor=f"{rid}.index", safe_chunks=safe_index_chunks)

    # Navigation footers (including links to indexes) follow *all* tab indexes.
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        rid = resource.get("id")
        if rid not in footer_blocks:
            continue
        seen_footer = set()
        for block in footer_blocks[rid]:
            try:
                if not isinstance(block, dict):
                    raise PublicationError("footer entry must be object")
                bid = validate_id(block.get("id"), "footer.id")
                if bid in seen_footer:
                    raise PublicationError("duplicate footer ID")
                seen_footer.add(bid)
                typ = block.get("type", "text")
                if typ == "text":
                    text = _check_text(block.get("text"), "footer.text")
                elif typ in ("image", "divider"):
                    name = validate_id(block.get("asset"), "footer.asset")
                    if name not in assets:
                        raise PublicationError(f"unknown footer asset {name}")
                    text = f"{{{{asset:{name}}}}}"
                else:
                    raise PublicationError(f"unsupported footer type {typ}")
                add_send(f"{rid}.footer.{bid}", "footers", rid, resource_dest[rid], text,
                         anchor=f"{rid}.footer_{bid}", paragraph_split=(typ == "text"))
            except PublicationError as exc:
                plan.issues.append(f"{rid} footer: {exc}")

    master = document.get("master_index")
    integrated = settings.get("integrated_public_index", False)
    if type(integrated) is not bool:
        plan.issues.append("settings.integrated_public_index must be true/false")
    if integrated:
        if master is not None:
            plan.issues.append("An integrated public index cannot coexist with master_index")
        si = next((r for r in resources if isinstance(r, dict) and r.get("id") == "server-info"), None)
        if si is not None:
            blocks = si.get("blocks", [])
            if not dependency_order and resources[-1].get("id") != "server-info":
                plan.issues.append("Integrated public index requires Server Info to be published last")
            heading = next((b for b in blocks if b.get("id") == "full-server-index" and b.get("type") == "heading"), None)
            if not heading or not any("{{url:server-info.full-server-index}}" in b.get("text", "")
                                      for b in blocks if b.get("id", "").startswith("index-page-")):
                plan.issues.append("Server Info must contain a Full Server Index heading and a local index link to it")
            # Protect the public index against accidental staff-only links.
            for b in blocks:
                if b.get("id", "").startswith("full-index-"):
                    for kind, key in TEMPLATE.findall(b.get("text", "")):
                        if kind == "url" and audience.get(key.split(".", 1)[0]) == "staff":
                            plan.issues.append(f"{b['id']}: staff-only reference {key} in public index")
        elif verify_links:
            plan.issues.append("Integrated public index requires the Server Info resource")
    if master is not None:
        try:
            if not isinstance(master, dict):
                raise PublicationError("master_index must be an object")
            dest = validate_id(master.get("destination"), "master_index.destination")
            if dest not in destinations:
                raise PublicationError("master_index.destination is unknown")
            title = _check_text(master.get("title"), "master_index.title")
            include_staff = master.get("include_staff", False)
            if type(include_staff) is not bool:
                raise PublicationError("master_index.include_staff must be true/false")
            if "pages" in master:
                # Explicit, independently sized pages support a complete
                # document/section directory without changing resource order.
                pages = master["pages"]
                if not isinstance(pages, list) or not 1 <= len(pages) <= 1000:
                    raise PublicationError("master_index.pages must be a list of 1..1000 Markdown messages")
                chunks = [title]
                for i, page in enumerate(pages, 1):
                    page = _check_text(page, f"master_index.pages[{i - 1}]")
                    for kind, key in TEMPLATE.findall(page):
                        if kind == "url":
                            rid = key.split(".", 1)[0]
                            if rid not in doc_titles:
                                raise PublicationError(f"master_index.pages: unknown resource {rid}")
                            if audience[rid] == "staff" and not include_staff:
                                raise PublicationError(f"master_index.pages: staff-only reference {key} in public directory")
                    chunks.append(page)
                # Keep stable master_index.0, .1, ... keys. Each authored
                # page is validated without splitting links or Markdown.
                add_send("master_index", "master", "master_index", dest,
                         title, anchor="master_index", safe_chunks=chunks)
            else:
                # Legacy manifests compile identically to previous releases.
                body = [title]
                for rid in [r.get("id") for r in resources if isinstance(r, dict)]:
                    if rid not in doc_titles or (audience[rid] == "staff" and not include_staff):
                        continue
                    suffix = " (Staff-only)" if audience[rid] == "staff" else ""
                    body.append(f"- [{doc_titles[rid]}]({{{{url:{rid}}}}}){suffix}")
                if len(body) == 1:
                    raise PublicationError("master_index has no resources to link")
                add_send("master_index", "master", "master_index", dest,
                         "\n".join(body), anchor="master_index", paragraph_split=True)
            if include_staff:
                plan.warnings.append("Master index includes staff-only resources: destination MUST be staff restricted")
        except PublicationError as exc:
            plan.issues.append(str(exc))
    elif not integrated:
        plan.warnings.append("No master_index configured; no global directory will be published")

    # When requested, complete each resource's index and footer as soon as
    # its link targets exist. This makes the first document fully visible
    # before later YAGPDB checkpoints, without editing prior messages or
    # publishing broken forward links. A future dependency is a preflight
    # error, never a reason to silently leave the document unfinished.
    if settings.get("finish_documents_as_you_go", False):
        by_stage_resource: dict[tuple[str, str], list[Step]] = {}
        for step in plan.steps:
            if step.resource:
                by_stage_resource.setdefault((step.stage, step.resource), []).append(step)
        reordered: list[Step] = []
        published_now: set[str] = set(known_anchors or ())
        available_manual_now: set[str] = set(known_manual or ())

        def append_steps(steps: list[Step]) -> None:
            for item in steps:
                reordered.append(item)
                if item.kind == "pause":
                    available_manual_now.update(item.bindings)
                if item.anchor:
                    published_now.add(item.anchor)
                if item.kind == "send" and item.stage == "substantive" and item.resource:
                    published_now.add(item.resource)

        def can_flush(steps: list[Step]) -> bool:
            for item in steps:
                for kind, link in TEMPLATE.findall(item.content):
                    if kind == "url" and link not in published_now:
                        return False
                    if kind == "manual" and link not in available_manual_now:
                        return False
            return True

        for resource in resources:
            if not isinstance(resource, dict) or resource.get("id") not in used_resources:
                continue
            rid = resource["id"]
            append_steps(by_stage_resource.get(("substantive", rid), []))
            append_steps(by_stage_resource.get(("indexes", rid), []))
            remaining = by_stage_resource.get(("footers", rid), [])
            if not dependency_order and not can_flush(remaining):
                missing = sorted({link for item in remaining for kind, link in TEMPLATE.findall(item.content)
                                  if (kind == "url" and link not in published_now)
                                  or (kind == "manual" and link not in available_manual_now)})
                plan.issues.append(f"{rid}: footer cannot finish before the next resource; "
                                   f"unpublished links: {', '.join(missing)}. Fix these links before publishing.")
            append_steps(remaining)
        append_steps(by_stage_resource.get(("master", "master_index"), []))
        plan.steps = reordered

    if dependency_order and verify_links and not plan.issues:
        try:
            plan.steps = dependency_order_steps(document, plan.steps, set(known_anchors or ()),
                                                set(known_manual or ()))
        except PublicationError as exc:
            plan.issues.append(str(exc))

    # Check syntax, known anchors, and forward references without reaching Discord.
    published: set[str] = set(known_anchors or ())
    available_manual: set[str] = set(known_manual or ())
    for step in plan.steps:
        if step.kind == "pause":
            available_manual.update(step.bindings)
            continue
        if step.kind != "send":
            continue
        if not verify_links:
            continue  # A scoped run checks links against just the selected steps and stored links.
        for kind, anchor in TEMPLATE.findall(step.content):
            if kind == "url":
                if anchor not in plan.declared_anchors and anchor not in published:
                    plan.issues.append(f"{step.key}: unknown message anchor {anchor}")
                elif anchor not in published:
                    plan.issues.append(f"{step.key}: reference to {anchor} before its message is published")
            elif kind == "manual":
                if anchor not in late_links:
                    plan.issues.append(f"{step.key}: manual link '{anchor}' is not declared in manual_links")
                elif anchor not in available_manual:
                    plan.issues.append(f"{step.key}: manual link '{anchor}' must follow its YAGPDB/pause checkpoint")
        try:
            render_tokens(step.content, {}, assets, external, mock=True)
        except PublicationError as exc:
            plan.issues.append(f"{step.key}: {exc}")
        if step.anchor:
            published.add(step.anchor)
        if step.resource in first_anchors:
            published.add(step.resource)
            first_anchors.discard(step.resource)
    if len(plan.steps) > 20000:
        plan.issues.append("Over 20,000 publication steps are not supported")
    return plan


# The compiler in older releases budgeted 18 digits per internal permalink ID.
# Existing jobs freeze their execution plan, so fixing compile_plan alone does
# not repair them. Only re-page unsent auto-generated index messages; never
# change the cursor, posted content, anchors, checkpoints or the manifest.
INDEX_PAGE = re.compile(r"^([a-z][a-z0-9_-]*)\.index\.(\d+)$")


def refresh_unsent_index_pages(document: dict[str, Any], old_plan: Plan,
                               cursor: int, registry: dict[str, Any]) -> tuple[Plan, list[str]]:
    """Recompile index page groups while preserving the recorded prefix.

    A job with an incompatible published prefix is left untouched and fails
    safely, rather than editing messages, duplicating a link, or skipping one.
    """
    if not 0 <= cursor <= len(old_plan.steps):
        raise PublicationError("Invalid cursor while checking saved index pages")
    canonical = compile_plan(document, known_anchors=set(registry["anchors"]),
                             known_manual=set(registry["manual_links"]), verify_links=False)
    if canonical.issues:
        raise PublicationError("Cannot refresh saved index pages: " + "; ".join(canonical.issues[:5]))
    pages: dict[str, list[Step]] = {}
    for step in canonical.steps:
        if step.kind == "send" and step.stage == "indexes" and INDEX_PAGE.fullmatch(step.key):
            pages.setdefault(step.resource, []).append(step)
    stored = registry["messages"]
    out = []
    changed = []
    old = old_plan.steps
    i = 0
    while i < len(old):
        step = old[i]
        if step.kind != "send" or step.stage != "indexes" or not INDEX_PAGE.fullmatch(step.key):
            out.append(step)
            i += 1
            continue
        j = i + 1
        while (j < len(old) and old[j].kind == "send" and old[j].stage == "indexes"
               and old[j].resource == step.resource and INDEX_PAGE.fullmatch(old[j].key)):
            j += 1
        before = old[i:j]
        after = pages.get(step.resource, [])
        # Already completed groups are immutable even if they were packed
        # using the old estimate. Jobs created with the new compiler are a no-op.
        if j <= cursor or not after or [x.as_dict() for x in before] == [x.as_dict() for x in after]:
            out.extend(before)
            i = j
            continue
        # On a continuation job the first unsent page may be .1 or .2.
        # Match those pages with their canonical positions rather than
        # inserting the omitted title/earlier pages again.
        first_number = int(INDEX_PAGE.fullmatch(before[0].key).group(2))
        prefix_count = max(0, min(j, cursor) - i)
        while prefix_count < len(before) and before[prefix_count].key in stored:
            prefix_count += 1
        if prefix_count == len(before):
            out.extend(before)
            i = j
            continue
        if any(x.key in stored for x in before[prefix_count:]):
            raise PublicationError(f"{step.resource}: recorded index pages are not a contiguous prefix; manual review required")
        if any(x.key not in stored for x in before[:prefix_count]):
            raise PublicationError(f"{step.resource}: saved cursor skips an unrecorded index page; manual review required")
        after = after[first_number:]
        if [x.as_dict() for x in before] == [x.as_dict() for x in after]:
            out.extend(before)
            i = j
            continue
        # The corrected compiler only changes page packing. Every unique
        # link must appear in the same order, even if a continued parent is
        # repeated. No previously sent page may change content or metadata.
        def refs(seq):
            return list(dict.fromkeys((kind, key) for x in seq for kind, key in TEMPLATE.findall(x.content)))
        if (not after or refs(before) != refs(after)
                or [x.as_dict() for x in before[:prefix_count]] != [x.as_dict() for x in after[:prefix_count]]):
            raise PublicationError(f"{step.resource}: corrected index pages would alter previously published content or links; use a controlled redo instead")
        if any(x.destination != step.destination or x.resource != step.resource for x in after):
            raise PublicationError(f"{step.resource}: corrected index destination changed")
        if any(x.key in stored for x in after[prefix_count:]):
            raise PublicationError(f"{step.resource}: corrected index page already exists; manual review required")
        if any(x.kind == "send" and x.key in stored and x.destination == step.destination for x in old[j:]):
            raise PublicationError(f"{step.resource}: cannot re-page an index before a later published message in the same destination")
        out.extend(after)
        changed.append(f"{step.resource}: {len(before)} -> {len(after)} index pages")
        i = j
    if not changed:
        return old_plan, []
    if [x.as_dict() for x in out[:cursor]] != [x.as_dict() for x in old[:cursor]]:
        raise PublicationError("Index refresh would move the completed cursor")
    if len({x.key for x in out}) != len(out):
        raise PublicationError("Index refresh produced duplicate step keys")
    if len(out) > 20000:
        raise PublicationError("Refreshed plan exceeds the supported step count")
    # Assert all non-index steps, including boundary pauses, are identical.
    def non_index(seq):
        return [x.as_dict() for x in seq if not (x.kind == "send" and x.stage == "indexes" and INDEX_PAGE.fullmatch(x.key))]
    if non_index(out) != non_index(old):
        raise PublicationError("Index refresh would alter non-index publication steps")
    result = Plan(steps=out, issues=list(old_plan.issues), warnings=list(old_plan.warnings),
                  declared_anchors=set(old_plan.declared_anchors))
    return result, changed


PUBLICATION_PHASES = ("all", "content", "navigation", "master")


def destination_ids(destination: dict[str, Any]) -> set[str]:
    """IDs by which a user can select a channel, existing thread, or forum."""
    kind = destination["type"]
    if kind in ("channel", "auto"):
        return {str(destination["channel_id"])}
    if kind == "thread":
        return {str(destination["thread_id"])}
    ids = {str(destination["forum_id"])}
    if destination.get("thread_id"):
        ids.add(str(destination["thread_id"]))
    return ids


def selected_destinations(document: dict[str, Any], channel: str | None = None) -> set[str]:
    """Pick destinations by a JSON key or Discord ID.

    When a channel is selected, validate *its* configuration without requiring
    unrelated draft channel definitions to be complete yet.
    """
    raw = document.get("destinations")
    if not isinstance(raw, dict) or not raw:
        raise PublicationError("destinations must be a nonempty object")
    value = (channel or "").strip()
    if not value:
        return set(validate_destinations(document))
    if value in raw:
        keys = {value}
    else:
        keys = set()
        for key, target in raw.items():
            if not isinstance(target, dict):
                continue
            kind = target.get("type")
            if kind not in ("channel", "auto", "thread", "forum"):
                continue
            try:
                if value in destination_ids(target):
                    keys.add(key)
            except KeyError:
                continue
    if not keys:
        options = ", ".join(sorted(raw))
        raise PublicationError(f"Unknown channel/destination '{value}'. Use a destination key or Discord channel/forum/thread ID. Available: {options}")
    selected = {key: raw[key] for key in keys}
    validate_destinations({"destinations": selected})
    return keys


def select_plan(document: dict[str, Any], full: Plan, *, channel: str | None = None,
                phase: str = "all", known_anchors: set[str] | None = None,
                known_manual: set[str] | None = None) -> Plan:
    """Restrict a manifest to one destination (or all) and an optional stage.

    Crucially, an anchor belonging to an unselected channel is not considered
    available merely because the *full* JSON declares it. It must already
    exist in the permanent registry. This prevents broken cross-channel URLs.
    """
    if phase not in PUBLICATION_PHASES:
        raise PublicationError(f"phase must be one of {', '.join(PUBLICATION_PHASES)}")
    destinations = selected_destinations(document, channel)
    stages = ({"all": {"substantive", "indexes", "footers", "master"},
               "content": {"substantive"},
               "navigation": {"indexes", "footers"},
               "master": {"master"}}[phase])
    steps = [step for step in full.steps
             if step.destination in destinations and step.stage in stages]
    if not steps:
        chosen = (channel or "all destinations")
        raise PublicationError(f"No publication steps in channel '{chosen}' for phase '{phase}'")
    issues = list(full.issues)
    if (document.get("settings", {}).get("dependency_order") or
            document.get("settings", {}).get("reserve_forum_posts")) and not issues:
        try:
            steps = dependency_order_steps(document, steps, set(known_anchors or ()), set(known_manual or ()))
        except PublicationError as exc:
            issues.append(str(exc))
    if document.get("settings", {}).get("pause_between_destinations"):
        steps = add_channel_boundaries(steps)
    result = Plan(steps=steps, issues=issues,
                  warnings=list(full.warnings), declared_anchors=set(full.declared_anchors))
    published = set(known_anchors or ())
    manual = set(known_manual or ())
    first_resource_messages: set[str] = set()
    for step in steps:
        if step.kind == "pause":
            manual.update(step.bindings)
            continue
        if step.kind != "send":
            continue
        for kind, anchor in TEMPLATE.findall(step.content):
            if kind == "url" and anchor not in published:
                result.issues.append(
                    f"{step.key}: missing published link '{{{{url:{anchor}}}}}'. "
                    "Publish the dependency's channel first, or use phase:content and publish indexes later."
                )
            if kind == "manual" and anchor not in manual:
                result.issues.append(
                    f"{step.key}: missing YAGPDB/manual link '{anchor}'. "
                    "Publish the relevant checkpoint first or bind its link in a prior job."
                )
        try:
            render_tokens(step.content, {}, document.get("assets", {}),
                          document.get("external_links", {}), mock=True)
        except PublicationError as exc:
            result.issues.append(f"{step.key}: {exc}")
        if step.anchor:
            published.add(step.anchor)
        if step.stage == "substantive" and step.resource and step.resource not in first_resource_messages:
            published.add(step.resource)
            first_resource_messages.add(step.resource)
    return result


def add_channel_boundaries(steps: list[Step]) -> list[Step]:
    """Pause only after the current document's scheduled messages."""
    result = []
    for i, step in enumerate(steps):
        result.append(step)
        if (not step.reservation and i + 1 < len(steps)
                and step.destination != steps[i + 1].destination):
            result.append(Step(kind="pause", key=f"channel-boundary-{i}", stage=step.stage,
                               resource=step.resource, destination=step.destination,
                               notice="Channel publication segment finished. Use /publish_resume when ready."))
    return result


def footer_order_issues(document: dict[str, Any], steps: list[Step],
                        registry: dict[str, Any] | None = None) -> list[str]:
    """Detect late/missing footer steps, including plans frozen by earlier builds."""
    if not document.get("settings", {}).get("finish_documents_as_you_go"):
        return []
    stored = (registry or {}).get("messages", {})
    expected = compile_plan(document, known_anchors=set((registry or {}).get("anchors", {})),
                            known_manual=set((registry or {}).get("manual_links", {})), verify_links=False)
    by_resource = {}
    for step in expected.steps:
        if step.kind == "send" and step.stage == "footers":
            by_resource.setdefault(step.resource, set()).add(step.key)
    issues = []
    # For each resource that has work scheduled, no missing footer may be
    # postponed until after another resource's messages or a channel pause.
    positions = {s.key: i for i, s in enumerate(steps) if s.kind == "send"}
    active = {s.resource for s in steps if s.kind == "send" and s.resource != "master_index"}
    for rid in active:
        pending = by_resource.get(rid, set()) - set(stored)
        missing = pending - set(positions)
        if missing:
            issues.append(f"{rid}: missing footer steps: {', '.join(sorted(missing))}")
            continue
        indices = [i for i, s in enumerate(steps) if s.resource == rid and s.kind == "send" and not s.reservation]
        if not indices:
            continue
        first = min(indices)
        last = max(indices)
        if any(s.kind == "send" and not s.reservation and s.resource != rid or s.kind == "pause" and s.key.startswith("channel-boundary-")
               for s in steps[first:last+1]):
            issues.append(f"{rid}: publication leaves and returns to the document instead of finishing its footer")
        if pending:
            last_body = max((i for i in indices if steps[i].stage != "footers"), default=-1)
            if min(positions[k] for k in pending) <= last_body:
                issues.append(f"{rid}: footer precedes its index or content")
    return issues


def fix_footer_navigation(document: dict[str, Any], registry: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Keep the precise known links; replace only the audited forward links.

    These parent-forum links are explicitly labelled as such. Never turn an
    arbitrary unresolved section link into a misleading message permalink.
    Already posted footer blocks are immutable.
    """
    result = copy.deepcopy(document)
    registry = registry or {}
    stored = registry.get("messages", {})
    known = registry.get("anchors", {})
    resources = {r["id"]: r for r in result["resources"]}
    def channel_link(rid):
        dest = result["destinations"][resources[rid]["destination"]]
        cid = dest.get("forum_id") or dest.get("channel_id") or dest.get("thread_id")
        return f"https://discord.com/channels/{result['guild_id']}/{cid}"
    edits = []
    for rid, resource in resources.items():
        for block in resource.get("footer", []):
            if block.get("type") != "text":
                continue
            prefix = f"{rid}.footer.{block['id']}."
            if any(k.startswith(prefix) for k in stored):
                continue
            before = text = block["text"]
            if rid == "community-policies":
                if "terms-privacy-data-use" in resources and "terms-privacy-data-use" not in known:
                    text = text.replace("[Review the Terms and Privacy Policy]({{url:terms-privacy-data-use}})",
                        f"Find **Terms, Privacy & Data Use** in [Rules and Policies](<{channel_link('terms-privacy-data-use')}>)")
                if "union-member-rights" in resources and "union-member-rights" not in known:
                    text = text.replace("[Union & Member Rights]({{url:union-member-rights}})",
                        f"Find **Union & Member Rights** in [Rules and Policies](<{channel_link('union-member-rights')}>)")
            if rid == "staff-overview" and "full-staff-index" in resources and "full-staff-index" not in known:
                text = text.replace("[Full Staff Index]({{url:full-staff-index}})",
                    f"Find **Full Staff Index** in the [staff guide forum](<{channel_link('full-staff-index')}>)")
            if rid == "iso-offering" and "community-policies" in resources:
                # Older saved manifests may still have the original forward commission link.
                local = next((b["id"] for b in resource["blocks"] if b.get("type") == "heading" and b["id"] == "commission-guidance"), None)
                if local:
                    text = re.sub(r"\{\{url:community-policies\.[a-z0-9_-]*commission[a-z0-9_-]*\}\}",
                                  "{{url:iso-offering." + local + "}}", text)
            if before != text:
                block["text"] = text
                edits.append(f"{rid}.{block['id']}")
    return result, edits


def build_footer_repair(document: dict[str, Any], job: dict[str, Any], registry: dict[str, Any],
                        old_steps: list[Step]) -> tuple[dict[str, Any], Plan, list[str], list[str]]:
    """Append missing footers and continue an existing all-phase job without resetting any records."""
    if job.get("publication_phase", "all") != "all" or not document.get("settings", {}).get("finish_documents_as_you_go"):
        raise PublicationError("Footer repair requires an all-phase finish-as-you-go publication job")
    cursor = int(job.get("cursor", 0))
    if not 0 <= cursor <= len(old_steps):
        raise PublicationError("Saved job cursor is invalid")
    stored = registry["messages"]
    if any(s.kind == "send" and s.key not in stored for s in old_steps[:cursor]):
        raise PublicationError("A completed send is missing from the registry; reconcile it first")
    if any(k not in job.get("manual_links", {}) for k in job.get("required_bindings", [])):
        raise PublicationError("Bind the current checkpoint's required manual links first")
    updated, edits = fix_footer_navigation(document, registry)
    anchors = set(registry["anchors"])
    manual = set(registry.get("manual_links", {})) | set(job.get("manual_links", {}))
    full = compile_plan(updated, known_anchors=anchors, known_manual=manual, verify_links=False)
    if full.issues:
        raise PublicationError("Footer repair compilation failed: " + "; ".join(full.issues[:8]))
    selected = select_plan(updated, full, channel=job.get("channel_selector", ""), phase="all",
                           known_anchors=anchors, known_manual=manual)
    if selected.issues:
        raise PublicationError("Footer repair selection failed: " + "; ".join(selected.issues[:8]))
    # Keep exact key/order of each resource's already posted prefix. No body or
    # index is deleted, edited, recreated, or skipped without a registry record.
    by_resource = {}
    for s in selected.steps:
        if s.kind == "send":
            by_resource.setdefault(s.resource, []).append(s)
    for rid, steps in by_resource.items():
        prior = [k for k, v in sorted(stored.items(), key=lambda kv: int(kv[1]["message_id"])) if v.get("resource") == rid]
        proposed = [s.key for s in steps]
        if prior != proposed[:len(prior)]:
            raise PublicationError(f"{rid}: published messages are not a prefix of the corrected document; no changes made")
    passed_pauses = {s.key for s in old_steps[:cursor] if s.kind == "pause" and not s.key.startswith("channel-boundary-")}
    remaining_rev = []
    later_sent = set()
    for s in reversed(selected.steps):
        if s.kind == "send" and s.key in stored:
            later_sent.add(s.resource)
            continue
        if s.kind == "pause" and (s.key.startswith("channel-boundary-") or s.key in passed_pauses or s.resource in later_sent):
            continue
        remaining_rev.append(s)
    remaining = list(reversed(remaining_rev))
    # Confirm every recorded message matches its unmodified key/destination and
    # that appending to an existing document cannot accidentally open a new post.
    repairs = []
    for rid, steps in by_resource.items():
        prior = [v for v in stored.values() if v.get("resource") == rid]
        missing = [s for s in steps if s.key not in stored]
        if not prior or not missing:
            continue
        if any(s.stage == "footers" for s in missing) and all(s.stage == "footers" for s in missing):
            repairs.append(rid)
        dest = updated["destinations"][steps[0].destination]
        channels = {str(v["channel_id"]) for v in prior}
        if len(channels) != 1:
            raise PublicationError(f"{rid}: existing messages span multiple channels")
        channel = next(iter(channels))
        key = steps[0].destination + (f"::{rid}" if dest.get("forum_per_resource") else "")
        mapping = registry["destinations"].get(key)
        if mapping and str(mapping.get("thread_id")) != channel:
            raise PublicationError(f"{rid}: forum association does not match recorded messages")
        if not mapping and channel != str(dest.get("thread_id") or dest.get("channel_id") or ""):
            raise PublicationError(f"{rid}: missing existing thread association; refusing to create a duplicate")
        # If the same physical text channel already contains a later document,
        # appending here would not restore the document's visual ordering.
        last = max(int(v["message_id"]) for v in prior)
        if any(str(v.get("channel_id")) == channel and v.get("resource") != rid and int(v["message_id"]) > last
               for v in stored.values()):
            raise PublicationError(f"{rid}: a later document already occupies this same physical channel; manual review needed")
    if not remaining:
        raise PublicationError("No missing publication messages or checkpoints remain")
    if updated.get("settings", {}).get("pause_between_destinations"):
        remaining = add_channel_boundaries(remaining)
    plan = Plan(steps=remaining, warnings=full.warnings, declared_anchors=full.declared_anchors)
    problems = footer_order_issues(updated, plan.steps, registry)
    if problems:
        raise PublicationError("Unsafe footer order: " + "; ".join(problems[:8]))
    return updated, plan, edits, repairs


def redo_registry(registry: dict[str, Any], destination: str, resource: str) -> tuple[dict[str, Any], set[str], set[str]]:
    """Return a reduced registry; do not alter unrelated progress or Discord posts."""
    new = copy.deepcopy(registry)
    keys = {k for k, v in new["messages"].items()
            if v.get("destination") == destination and v.get("resource") == resource}
    if not keys:
        raise PublicationError("The selected destination has no recorded publication messages to redo")
    anchors = {k for k, v in new["anchors"].items() if v.get("message_key") in keys}
    for k in keys:
        del new["messages"][k]
    for k in anchors:
        del new["anchors"][k]
    new["destinations"].pop(destination, None)
    new["destinations"].pop(f"{destination}::{resource}", None)
    return new, keys, anchors


def build_redo_continuation(document: dict[str, Any], previous: dict[str, Any],
                            registry: dict[str, Any], destination: str, resource: str,
                            *, channel: str = "", phase: str = "all") -> tuple[dict[str, Any], Plan]:
    """Rebuild the selected resource and continue the original selection, not its stale cursor.

    Already-published resources outside the redo retain their old source blocks.
    Existing messages must be an ordered prefix of those blocks; no insertions,
    deletions, or edits of unrelated published messages are permitted.
    """
    if phase not in ("all", "content"):
        raise PublicationError("Redo requires a content or all-phase job, not a navigation-only job")
    merged = copy.deepcopy(document)
    old_resources = {r["id"]: r for r in previous["resources"]}
    published_resources = {v.get("resource") for v in registry["messages"].values()}
    for i, item in enumerate(merged["resources"]):
        rid = item["id"]
        if rid != resource and rid in published_resources:
            if rid not in old_resources:
                raise PublicationError(f"Cannot prove the original source of published resource {rid}")
            if old_resources[rid]["destination"] != item["destination"]:
                raise PublicationError(f"Published resource {rid} was moved to a different destination")
            merged["resources"][i] = copy.deepcopy(old_resources[rid])
    # Reuse explicitly selected live tags from the old job when the replacement
    # upload has empty placeholders. Never invent a tag or change channel IDs.
    for key, dest in merged["destinations"].items():
        old = previous.get("destinations", {}).get(key)
        if not isinstance(old, dict):
            continue
        if destination_ids(dest) != destination_ids(old):
            if any(v.get("destination") == key for v in registry["messages"].values()) or key == destination:
                raise PublicationError(f"Published destination {key} has changed its Discord ID")
            continue
        old_tags = old.get("create_thread", {}).get("tag_ids", [])
        if old_tags and not dest.get("create_thread", {}).get("tag_ids"):
            dest.setdefault("create_thread", {})["tag_ids"] = copy.deepcopy(old_tags)
    # Prior source blocks may use an asset or external-link alias no longer present.
    for name in ("assets", "external_links"):
        for key, value in previous.get(name, {}).items():
            merged.setdefault(name, {}).setdefault(key, value)
    for key in previous.get("manual_links", []):
        if key not in merged.setdefault("manual_links", []):
            merged["manual_links"].append(key)
    targets = selected_destinations(merged, channel)
    if destination not in targets:
        raise PublicationError("The requested destination does not belong to the original job selection")
    anchors = set(registry["anchors"])
    manual = set(registry["manual_links"])
    full = compile_plan(merged, known_anchors=anchors, known_manual=manual, verify_links=False)
    if full.issues:
        raise PublicationError("Replacement JSON failed compilation: " + "; ".join(full.issues[:8]))
    redo = [s for s in full.steps if s.resource == resource and s.destination == destination]
    if not redo or redo[0].kind != "send" or redo[0].stage != "substantive":
        raise PublicationError("Replacement resource does not have a valid opening message")
    if not any(s.stage == "footers" for s in redo):
        raise PublicationError("Replacement resource has no footer; refusing incomplete redo")
    stages = {"substantive", "indexes", "footers", "master"} if phase == "all" else {"substantive"}
    others = [s for s in full.steps if s.resource != resource and s.destination in targets and s.stage in stages]
    stored = registry["messages"]
    # No previously sent message may disappear or be inserted before a later
    # recorded message. Already completed phases outside this selection are left alone.
    by_resource = {s.resource for s in others if s.kind == "send"}
    for rid in by_resource:
        proposed = [s.key for s in others if s.resource == rid and s.kind == "send"]
        prior = [k for k, v in sorted(stored.items(), key=lambda kv: int(kv[1]["message_id"]))
                 if v.get("resource") == rid and v.get("stage") in stages]
        if prior != proposed[:len(prior)]:
            raise PublicationError(f"Published steps for {rid} do not match the saved manifest prefix; "
                                   "refusing to replay or reorder another resource")
    # A checkpoint with a later registered send in the same resource was already
    # passed. Re-run checkpoints for the replacement thread, never for old ones.
    later_sent: set[str] = set()
    remaining_rev: list[Step] = []
    for step in reversed(others):
        if step.kind == "send" and step.key in stored:
            later_sent.add(step.resource or "")
            continue
        if step.kind == "pause" and step.resource in later_sent:
            continue
        remaining_rev.append(step)
    steps = redo + list(reversed(remaining_rev))
    result = Plan(steps=steps, warnings=list(full.warnings), declared_anchors=set(full.declared_anchors))
    # Validate the *actual* remaining sequence, including moved replacement
    # footer, before any registry mutation or Discord send.
    for step in steps:
        if step.kind == "pause":
            manual.update(step.bindings)
            continue
        for kind, key in TEMPLATE.findall(step.content):
            if kind == "url" and key not in anchors:
                result.issues.append(f"{step.key}: missing published dependency {key}")
            if kind == "manual" and key not in manual:
                result.issues.append(f"{step.key}: missing manual dependency {key}")
        if step.anchor:
            anchors.add(step.anchor)
        if step.stage == "substantive" and step.resource:
            anchors.add(step.resource)
    if result.issues:
        raise PublicationError("Cannot safely redo: " + "; ".join(result.issues[:8]))
    if merged.get("settings", {}).get("pause_between_destinations"):
        result.steps = add_channel_boundaries(steps)
    return merged, result


# Publication pacing is stored with each frozen job, not in the source manifest.
PUBLICATION_MODES = ("manifest", "each_forum", "yagpdb")


def apply_publication_mode(plan: Plan, mode: str, forum_destinations: set[str],
                           *, started_resources: set[str] | None = None) -> Plan:
    """Replace only generated boundary pauses. Never remove a manifest checkpoint.

    each_forum: finish each individual forum post, including shared parent forums.
    yagpdb: stop before entering each resource with manual checkpoints, then at
    every manual checkpoint, with no completion pauses between ordinary posts.
    A resource whose publication has already begun does not need another entry gate.
    """
    if mode not in PUBLICATION_MODES:
        raise PublicationError(f"Unknown publication mode: {mode}")
    if mode == "manifest":
        return plan
    steps = [s for s in plan.steps if not (s.kind == "pause" and
             s.key.startswith(("channel-boundary-", "yagpdb-entry-")))]
    started = set(started_resources or ())
    checkpoint_resources = {s.resource for s in steps if s.kind == "pause"}
    out = []
    entered = set(started)
    finished = set()
    last_index = {s.resource: i for i, s in enumerate(steps)}
    for i, step in enumerate(steps):
        rid = step.resource
        # The starter is already its final message. Do not trigger a
        # manual-entry or completion pause during the reservation phase.
        if step.reservation:
            out.append(step)
            continue
        if (mode == "yagpdb" and rid in checkpoint_resources and rid not in entered):
            out.append(Step(kind="pause", key=f"yagpdb-entry-{rid}", stage=step.stage,
                            resource=rid, destination=step.destination,
                            notice=f"Next document ({rid}) has manual YAGPDB checkpoints. "
                                   "Use /publish_resume when ready to begin it."))
        entered.add(rid)
        out.append(step)
        # A complete resource (not a destination-key change) is the unit of
        # publication. The full manifest's chronological compiler keeps its
        # index and footer together. Never stop part-way through a resource.
        if (mode == "each_forum" and step.destination in forum_destinations and
                rid != "master_index" and rid not in finished and
                i + 1 < len(steps) and steps[i + 1].resource != rid and
                last_index[rid] == i):
            out.append(Step(kind="pause", key=f"channel-boundary-forum-{rid}", stage=step.stage,
                            resource=rid, destination=step.destination,
                            notice=f"Forum post ({rid}) is complete. Use /publish_resume when ready."))
            finished.add(rid)
    if len({s.key for s in out}) != len(out):
        raise PublicationError("Publication pacing produced duplicate step keys")
    return Plan(steps=out, issues=list(plan.issues), warnings=list(plan.warnings),
                declared_anchors=set(plan.declared_anchors))


def restart_point(document: dict[str, Any], point: str, position: str = "from") -> int:
    """Resolve resource ID or an unambiguous destination key. No numeric guesses."""
    resources = document["resources"]
    order = [r["id"] for r in resources]
    if document.get("master_index"):
        order.append("master_index")
    point = point.strip().lower()
    if point in order:
        i = order.index(point)
    else:
        matches = [n for n, r in enumerate(resources) if r["destination"] == point]
        if len(matches) != 1:
            raise PublicationError("Choose an exact resource ID (see /publish_points); "
                                   "a shared destination such as staff_guide is ambiguous")
        i = matches[0]
    if position not in ("from", "after"):
        raise PublicationError("position must be from or after")
    i += position == "after"
    if i >= len(order):
        raise PublicationError("No document remains after that point")
    return i


def manual_checkpoint_owners(document: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """A binding has one unambiguous checkpoint owner in a saved manifest."""
    owners = {}
    for resource in document.get("resources", []):
        for block in resource.get("blocks", []):
            if block.get("type") != "pause":
                continue
            for key in block.get("binds", []):
                owner = (resource["id"], block["id"])
                if key in owners:
                    raise PublicationError(f"Manual link {key} has multiple checkpoint owners; reconcile before rebuilding")
                owners[key] = owner
    return owners


def restart_binding_keys(previous, merged, selected):
    old, new = manual_checkpoint_owners(previous), manual_checkpoint_owners(merged)
    keys = {k for owners in (old, new) for k, owner in owners.items() if owner[0] in selected}
    for k in keys:
        if any(k in owners and owners[k][0] not in selected for owners in (old, new)):
            raise PublicationError(f"Manual link {k} crosses the retained/rebuilt checkpoint boundary")
    return keys


def invalidate_restart_bindings(previous, merged, selected, registry, reduced, retained_steps):
    keys = restart_binding_keys(previous, merged, selected)
    if not keys:
        return keys
    for st in retained_steps:
        if st.key not in reduced["messages"] or st.kind != "send":
            continue
        refs = {k for kind, k in TEMPLATE.findall(st.content) if kind == "manual"}
        if refs & keys:
            raise PublicationError(f"Retained message {st.key} uses a manual link being replaced; choose an earlier restart point")
    # Other jobs can have recorded manual references not in this manifest.
    for k, rec in reduced["messages"].items():
        if keys.intersection(rec.get("manual_references", [])):
            raise PublicationError(f"Retained message {k} uses a manual link being replaced; include its resource")
    for k in keys:
        reduced["manual_links"].pop(k, None)
    return keys


def retained_reservation_keys(previous, merged, registry, old_plan, old_full, suffix, invalidated):
    """Keep unchanged reserved starters and their forum associations. If replies
    exist they must be removed before appending replacements, never the starter.
    The service verifies real message content, author and parent before commit.
    """
    if not previous.get("settings", {}).get("reserve_forum_posts"):
        return set()
    canonical = compile_plan(previous)
    reserved = {st.key for plan in (canonical, old_plan) for st in plan.steps if st.reservation}
    if not reserved:
        return set()
    old = {st.key: st for st in old_full.steps if st.kind == "send"}
    new_plan = compile_plan(merged, known_anchors=set(registry["anchors"]),
                            known_manual=set(registry["manual_links"]), verify_links=False)
    if new_plan.issues:
        raise PublicationError("Restart manifest invalid: " + "; ".join(new_plan.issues[:8]))
    new = {st.key: st for st in new_plan.steps if st.kind == "send"}
    old_resources = {r["id"]: r for r in previous["resources"]}
    new_resources = {r["id"]: r for r in merged["resources"]}
    keep = set()
    for key in reserved:
        rec = registry["messages"].get(key)
        a, b = old.get(key), new.get(key)
        if not rec or rec.get("resource") not in suffix or not a or not b:
            continue
        if replace(a, reservation=False).as_dict() != replace(b, reservation=False).as_dict():
            continue
        d = previous["destinations"][a.destination]
        rk = a.destination + (f"::{a.resource}" if d.get("forum_per_resource") else "")
        mapping = registry["destinations"].get(rk)
        if not mapping or str(mapping.get("thread_id")) != str(rec.get("channel_id")):
            continue
        if str(mapping.get("forum_id")) != str(d.get("forum_id") or d.get("channel_id")):
            continue
        # The forum creation metadata must not change when reusing a post.
        nd = merged["destinations"][b.destination]
        r1, r2 = old_resources[a.resource], new_resources[b.resource]
        if any(r1.get(f) != r2.get(f) for f in ("title", "forum_tag_ids")) or d.get("create_thread") != nd.get("create_thread"):
            continue
        if any(registry["anchors"].get(alias, {}).get("message_key") != key for alias in (a.resource, a.anchor)):
            continue
        # An opener cannot be retained if its rendered content changes.
        stable = True
        for kind, name in TEMPLATE.findall(a.content):
            if kind in ("asset", "external"):
                table = "assets" if kind == "asset" else "external_links"
                stable &= previous.get(table, {}).get(name) == merged.get(table, {}).get(name)
            elif kind == "manual":
                stable &= name not in invalidated and name in registry["manual_links"]
            elif kind == "url":
                stable &= name in registry["anchors"]
        if stable:
            keep.add(key)
    # A retained opener may link to another retained opener, but not a reply
    # or title whose ID will change. Iterate to a fixed point.
    while True:
        bad = set()
        for key in keep:
            for kind, name in TEMPLATE.findall(old[key].content):
                if kind == "url":
                    target = registry["anchors"].get(name, {}).get("message_key")
                    if registry["messages"].get(target, {}).get("resource") in suffix and target not in keep:
                        bad.add(key)
        if not bad:
            break
        keep -= bad
    return keep


def build_restart_continuation(document: dict[str, Any], previous: dict[str, Any],
                               registry: dict[str, Any], old_plan: Plan,
                               point: str, position: str = "from"):
    """Plan a suffix replacement of a full, chronological job, with no I/O.

    Prefix documents and their existing message IDs are immutable. Restarting
    from a published resource also rebuilds all subsequent published resources
    and the final directory. Reusing old posts would leave stale index links.
    Live validation of replacement targets and incoming links is the service's job.
    """
    if str(document.get("guild_id")) != str(previous.get("guild_id")):
        raise PublicationError("Replacement JSON belongs to another guild")
    if not (document.get("settings", {}).get("finish_documents_as_you_go") and
            previous.get("settings", {}).get("finish_documents_as_you_go")):
        raise PublicationError("Restart requires chronological, complete-document publication")
    for setting in ("message_character_limit", "hierarchical_indexes", "index_divider_asset"):
        if document.get("settings", {}).get(setting) != previous.get("settings", {}).get(setting):
            raise PublicationError(f"Structural setting {setting} changed; keep it unchanged when restarting")
    old_resources = previous["resources"]
    old_ids = [r["id"] for r in old_resources]
    new_ids = [r["id"] for r in document["resources"]]
    # One deliberately narrow migration: move Server Info to the end and
    # integrate its former standalone master directory. All other IDs and
    # relative ordering must remain identical; ordinary restarts stay strict.
    i = restart_point(previous, point, position)
    migration = ("server-info" in old_ids and new_ids == [r for r in old_ids if r != "server-info"] + ["server-info"]
                 and old_ids[i:i+1] == ["server-info"] and position == "from"
                 and bool(previous.get("master_index")) and not document.get("master_index")
                 and document.get("settings", {}).get("integrated_public_index") is True
                 and previous["master_index"].get("destination") == next(r["destination"] for r in old_resources if r["id"] == "server-info"))
    if len(set(old_ids)) != len(old_ids) or (old_ids != new_ids and not migration):
        raise PublicationError("Restart requires the same resource IDs and order as the original job (except the explicit Server Info integration migration)")
    if not migration:
        if bool(previous.get("master_index")) != bool(document.get("master_index")):
            raise PublicationError("Restart cannot add or remove the master directory")
        if previous.get("master_index", {}).get("destination") != document.get("master_index", {}).get("destination"):
            raise PublicationError("The master directory destination changed")
    order = old_ids + (["master_index"] if previous.get("master_index") else [])
    suffix = set(order[i:])
    merged = copy.deepcopy(document)
    new_positions = {r["id"]: n for n, r in enumerate(merged["resources"])}
    # Keep earlier resource source, even if the uploaded revision changed it.
    for n, before in enumerate(old_resources):
        new_pos = new_positions[before["id"]]
        after = merged["resources"][new_pos]
        if before["destination"] != after["destination"]:
            raise PublicationError(f"Resource {before['id']} moved to a different destination")
        if n < i:
            merged["resources"][new_pos] = copy.deepcopy(before)
    for key, old in previous["destinations"].items():
        dest = merged["destinations"].get(key)
        if not dest or any(old.get(k) != dest.get(k) for k in
            ("type", "channel_id", "forum_id", "thread_id", "forum_per_resource")):
            raise PublicationError(f"Destination {key} changed; cannot restart safely")
        tags = old.get("create_thread", {}).get("tag_ids", [])
        if tags and not dest.get("create_thread", {}).get("tag_ids"):
            dest.setdefault("create_thread", {})["tag_ids"] = copy.deepcopy(tags)
    # Prefix links may use aliases no longer in the updated manifest. Preserve
    # them, but reject a changed alias used in retained messages, not just a
    # silently modified URL. Suffix-only aliases may be updated.
    old_full = compile_plan(previous, known_anchors=set(registry["anchors"]),
                            known_manual=set(registry["manual_links"]), verify_links=False)
    if old_full.issues:
        raise PublicationError("Original manifest no longer compiles: " + "; ".join(old_full.issues[:5]))
    stored = registry["messages"]
    saved_by_resource = {}
    full_by_resource = {}
    for s in old_plan.steps:
        if s.kind == "send": saved_by_resource.setdefault(s.resource, []).append(s)
    for s in old_full.steps:
        if s.kind == "send": full_by_resource.setdefault(s.resource, []).append(s)
    # The frozen plan may use older index pagination. Where it includes a
    # complete resource from its opening message, it is authoritative.
    actual_by_resource = {}
    for k, v in sorted(stored.items(), key=lambda kv: int(kv[1]["message_id"])):
        actual_by_resource.setdefault(v.get("resource"), []).append(k)

    def expected_sends(rid):
        canonical = full_by_resource.get(rid, [])
        saved = saved_by_resource.get(rid, [])
        return saved if saved and canonical and saved[0].key == canonical[0].key else canonical

    def complete(rid):
        expected_keys = [s.key for s in expected_sends(rid)]
        actual_keys = actual_by_resource.get(rid, [])
        required_footers = {s.key for s in full_by_resource.get(rid, []) if s.stage == "footers"}
        return bool(expected_keys) and actual_keys == expected_keys and required_footers.issubset(actual_keys)

    retained_ids = list(order[:i])
    for rid in retained_ids:
        if not complete(rid):
            raise PublicationError(f"Earlier resource {rid} is incomplete or has a different published layout. "
                                   "Choose it (or an earlier point) instead; no documents can be skipped.")
    if migration:
        # Later independent documents need not be reposted merely because
        # Server Info moved. Retain only complete documents whose *entire*
        # send sequence is identical to the proposed plan (pauses may differ).
        proposed = compile_plan(merged, known_anchors=set(registry["anchors"]),
                                known_manual=set(registry["manual_links"]), verify_links=False)
        if proposed.issues:
            raise PublicationError("Integrated manifest failed compilation: " + "; ".join(proposed.issues[:8]))
        proposed_sends = {}
        for s in proposed.steps:
            if s.kind == "send": proposed_sends.setdefault(s.resource, []).append(s.as_dict())
        candidates = {rid for rid in order[i+1:] if rid != "master_index" and complete(rid)
                      and [s.as_dict() for s in expected_sends(rid)] == proposed_sends.get(rid, [])}
        # If a retained candidate depends on a replacement anchor, rebuild it
        # too. Repeat until stable; live incoming-link checks still apply.
        while candidates:
            removed = suffix - candidates
            removed_anchor_names = {a for a, rec in registry["anchors"].items()
                                    if stored.get(rec.get("message_key"), {}).get("resource") in removed}
            dependent = {rid for rid in candidates if any(
                removed_anchor_names.intersection(stored[k].get("references") or [])
                for k in actual_by_resource.get(rid, [])) or any(
                kind == "url" and key in removed_anchor_names
                for s in expected_sends(rid) for kind, key in TEMPLATE.findall(s.content))}
            if not dependent: break
            candidates -= dependent
        retained_ids.extend(rid for rid in new_ids if rid in candidates)
        suffix -= candidates
    retained_steps = [s for rid in retained_ids for s in expected_sends(rid)]
    used_aliases = {"asset": set(), "external": set()}
    for s in retained_steps:
        for kind, key in TEMPLATE.findall(s.content):
            if kind in used_aliases: used_aliases[kind].add(key)
    for kind, name in (("asset", "assets"), ("external", "external_links")):
        for key, value in previous.get(name, {}).items():
            target = merged.setdefault(name, {})
            if key in used_aliases[kind] and key in target and target[key] != value:
                raise PublicationError(f"Updated {kind} alias {key} is used by earlier retained messages")
            target.setdefault(key, value)
    for key in previous.get("manual_links", []):
        if key not in merged.setdefault("manual_links", []):
            merged["manual_links"].append(key)
    reduced = copy.deepcopy(registry)
    invalidated = restart_binding_keys(previous, merged, suffix)
    kept_starters = retained_reservation_keys(previous, merged, registry, old_plan, old_full, suffix, invalidated)
    removed_keys = {k for k, v in stored.items() if v.get("resource") in suffix and k not in kept_starters}
    removed_anchors = {k for k, v in registry["anchors"].items() if v.get("message_key") in removed_keys}
    for k in removed_keys: del reduced["messages"][k]
    for k in removed_anchors: del reduced["anchors"][k]
    invalidate_restart_bindings(previous, merged, suffix, registry, reduced, old_full.steps)
    # Drop only registered forum associations wholly belonging to the suffix.
    # A shared thread containing a retained resource cannot be rebuilt.
    removed_posts = {}
    removed_channel_ids = {str(stored[k]["channel_id"]) for k in removed_keys}
    for reg_key, record in registry["destinations"].items():
        tid = str(record.get("thread_id"))
        if tid not in removed_channel_ids:
            continue
        retained_in_thread = {k for k, v in reduced["messages"].items() if str(v.get("channel_id")) == tid}
        if retained_in_thread:
            if retained_in_thread <= kept_starters:
                continue  # Keep the reserved opener; replace only its replies.
            raise PublicationError(f"Shared forum thread {reg_key} also contains retained messages")
        removed_posts[reg_key] = copy.deepcopy(record)
        del reduced["destinations"][reg_key]
    full = compile_plan(merged, known_anchors=set(reduced["anchors"]),
                        known_manual=set(reduced["manual_links"]), verify_links=False)
    if full.issues:
        raise PublicationError("Restart JSON failed compilation: " + "; ".join(full.issues[:8]))
    steps = [s for s in full.steps if s.resource in suffix and s.key not in kept_starters]
    replacement_order = ([rid for rid in new_ids if rid in suffix] + ["master_index"]
                         if migration else order[i:])
    first_body = next((s for s in steps if not s.reservation), None)
    if not first_body or first_body.resource != replacement_order[0]:
        raise PublicationError("Restart point has no chronological publication steps")
    if any(s.kind == "send" and s.key in reduced["messages"] for s in steps):
        raise PublicationError("Replacement steps collide with retained publication records")
    if merged.get("settings", {}).get("reserve_forum_posts"):
        steps = dependency_order_steps(merged, steps, set(reduced["anchors"]),
                                       set(reduced["manual_links"]))
    result = Plan(steps=steps, warnings=list(full.warnings), declared_anchors=set(full.declared_anchors))
    # Resolve dependencies from the retained registry and then from the new suffix.
    anchors = set(reduced["anchors"])
    manual = set(reduced["manual_links"])
    for s in steps:
        if s.kind == "pause":
            manual.update(s.bindings)
            continue
        for kind, key in TEMPLATE.findall(s.content):
            if kind == "url" and key not in anchors:
                result.issues.append(f"{s.key}: missing dependency {key}")
            if kind == "manual" and key not in manual:
                result.issues.append(f"{s.key}: missing manual dependency {key}")
        if s.anchor: anchors.add(s.anchor)
        if s.stage == "substantive" and s.resource: anchors.add(s.resource)
    result.issues.extend(footer_order_issues(merged, steps, reduced))
    if result.issues:
        raise PublicationError("Cannot safely restart: " + "; ".join(result.issues[:8]))
    if merged.get("settings", {}).get("pause_between_destinations"):
        result.steps = add_channel_boundaries(steps)
    return merged, result, reduced, removed_keys, removed_anchors, removed_posts, replacement_order


def reserve_forum_openings(document: dict[str, Any], steps: list[Step],
                           known_anchors: set[str], known_manual: set[str]) -> tuple[list[Step], list[Step]]:
    """Hoist opening messages required explicitly or by earlier resources.

    The original opening message (including any image) is the actual forum
    starter. No dummy messages, speculative URLs or subsequent edits. A
    resource which starts with an explicit manual pause is not eligible.
    Existing registered titles, fixed channels and shared threads are not
    reserved. An auto destination with forum creation configuration must be
    confirmed as an actual forum by the Discord preflight.
    """
    # compile_plan + select_plan may schedule the same full plan twice.
    # Keep the already computed reservation prefix, rather than treating the
    # next body as a second starter.
    already = [st for st in steps if st.reservation]
    if already:
        return already, [st for st in steps if not st.reservation]
    if not document.get("settings", {}).get("reserve_forum_posts"):
        return [], steps
    by_resource = {}
    destinations = document["destinations"]
    uses = {}
    for r in document.get("resources", []):
        uses.setdefault(r["destination"], set()).add(r["id"])
    if document.get("master_index"):
        uses.setdefault(document["master_index"]["destination"], set()).add("master_index")
    for i, st in enumerate(steps):
        by_resource.setdefault(st.resource, []).append((i, st))
    order = {r: i for i, r in enumerate(by_resource)}
    candidates = {}
    aliases = {}
    whole = document.get("settings", {}).get("finish_documents_as_you_go", True)
    for rid, seq in by_resource.items():
        i, st = seq[0]
        if st.kind != "send" or st.stage != "substantive" or not st.anchor or rid in known_anchors or st.anchor in known_anchors:
            continue
        d = destinations[st.destination]
        if d.get("thread_id") or not (d.get("type") == "forum" or
                d.get("type") == "auto" and ("create_thread" in d or d.get("forum_per_resource"))):
            continue
        if not d.get("forum_per_resource") and len(uses.get(st.destination, ())) != 1:
            continue
        candidates[rid] = (i, st)
        aliases[rid] = aliases[st.anchor] = rid
    required = set(document.get("settings", {}).get("reservation_required", []))
    # Explicit reservations apply only to selected, new substantive forum openers.
    # Known anchors and navigation-only runs must never create duplicate posts.
    for rid in required.intersection(by_resource):
        st = by_resource[rid][0][1]
        if (st.stage == "substantive" and rid not in known_anchors
                and st.anchor not in known_anchors and rid not in candidates):
            raise PublicationError(f"Required forum reservation {rid}: no eligible independent opening message")
    requested = required.intersection(candidates)
    priority = document.get("settings", {}).get("reservation_priority", [])
    if not isinstance(priority, list) or any(not isinstance(r, str) for r in priority) or len(priority) != len(set(priority)):
        raise PublicationError("settings.reservation_priority must be a list of unique resource IDs")
    priority_order = {rid: i for i, rid in enumerate(priority)}
    for i, st in enumerate(steps):
        if st.kind != "send":
            continue
        for kind, key in TEMPLATE.findall(st.content):
            rid = aliases.get(key) if kind == "url" and key not in known_anchors else None
            if rid is not None and rid != st.resource and (
                    order[st.resource] < order[rid] if whole else i < candidates[rid][0]):
                requested.add(rid)
    chosen = []
    committed = set()
    def collect(rid, path, pending):
        if rid in committed or rid in pending:
            return True
        if rid in path:
            return False
        st = candidates[rid][1]
        for kind, key in TEMPLATE.findall(st.content):
            if kind == "manual" and key not in known_manual:
                return False
            if kind == "url" and key not in known_anchors:
                if key not in aliases or not collect(aliases[key], path | {rid}, pending):
                    return False
        pending.append(rid)
        return True
    for rid in sorted(requested, key=lambda rid: (priority_order.get(rid, len(priority)), order[rid])):
        pending = []
        if collect(rid, set(), pending):
            chosen.extend(pending)
            committed.update(pending)
        elif rid in required:
            raise PublicationError(f"Required forum reservation {rid}: opening dependencies cannot be resolved before document bodies")
    reservations = [replace(candidates[rid][1], reservation=True) for rid in chosen]
    keys = {st.key for st in reservations}
    return reservations, [st for st in steps if st.key not in keys]


def dependency_order_steps(document: dict[str, Any], steps: list[Step],
                           known_anchors: set[str], known_manual: set[str]) -> list[Step]:
    """Stable topological schedule. Keep document/message order and prefer manifest order.

    A document is an atomic publishing group when finish_documents_as_you_go is true.
    Otherwise messages may interleave across independent documents, but not reorder
    messages within a document or interleave documents sharing a fixed destination.
    Known anchors are usable only when their owning message is not being replaced.
    """
    from collections import defaultdict
    import heapq
    if not steps:
        return []
    reservations, steps = reserve_forum_openings(document, steps, known_anchors, known_manual)
    known_anchors = set(known_anchors)
    # A reserved starter publishes both the resource and opening-section alias.
    # Its own text was checked by collect; no uncreated anchor is assumed.
    for st in reservations:
        for kind, key in TEMPLATE.findall(st.content):
            if (kind == "url" and key not in known_anchors or
                    kind == "manual" and key not in known_manual):
                raise PublicationError(f"Reservation {st.key}: missing dependency {key}")
        known_anchors.update((st.resource, st.anchor))
    by_resource = defaultdict(list)
    producers = {}
    manual_producers = {}
    for i, st in enumerate(steps):
        by_resource[st.resource].append(i)
        if st.kind == "send":
            if st.anchor: producers[st.anchor] = i
            if st.stage == "substantive": producers.setdefault(st.resource, i)
        elif st.kind == "pause":
            for key in st.bindings: manual_producers[key] = i
    whole = bool(document.get("settings", {}).get("finish_documents_as_you_go", True))
    unit = {i: (seq[0] if whole else i) for seq in by_resource.values() for i in seq}
    units = defaultdict(list)
    for i in range(len(steps)): units[unit[i]].append(i)
    deps = {u: set() for u in units}
    reasons = defaultdict(list)
    def edge(a, b, reason):
        if unit[a] != unit[b]:
            deps[unit[b]].add(unit[a]); reasons[unit[b]].append(reason)
        elif a >= b:
            raise PublicationError(f"Impossible forward reference within one document: {steps[b].key} needs {reason}. Move the target before the link; no messages sent.")
    for seq in by_resource.values():
        if not whole:
            for a,b in zip(seq,seq[1:]): edge(a,b,steps[a].key)
    for i, st in enumerate(steps):
        if st.kind != "send": continue
        for kind, key in TEMPLATE.findall(st.content):
            if kind not in ("url", "manual"): continue
            known = known_anchors if kind == "url" else known_manual
            prod = producers if kind == "url" else manual_producers
            if key in known: continue
            if key not in prod: raise PublicationError(f"{st.key}: missing dependency {kind}:{key}")
            edge(prod[key], i, key)
    # Whole-document units never interleave, so even documents in one fixed
    # channel can be ordered by dependencies. Step-level mode must not mix
    # content from separate documents in the same physical channel/thread.
    if not whole:
        groups = defaultdict(list)
        for rid, seq in by_resource.items():
            dk = steps[seq[0]].destination
            d = document["destinations"][dk]
            if d.get("type") in ("auto", "forum") and d.get("forum_per_resource") and not d.get("thread_id"):
                continue
            if d.get("type") == "forum" and not d.get("thread_id"):
                loc = ("created-post", dk)
            else:
                loc = ("physical-channel", str(d.get("thread_id") or d.get("channel_id") or d.get("forum_id")))
            groups[loc].append(seq)
        for group in groups.values():
            for a,b in zip(group,group[1:]): edge(a[-1], b[0], "shared channel message order")
    followers = defaultdict(list)
    for u, ds in deps.items():
        for d in ds: followers[d].append(u)
    ready = [u for u, ds in deps.items() if not ds]; heapq.heapify(ready)
    result = []
    while ready:
        u = heapq.heappop(ready); result.extend(steps[i] for i in units[u])
        for nxt in followers[u]:
            deps[nxt].discard(u)
            if not deps[nxt]: heapq.heappush(ready,nxt)
    if len(result) != len(steps):
        stuck = [f"{steps[u].resource}: {', '.join(dict.fromkeys(reasons[u]))}" for u,ds in deps.items() if ds]
        raise PublicationError("Cyclic or physically impossible publication dependencies: " + "; ".join(stuck[:6]) + ". Use channel links or rearrange sections; no messages were edited.")
    return reservations + result


def build_rebuild_continuation(document: dict[str, Any], previous: dict[str, Any],
                               registry: dict[str, Any], old_plan: Plan, point: str):
    """Select existing documents by ID/destination, follow incoming links and rebuild
    only that closure, independent of the original job or manifest ordering.

    The uploaded manifest is a patch for selected resources; unselected source is
    retained verbatim. Other independently published resources stay in the registry.
    """
    if str(document.get("guild_id")) != str(previous.get("guild_id")) or str(previous.get("guild_id")) != str(registry.get("guild_id")):
        raise PublicationError("Rebuild JSON belongs to a different guild")
    before = {r["id"]:r for r in previous["resources"]}
    proposed = {r["id"]:r for r in document["resources"]}
    if len(proposed) != len(document["resources"]) or len(before) != len(previous["resources"]):
        raise PublicationError("Duplicate resource ID")
    old_master = previous.get("master_index")
    destinations = previous["destinations"]
    rd = {r: v["destination"] for r,v in before.items()}
    if old_master: rd["master_index"] = old_master["destination"]
    point = point.strip()
    if not point: raise PublicationError("Choose a resource or destination")
    if point in rd: selected = {point}
    elif point.isdigit() and any(str(v.get("channel_id")) == point for v in registry["messages"].values()):
        selected = {v.get("resource") for v in registry["messages"].values() if str(v.get("channel_id")) == point}
    else:
        dests = selected_destinations(previous, point)
        selected = {rid for rid,d in rd.items() if d in dests}
    if not selected: raise PublicationError("No resources selected")
    # A normal fixed channel is a physical order constraint. Include all
    # registered documents in the same fixed location or shared forum thread.
    stored = registry["messages"]
    by_channel = {}
    for rec in stored.values(): by_channel.setdefault(str(rec["channel_id"]),set()).add(rec.get("resource"))
    owner = {k: stored.get(v.get("message_key"),{}).get("resource") for k,v in registry["anchors"].items()}
    # Map registered literal message and thread links as well as recorded tokens.
    old_urls = {}
    for a, rec in registry["anchors"].items():
        old_urls.setdefault((str(rec["channel_id"]),str(rec["message_id"])), a)
    message_owner = {(str(v["channel_id"]),str(v["message_id"])):v.get("resource") for v in stored.values()}
    old_threads = {str(v["thread_id"]) for v in registry["destinations"].values()}
    thread_owner = {c:next(iter(rs)) for c,rs in by_channel.items() if c in old_threads and len(rs)==1}
    jumps = re.compile(r"https://(?:(?:ptb|canary|www)\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)(?:/(\d+))?",re.I)
    def literal_owners(text):
        out = set()
        for guild,c,m in jumps.findall(text):
            if guild != str(registry["guild_id"]): continue
            a = old_urls.get((c,m))
            if a: out.add(owner.get(a))
            elif (c,m) in message_owner: out.add(message_owner[c,m])
            elif c in thread_owner: out.add(thread_owner[c])
        for c in re.findall(r"<#(\d+)>",text):
            if c in thread_owner: out.add(thread_owner[c])
        return out - {None}
    # Inspect the saved full source as well as authoritative references. Literal
    # links that cannot be remapped are stopped by the later live safety check.
    def sources(rid):
        r = before.get(rid) if rid != "master_index" else old_master
        return json.dumps(r,ensure_ascii=False) if r else ""
    def literal_source(rid):
        text = sources(rid)
        for kind,key in TEMPLATE.findall(text):
            if kind == "external": text += " " + previous.get("external_links",{}).get(key,"")
            elif kind == "manual": text += " " + registry.get("manual_links",{}).get(key,"")
        return text
    dependencies = {rid:literal_owners(literal_source(rid)) for rid in rd}
    manual_owners = manual_checkpoint_owners(previous)
    for rid in rd:
        dependencies[rid].update(manual_owners[k][0] for kind, k in TEMPLATE.findall(sources(rid))
                                 if kind == "manual" and k in manual_owners)
    for rec in stored.values():
        dependencies.setdefault(rec.get("resource"), set()).update(manual_owners[k][0]
            for k in rec.get("manual_references", []) if k in manual_owners)
    for rec in stored.values():
        dependencies.setdefault(rec.get("resource"),set()).update(owner.get(a) for a in rec.get("references",[]))
    # Fixed point: physical co-location, then incoming reference closure.
    while True:
        enlarged = set(selected)
        for rs in by_channel.values():
            if rs & selected: enlarged.update(rs)
        enlarged.update(rid for rid,ds in dependencies.items() if ds & selected)
        if enlarged == selected: break
        selected = enlarged
    if not selected <= set(rd):
        raise PublicationError("Dependent documents are outside this saved manifest: " + ", ".join(sorted(map(str,selected-set(rd)))) + ". Select a saved job containing those resources; no records changed.")
    merged = copy.deepcopy(previous)
    # Preserve all unaffected definitions, assets, and links. Alias changes in
    # retained source are unsafe because they would disagree with posted content.
    for name in ("assets","external_links"):
        table = merged.setdefault(name,{})
        for k,v in document.get(name,{}).items():
            if k in table and table[k] != v and any(f"{{{{{'asset' if name=='assets' else 'external'}:{k}}}}}" in sources(rid) for rid in rd if rid not in selected):
                raise PublicationError(f"Alias {k} is used by retained content; use a new alias for the replacement")
            table[k] = v
    for idx, r in enumerate(merged["resources"]):
        rid = r["id"]
        if rid not in selected: continue
        replacement = proposed.get(rid,r)
        if replacement["destination"] != r["destination"]:
            raise PublicationError(f"Moving an existing resource is not a rebuild: {rid}")
        merged["resources"][idx] = copy.deepcopy(replacement)
        key = r["destination"]
        old = destinations[key]; new = document.get("destinations",{}).get(key,old)
        if any(old.get(k)!=new.get(k) for k in ("type","channel_id","forum_id","thread_id","forum_per_resource")):
            raise PublicationError(f"Destination {key} changed physical location")
        # Keep known tags unless explicitly supplied.
        merged["destinations"][key] = copy.deepcopy(new)
        tags = old.get("create_thread",{}).get("tag_ids",[])
        if tags and not new.get("create_thread",{}).get("tag_ids"):
            merged["destinations"][key].setdefault("create_thread",{})["tag_ids"]=copy.deepcopy(tags)
    if "master_index" in selected and document.get("master_index"):
        if document["master_index"]["destination"] != old_master["destination"]:
            raise PublicationError("Master destination changed")
        merged["master_index"]=copy.deepcopy(document["master_index"])
    for key in document.get("manual_links", []):
        if key not in merged.setdefault("manual_links", []):
            merged["manual_links"].append(key)
    merged.setdefault("settings", {})["dependency_order"] = True
    merged["settings"].setdefault("finish_documents_as_you_go", True)
    # These job-level settings affect scheduling, not the content of retained
    # messages. A revision may choose interleaved sections or different pacing.
    for setting in ("finish_documents_as_you_go", "pause_between_destinations", "message_delay_seconds", "reserve_forum_posts", "reservation_priority", "reservation_required"):
        if setting in document.get("settings", {}):
            merged["settings"][setting] = document["settings"][setting]
    # The uploaded order is a preference, not a prerequisite. Reorder only
    # the selected resource slots, with omitted dependent sources following.
    wanted = [r["id"] for r in document["resources"] if r["id"] in selected]
    wanted += [r["id"] for r in merged["resources"] if r["id"] in selected and r["id"] not in wanted]
    replacement_by_id = {r["id"]:r for r in merged["resources"]}
    it = iter(wanted)
    merged["resources"] = [replacement_by_id[next(it)] if r["id"] in selected else r for r in merged["resources"]]
    reduced = copy.deepcopy(registry)
    keys = {k for k,v in stored.items() if v.get("resource") in selected}
    anchors = {k for k,v in registry["anchors"].items() if v.get("message_key") in keys}
    for k in keys: del reduced["messages"][k]
    for a in anchors: del reduced["anchors"][a]
    channels = {str(stored[k]["channel_id"]) for k in keys}
    posts = {}
    for k,v in registry["destinations"].items():
        if str(v.get("thread_id")) in channels:
            posts[k] = copy.deepcopy(v); del reduced["destinations"][k]
    old_full = compile_plan(previous, known_anchors=set(registry["anchors"]),
                            known_manual=set(registry["manual_links"]), verify_links=False)
    if old_full.issues:
        raise PublicationError("Original manifest no longer compiles: " + "; ".join(old_full.issues[:8]))
    invalidate_restart_bindings(previous, merged, selected, registry, reduced, old_full.steps)
    full = compile_plan(merged, known_anchors=set(reduced["anchors"]), known_manual=set(reduced["manual_links"]),verify_links=False)
    if full.issues: raise PublicationError("Rebuild manifest invalid: " + "; ".join(full.issues[:8]))
    steps = [s for s in full.steps if s.resource in selected]
    if not steps: raise PublicationError("No replacement steps")
    # Block stale literal links instead of silently preserving a retired post URL.
    # Stable {{url:...}} tokens are resolved to the newly created message IDs.
    for st in steps:
        raw = st.content
        for kind,key in TEMPLATE.findall(st.content):
            if kind == "external": raw += " " + merged.get("external_links",{}).get(key,"")
            elif kind == "manual": raw += " " + reduced.get("manual_links",{}).get(key,"")
        if literal_owners(raw) & selected:
            raise PublicationError(f"{st.key}: literal link points to a post being rebuilt; replace it with a stable {{{{url:resource.section}}}} token")
    steps = dependency_order_steps(merged, steps, set(reduced["anchors"]), set(reduced["manual_links"]))
    result = Plan(steps=steps,warnings=list(full.warnings),declared_anchors=set(full.declared_anchors))
    if merged["settings"].get("pause_between_destinations"):
        result.steps = add_channel_boundaries(steps)
    result.issues.extend(footer_order_issues(merged,result.steps,reduced))
    if result.issues: raise PublicationError("Unsafe rebuild: " + "; ".join(result.issues[:8]))
    replacement_order = list(dict.fromkeys(st.resource for st in steps if not st.reservation))
    replacement_order += [st.resource for st in steps if st.reservation and st.resource not in replacement_order]
    return merged,result,reduced,keys,anchors,posts,replacement_order
