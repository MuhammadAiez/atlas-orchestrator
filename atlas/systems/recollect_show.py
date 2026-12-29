"""Made-up chats of one person, in the files that ChatGPT, Claude and DeepSeek
give out, to try ``recollect`` on."""

from __future__ import annotations

import io
import json
import random
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

#: Whom Ada asked, when, what the chat is called, and what was said: by her
#: first, and then in turn.
CHATS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("chatgpt", "2026-01-11", "Sourdough starter not rising", (
        "My sourdough starter has not risen for three days. The kitchen is "
        "about 17 degrees. I feed it with rye flour.",
        "At 17 degrees it is slow. Put it somewhere at 24 to 26 degrees, such "
        "as the oven with only the light on, and feed it twice a day.",
        "The oven light worked, it doubled in six hours. I will keep the "
        "ratio at 1:2:2 from now on.")),
    ("chatgpt", "2026-01-25", "Baking schedule for a weekend loaf", (
        "Plan a sourdough loaf for me. I am home from Friday evening to "
        "Sunday noon, and I like a dark crust.",
        "Friday 20:00 mix the levain, Saturday 9:00 make the dough, 15:00 "
        "shape it, overnight in the fridge, Sunday 9:00 bake at 250 degrees "
        "in a closed pot.")),
    ("claude", "2026-02-08", "Learning Norwegian before the summer", (
        "I want to speak some Norwegian by July. I have half an hour a day "
        "and I learn best by listening.",
        "Use twenty minutes for a slow news podcast and ten for repeating "
        "sentences aloud. After six weeks add a conversation partner.",
        "Ingrid from work will talk with me on Thursdays.")),
    ("deepseek", "2026-02-21", "Leaving the job at the harbour", (
        "I am thinking of leaving my job at the harbour office. I promised "
        "myself never to work past six again, and it is every week now.",
        "Write down how many evenings it was in the last two months, and talk "
        "to your manager with that number before you decide.",
        "It was eleven evenings. I will speak to Leif on Monday.")),
    ("claude", "2026-03-15", "Lofoten itinerary", (
        "We go to Lofoten from 4 to 12 July, two adults and my mother, who "
        "cannot walk far. No tent.",
        "Stay in Svolvaer and in Reine, with a ferry from Bodo. For your "
        "mother: the harbour in Henningsvaer, the Viking museum in Borg, and "
        "the beach at Ramberg, which has parking next to it.",
        "Booked the red cabin in Reine for four nights, 8 to 12 July.")),
    ("chatgpt", "2026-03-29", "Tomatoes on a windy balcony", (
        "Which tomatoes grow on a windy balcony that faces west?",
        "Low bush sorts such as Balkonstar or Tumbler. Put the pots together "
        "and tie the plants early.",
        "I took six Tumbler plants.")),
    ("deepseek", "2026-04-18", "Script to rename holiday photos", (
        "Write a Python script that names photos by the date they were taken. "
        "My cloud key is {key}, use it for the upload.",
        "Here is a script that reads DateTimeOriginal with Pillow and renames "
        "each file. Do not put the key into the script: read it from the "
        "environment.",
        "It works, 2,300 photos are renamed.")),
    ("claude", "2026-05-10", "Letter to the landlord about the damp wall", (
        "The bedroom wall is damp again, behind the wardrobe. The landlord "
        "said in January he would have it dried.",
        "Name the date of his promise, add photographs, and set a date two "
        "weeks from now by which the work has to begin.",
        "Sent on 11 May. He has until 25 May.")),
    ("chatgpt", "2026-06-06", "Gift for Ingrid", (
        "Ingrid turns forty. She reads a lot, likes the sea and has "
        "everything. About 60 euros.",
        "A sailing chart of a place that she loves, framed, or a year of "
        "books that a small shop picks for her.",
        "The chart of Hardanger it is.")),
    ("claude", "2026-08-02", "Starting at the ferry company", (
        "I begin at the ferry company on 1 September. What should I ask in "
        "the first week?",
        "Ask what a good first three months look like, who decides what, and "
        "what your predecessor would have changed.")),
    ("deepseek", "2026-09-19", "Knee pain after running", (
        "My left knee hurts on the outside after about five kilometres. It "
        "began when I changed my shoes.",
        "Pain on the outside that comes with distance is often the band on "
        "the side of the thigh. Rest a week, go back to the old shoes, and "
        "see a physiotherapist if it stays.",
        "The old shoes fixed it.")),
    ("chatgpt", "2026-10-24", "Winter tyres and the old car", (
        "Is it worth buying winter tyres for a car that I will sell in "
        "spring?",
        "Yes: where you live they are required, and a set on rims sells with "
        "the car.",)),
)
#: Asked again another way, so the first answer lies on a branch.
ANSWERED_BEFORE = "Any bush tomato will do."


def _day(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(hour=10, minute=30,
                                               tzinfo=timezone.utc)


def _chatgpt(n: int, day: str, title: str, said: list[str]) -> dict[str, Any]:
    start = _day(day).timestamp()
    nodes: dict[str, Any] = {"root": {"id": "root", "message": None,
                                      "parent": None, "children": ["h"]}}
    nodes["h"] = {"id": "h", "parent": "root", "children": ["m0"],
                  "message": {"author": {"role": "system"}, "weight": 0,
                              "create_time": None, "recipient": "all",
                              "metadata": {
                                  "is_visually_hidden_from_conversation":
                                  True}, "content": {
                                      "content_type": "text", "parts": [""]}}}
    for k, text in enumerate(said):
        nodes[f"m{k}"] = {
            "id": f"m{k}", "parent": f"m{k - 1}" if k else "h",
            "children": [f"m{k + 1}"] if k + 1 < len(said) else [],
            "message": {"id": f"m{k}", "weight": 1, "recipient": "all",
                        "author": {"role": "assistant" if k % 2 else "user"},
                        "create_time": start + 60 * k, "metadata": {},
                        "content": {"content_type": "text",
                                    "parts": [text]}}}
    if title.startswith("Tomatoes"):
        nodes["b"] = json.loads(json.dumps(nodes["m1"]))
        nodes["b"].update(id="b", children=[])
        nodes["b"]["message"]["content"]["parts"] = [ANSWERED_BEFORE]
        nodes["m0"]["children"].append("b")
    return {"title": title, "create_time": start, "update_time": start + 600,
            "mapping": nodes, "current_node": f"m{len(said) - 1}",
            "conversation_id": f"chat-{n:04}"}


def _claude(n: int, day: str, title: str, said: list[str]) -> dict[str, Any]:
    def at(k: int) -> str:
        return (_day(day) + timedelta(minutes=k)).isoformat().replace(
            "+00:00", ".123456Z")
    return {"uuid": f"0000-{n:04}", "name": title, "created_at": at(0),
            "updated_at": at(len(said)), "account": {"uuid": "0"},
            "chat_messages": [{
                "uuid": f"{n}-{k}", "text": text, "sender":
                "assistant" if k % 2 else "human", "created_at": at(k),
                "content": [{"type": "text", "text": text}],
                "attachments": [], "files": []}
                for k, text in enumerate(said)]}


def _deepseek(n: int, day: str, title: str, said: list[str],
              ) -> dict[str, Any]:
    return {"id": f"ds-{n}", "title": title, "current_message_id": len(said),
            "inserted_at": _day(day).isoformat(), "messages": [{
                "id": k + 1, "parent_id": k or None, "status": "FINISHED",
                "role": "ASSISTANT" if k % 2 else "USER",
                "inserted_at": (_day(day) + timedelta(minutes=k)).isoformat(),
                "fragments": ([{"type": "THINK", "content": "Let me think.",
                                "elapsed_secs": 2.0}] if k % 2 else []) + [{
                    "type": "RESPONSE" if k % 2 else "REQUEST",
                    "content": text}]} for k, text in enumerate(said)]}


def exports(seed: int = 1) -> dict[str, dict[str, Any]]:
    """The files in each of the three archives."""
    key = "sk-" + "".join(random.Random(seed).choices(
        "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789", k=40))
    made: dict[str, list[dict[str, Any]]] = {
        "chatgpt": [], "claude": [], "deepseek": []}
    for n, (source, day, title, said) in enumerate(CHATS):
        texts = [t.replace("{key}", key) for t in said]
        made[source].append({"chatgpt": _chatgpt, "claude": _claude,
                             "deepseek": _deepseek}[source](n, day, title,
                                                            texts))
    return {
        "chatgpt-export.zip": {"conversations-000.json": made["chatgpt"][:3],
                               "conversations-001.json": made["chatgpt"][3:],
                               "user.json": {"id": "user-1"}},
        "claude-export.zip": {"conversations.json": made["claude"],
                              "users.json": []},
        "deepseek-export.zip": {
            "manifest.json": {"export_format_version": 3},
            "chat_session_index.json": [{
                "id": c["id"], "inserted_at": c["inserted_at"],
                "updated_at": c["inserted_at"]} for c in made["deepseek"]],
            **{f"chat_sessions/{c['id']}.json": c
               for c in made["deepseek"]}}}


def archive(files: dict[str, Any]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
        for name, content in files.items():
            made.writestr(zipfile.ZipInfo(name, (2026, 11, 1, 12, 0, 0)),
                          json.dumps(content))
    return out.getvalue()


def write_sample(folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    found = []
    for name, files in exports().items():
        path = folder / name
        path.write_bytes(archive(files))
        found.append(path)
    return found
