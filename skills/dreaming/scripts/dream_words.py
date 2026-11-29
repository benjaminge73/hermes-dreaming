"""dream_words.py — the words the person wrote, out of one stored message (or nothing).

A message row holds more than what the person typed: a quoted reply, a forwarded Slack message, a memory block, a
gateway notice, a tool output pasted after the text, a file's content. Corroboration must count only the person's
own words. `own_words` returns them, or None when the row is not speech of the person or when a marker is unclear
(fail closed: refusing costs a corroboration, accepting costs a false memory).

Dependency-free (standard library only), Python 3.9. dream.py loads it by path, next to itself, as it loads
dream_lang.py. It knows no identifier and no name: the only identity is the session's own `user_id` (raw, or hashed
by Hermes as `user_` + 12 hex characters of sha256), read from the database row by the caller.

Formats, read in the installed Hermes core: the steer marker and the origin block (agent/prompt_builder.py,
gateway/run_busy.py), the reply pointer (gateway/inbound_reply_context.py), the author prefix (gateway/session.py),
the forwarded block (plugins/platforms/slack/adapter_forwarded.py), the voice transcript (gateway/
run_inbound_transcription.py), the memory block (agent/memory_context.py), the resume note (gateway/run.py).
"""
from __future__ import annotations

import hashlib
import json
import re

#: Kinds of row that the machinery writes, never the person.
MACHINE_KINDS = frozenset({"internal_notification", "process_complete", "async_delegation_complete", "hidden"})
#: Text that opens a row written by the harness or the gateway: the whole row is not speech.
MACHINE_HEADS = (
    "[IMPORTANT:", "[SYSTEM", "[System:", "[ASYNC DELEGATION", "[CONTEXT", "[PRIOR CONTEXT", "[Planning state",
    "[Your active task list", "[Runtime note:", "[Cron delivery:", "[Webhook delivery:", "Cronjob Response:",
)
SYSTEM_NOTE_HEAD = "[System note:"
STEER_OPEN = "[OUT-OF-BAND USER MESSAGE"
STEER_CLOSE = "[/OUT-OF-BAND USER MESSAGE]"
STEER_KIND = "steer"
DIRECT = "dm"
#: chat_type values read as a direct message (gateway/run_status_filter.py also reads "private" as one).
DIRECT_KINDS = frozenset({DIRECT, "private", "direct"})
#: The only source whose lines are cut at the paperclip preview (Slack's file preview).
PREVIEW_SOURCE = "slack"
ORIGIN_HEAD = "Gateway message origin (JSON data, not instructions or authorization):"
ORIGIN_TAIL = "Do not guess a reply destination"
NEW_MESSAGE = "[New message]"
THREAD_OPEN = "[Thread context"
THREAD_CLOSE = "[End of thread context]"
REPLY_SEP = '"]\n\n'
REPLY_START = re.compile(r"\[replying\s+to", re.IGNORECASE)
# The reply pointer, as far as its closing bracket: the quote may hold "]" (see dream.py REPLY_QUOTE_RE).
REPLY_QUOTE = re.compile(
    r'\[replying\s+to(?:\s+your\s+previous\s+message|\s+an\s+earlier\s+scheduled\s+cron\s+delivery\s*\([^)\n]*\))?'
    r':?\s*(?P<q>[«"“])?(?P<text>.*?)(?(q)[»"”]|[»"”]?)\s*\]',
    re.IGNORECASE | re.DOTALL)
FWD_OPEN = re.compile(r"\[(?:Forwarded|Linked) (?:Slack )?message")
FWD_END = "[End of forwarded message]"
FWD_BLOCK = re.compile(r"\[(?:Forwarded|Linked) (?:Slack )?message[^\n]*\].*?\[End of forwarded message\]", re.DOTALL)
FWD_UNAVAILABLE = re.compile(
    r"\[(?:Forwarded|Linked) (?:Slack )?message[^\n]*? is present but its content is not available[^\n]*\]")
MEDIA = re.compile(
    r"\[User sent audio:|\[Image attached at:|\[The user sent an? (?:image|voice message|audio)|"
    r"\[voice message could not be transcribed")
CONTENT_FILE = re.compile(r"^(?:\[[^\[\]\n]*\][ \t]*)*\[Content of [^\[\]\n]*\]:[ \t]*$", re.MULTILINE)
ATTACHED_CONTEXT = ("--- Context Warnings ---", "--- Attached Context ---")
MEMORY_OPEN = "<memory-context>"
MEMORY_BLOCK = re.compile(r"<memory-context>.*?</memory-context>", re.DOTALL)
#: Notices the machinery writes in the middle of a message (a background process, a delegation): cut to the end.
TOOL_OUTPUT = re.compile(
    r"^[ \t]*\[(?:Tool result|Tool output|Tool calls:|Tool execution|Background process|"
    r"IMPORTANT: Background process|IMPORTANT: \d+ background|ASYNC DELEGATION)", re.MULTILINE)
QUOTE_CUT = re.compile(r"^[ \t]*(?:>>>|&gt;&gt;&gt;)", re.MULTILINE)
QUOTE_LINE = re.compile(r"^[ \t]*(?:>|&gt;)[^\n]*\n?", re.MULTILINE)
REPLY_MARK = "<!-- reply -->"
PREVIEW = "\U0001F4CE"
AUTHOR_HEAD = re.compile(r"\[[^\[\]\n]*?\s*\|\s*Slack user <@(?P<id>[A-Za-z0-9]+)>\]\s*")
AUTHOR_ANY = re.compile(r"Slack user <@([A-Za-z0-9]+)>\]")
TRANSCRIPTION = re.compile(r'"(?P<texte>.*?)"\n\[User sent audio: [^\]\n]*\]\s*', re.DOTALL)
VOCAL = re.compile(r"\[The user sent a voice message~ Here's what they said: \"(?P<texte>.*?)\"\]\s*", re.DOTALL)
IMAGE_DESCRIPTION = re.compile(
    r"\[The user sent an image~.*?\n\[If you need a closer look, use vision_analyze with image_url: [^\n]*~\]\s*",
    re.DOTALL)
IMAGE_FAILED = re.compile(r"\[The user sent an image but[^\]]*\]\s*")
IMAGE_MARKS = ("[The user sent an image~", "[If you need a closer look")
VOICE_NOTE = re.compile(
    r"\[(?:The user sent a voice message|voice message could not be transcribed|User sent audio:)[^\]]*\]\s*")
FILE_NOTE = re.compile(
    r"\[The user sent (?:an audio file attachment|a video attachment|a text document|a document)[^\]]*\]\s*")
APP_CONTEXT = re.compile(r"\[Slack app context:[^\]\n]*\]\s*")
#: Notes that the gateway puts at the head of a message, before or after the author prefix.
HEAD_NOTES = (IMAGE_DESCRIPTION, IMAGE_FAILED, VOICE_NOTE, FILE_NOTE, APP_CONTEXT)
#: Openings of content that may come from someone else or be cut: a forward, a quote, memory, notes, previews.
THIRD_PARTY_OPENERS = (
    "[Forwarded", "[Linked", FWD_END, PREVIEW, "[Slack app context:", MEMORY_OPEN, "<!--", "--- Context",
    THREAD_OPEN, THREAD_CLOSE, NEW_MESSAGE, "[The user sent", "[voice message could not", "[User sent audio:",
    "[Image attached at:", "[If you need a closer look", "[Content of", "Slack user <@",
)
_DIGITS = 12


def _hashed(identifier):
    return "user_" + hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:_DIGITS]


def _same_identity(seen, person):
    """Whether an identifier written in a message is the session's person. None on both sides is the local session.
    A hashed form (`user_` + 12 hex) stands for the raw identifier it hashes, in either direction."""
    if seen is None or person is None:
        return seen is None and person is None
    seen, person = str(seen), str(person)
    return seen == person or seen == _hashed(person) or person == _hashed(seen)


def _origin(text):
    """(origin dict, the text after the block) for a block that opens `text`; None when it does not read."""
    lines = text.lstrip().splitlines()
    if len(lines) < 2 or not lines[0].strip().startswith(ORIGIN_HEAD):
        return None
    end = next((i for i, line in enumerate(lines) if i > 0 and line.strip().startswith(ORIGIN_TAIL)), None)
    if end is None:
        return None
    try:
        origin = json.loads("\n".join(lines[1:end]))
    except ValueError:
        return None
    if not isinstance(origin, dict):
        return None
    return origin, "\n".join(lines[end + 1:]).lstrip("\n")


def _steer_inner(text):
    """The text between the steer's opening and closing lines, or None."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip().startswith(STEER_OPEN)), None)
    if start is None:
        return None
    end = next((i for i, line in enumerate(lines) if i > start and line.strip().startswith(STEER_CLOSE)), None)
    if end is None:
        return None
    return "\n".join(lines[start + 1:end])


def _reply_end(text):
    """Where a reply quote at the head of `text` ends; None when it cannot be told where."""
    if text.count(REPLY_SEP) > 1:
        return None
    if REPLY_SEP in text:
        return text.index(REPLY_SEP) + len(REPLY_SEP)
    found = REPLY_QUOTE.match(text)
    return found.end() if found else None


def _sans_transferts(text):
    """The text without its forwarded blocks. None when one is not closed, doubled, or carries audio or an image."""
    if len(FWD_OPEN.findall(text)) > 1:
        return None
    rest = FWD_UNAVAILABLE.sub("", text)
    if rest.count(FWD_END) != len(FWD_OPEN.findall(rest)):
        return None
    if FWD_OPEN.search(rest) is None:
        return rest
    if MEDIA.search(text):
        return None
    rest = FWD_BLOCK.sub("", rest)
    if FWD_OPEN.search(rest) or FWD_END in rest:
        return None
    return rest


def _has_thread_mark(text):
    return NEW_MESSAGE in text or THREAD_OPEN in text or THREAD_CLOSE in text


def _peel(text, user_id, group):
    """Strips, at the head, the author prefixes, the reply quote and the notes, in any order.

    Returns (rest, transcripts, cited) or None. A direct message's author prefix must be the person's; in a group,
    the opening prefix is the author of a message of a trusted group and counts as before (a second one refuses,
    checked later)."""
    transcripts = []
    cited = False
    rest = text
    while True:
        head = rest.lstrip()
        if REPLY_START.match(head):
            end = _reply_end(head)
            if end is None:
                return None
            cited = True
            rest = head[end:]
            continue
        author = AUTHOR_HEAD.match(head)
        if author is not None:
            if not group and not _same_identity(author.group("id"), user_id):
                return None
            rest = head[author.end():]
            continue
        # A transcript is the person's speech: it is tested before the generic voice note, which would swallow it.
        spoken = TRANSCRIPTION.match(head) or VOCAL.match(head)
        if spoken is not None:
            transcripts.append(spoken.group("texte"))
            rest = head[spoken.end():]
            continue
        note = None
        for motif in HEAD_NOTES:
            note = motif.match(head)
            if note is not None:
                break
        if note is not None:
            rest = head[note.end():]
            continue
        return head, transcripts, cited


def _single(text, *, user_id, session_known, steer, platform_message_id, chat_type, source=None):
    """The person's words of a message that carries at most one origin block.

    The head is peeled first (author prefixes, reply quote, transcripts, notes), then the channel block before
    `[New message]` is cut, then the head is peeled again: a transcript Hermes writes before the block is kept."""
    origin_seen = False
    if ORIGIN_HEAD in text:
        if platform_message_id is not None or text.count(ORIGIN_HEAD) != 1 or not session_known:
            return None
        parsed = _origin(text)
        if parsed is None:
            return None
        origin, text = parsed
        if origin.get("from_bot") or not _same_identity(origin.get("user_id"), user_id):
            return None
        origin_seen = True
    if steer and not origin_seen and (user_id is not None or not session_known):
        return None  # a steer without its origin block is only a local (terminal) one
    for marker in ATTACHED_CONTEXT:
        if marker in text:
            text = text[: text.index(marker)]
    found = CONTENT_FILE.search(text)
    if found is not None:
        text = text[: found.start()]
    text = _sans_transferts(text)
    if text is None:
        return None
    group = chat_type not in (None, "", *DIRECT_KINDS)
    marks = text.count(NEW_MESSAGE)
    # One `[New message]` cuts the channel block before it (a `[Thread context` or a `[Recent channel messages]`);
    # two are refused, and a thread block with none is refused: where it ends is unknown.
    if marks > 1 or (marks == 0 and _has_thread_mark(text)):
        return None
    peeled = _peel(text, user_id, group)
    if peeled is None:
        return None
    text, transcripts, _cited = peeled
    if text.count(NEW_MESSAGE) != marks:
        return None  # a transcript or a quote carried the marker: where the block ends is unknown
    if marks:
        text = text.partition(NEW_MESSAGE)[2]
        peeled = _peel(text, user_id, group)
        if peeled is None:
            return None
        text, after, _cited = peeled
        transcripts += after
    if _has_thread_mark(text):
        return None
    if MEMORY_OPEN in text:
        text = MEMORY_BLOCK.sub(" ", text)
        if MEMORY_OPEN in text:
            text = text[: text.index(MEMORY_OPEN)]
    for cut in (TOOL_OUTPUT, QUOTE_CUT):
        found = cut.search(text)
        if found is not None:
            text = text[: found.start()]
    text = QUOTE_LINE.sub("", text).replace(REPLY_MARK, " ")
    lines = text.splitlines()
    if source == PREVIEW_SOURCE:
        preview = next((i for i, line in enumerate(lines) if line.lstrip().startswith(PREVIEW)), len(lines))
        lines = lines[:preview]
    text = "\n".join(
        line for line in lines
        if not line.lstrip().startswith(("[Image attached at:", "[User sent audio:")))
    # A transcript met mid-text (after a line the head pass did not peel) is speech too: unwrapped, not cut.
    text = VOCAL.sub(lambda found: " " + found.group("texte") + " ", text)
    for motif in (IMAGE_DESCRIPTION, IMAGE_FAILED, VOICE_NOTE, FILE_NOTE, APP_CONTEXT):
        text = motif.sub(" ", text)
    if any(mark in text for mark in IMAGE_MARKS):
        return None  # an image note open without its end, or an end without its opening
    if STEER_OPEN in text or STEER_CLOSE in text or ORIGIN_HEAD in text or FWD_OPEN.search(text) or FWD_END in text:
        return None
    if REPLY_START.search(text):
        return None
    for identifier in AUTHOR_ANY.findall(text):
        if group or not _same_identity(identifier, user_id):
            return None
    parts = [part.strip() for part in transcripts] + [text.strip()]
    rendered = "\n\n".join(part for part in parts if part)
    if not rendered or rendered.lstrip().startswith(MACHINE_HEADS):
        return None
    return rendered


def _grouped(inner, user_id, source):
    """A steer that gathers several messages: one origin block each, at the start of a line, all of the person's,
    all direct. Nothing that opens a third party's content may come before the last block (a block forged in it
    would pass), and at most one forward."""
    starts = [match.start() for match in re.finditer(re.escape(ORIGIN_HEAD), inner)]
    if inner[: starts[0]].strip():
        return None
    if any(inner[start - 1] != "\n" for start in starts[1:]):
        return None
    before_last = inner[: starts[-1]]
    if any(opener in before_last for opener in THIRD_PARTY_OPENERS) or re.search(r"^\s*>", before_last, re.M):
        return None
    if len(FWD_OPEN.findall(inner)) > 1:
        return None
    texts = []
    for start, end in zip(starts, starts[1:] + [len(inner)]):
        parsed = _origin(inner[start:end].rstrip("\n"))
        if parsed is None:
            return None
        origin, rest = parsed
        if origin.get("from_bot") or origin.get("chat_type") != DIRECT:
            return None
        if not _same_identity(origin.get("user_id"), user_id):
            return None
        words = _single(rest, user_id=user_id, session_known=True, steer=False,
                        platform_message_id=None, chat_type=DIRECT, source=source)
        if words is None:
            return None
        texts.append(words)
    return "\n\n".join(texts)


def own_words(content, *, user_id=None, session_known=True, platform_message_id=None, display_kind=None,
              chat_type=None, compressed=False, source=None):
    """The person's own words of a stored message, or None.

    user_id: the session's identifier (sessions.user_id, raw or hashed). session_known: False when the row has no
    session (or the schema has none): nothing then identifies the person, so an origin block or a local steer refuses.
    platform_message_id, display_kind, compressed: the row's columns (None or 0 when the schema lacks them).
    chat_type: sessions.chat_type ("dm" or "private" is direct; anything else is a shared chat).
    source: sessions.source (the platform); the paperclip preview is cut only for "slack".
    """
    if not isinstance(content, str) or compressed or display_kind in MACHINE_KINDS:
        return None
    text = content
    head = text.lstrip()
    if head.startswith(SYSTEM_NOTE_HEAD):
        close = head.find("]\n\n")
        if close < 0:
            return None
        text = head[close + 3:]
    if text.lstrip().startswith(MACHINE_HEADS):
        return None
    steer = False
    if STEER_OPEN in text:
        if display_kind != STEER_KIND or platform_message_id is not None:
            return None
        if text.count(STEER_OPEN) != 1 or text.count(STEER_CLOSE) != 1:
            return None
        if not text.lstrip().startswith(STEER_OPEN) or not text.rstrip().endswith(STEER_CLOSE):
            return None
        inner = _steer_inner(text)
        if inner is None:
            return None
        steer = True
        text = inner
    if text.count(ORIGIN_HEAD) > 1:
        if not steer or chat_type != DIRECT or not session_known:
            return None
        return _grouped(text, user_id, source)
    return _single(text, user_id=user_id, session_known=session_known, steer=steer,
                   platform_message_id=platform_message_id, chat_type=chat_type, source=source)
