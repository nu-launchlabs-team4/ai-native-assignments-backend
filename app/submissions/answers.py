"""What an answer looks like for each answer type, and when it counts as answered.

Every answer is stored as one string per question. Most types are plain text. A link
answer is a JSON object of label to URL: {"Deployed app": "https://…"}. A file answer is a
JSON list of the files the student uploaded: [{"path": …, "name": …, "caption": …}]. A graph
answer is a directed graph: {"nodes": [{"id", "label"}], "edges": [{"from", "to", "label"}]}.
A code project answer is its files: {"jsontree/JsonNode.java": "…", …}.
"""

import json
import re
import uuid
from urllib.parse import urlsplit

from fastapi import HTTPException

from app.assignments.models import Question
from app.assignments.schemas import PROJECT_PATH_PATTERN
from app.core.constants import (
    MAX_FILE_CAPTION_CHARS,
    MAX_FILE_NAME_CHARS,
    MAX_FILES_PER_ANSWER,
    MAX_GRAPH_EDGE_LABEL_CHARS,
    MAX_GRAPH_EDGES,
    MAX_GRAPH_NODE_LABEL_CHARS,
    MAX_GRAPH_NODES,
    MAX_PROJECT_CHARS_FOR_AI,
    MAX_PROJECT_FILE_CHARS_FOR_AI,
    MAX_PROJECT_FILES,
    MAX_PROJECT_PATH_CHARS,
    MAX_URL_CHARS,
    AnswerType,
)

# A literal, because Starlette is renaming its 422 constant.
HTTP_UNPROCESSABLE = 422
NOT_LINKS = "A link answer must be an object of link label to URL"
UNKNOWN_LINK = "A link answer has a label that the question doesn't ask for"
BAD_URL = "Each link must be a full https:// address, such as https://my-app.vercel.app"
NOT_FILES = "A file answer must be a list of uploaded files, each with a path, name and caption"
TOO_MANY_FILES = f"Attach at most {MAX_FILES_PER_ANSWER} files to one question"
NOT_YOUR_FILE = "A file answer lists a file that wasn't uploaded to this question"
NOT_A_GRAPH = "A graph answer must have a list of nodes and a list of arrows"
BAD_NODE = f"Each node needs a name of 1 to {MAX_GRAPH_NODE_LABEL_CHARS} characters"
DUPLICATE_NODE = "Each node needs a different name"
TOO_BIG_GRAPH = f"A graph can have at most {MAX_GRAPH_NODES} nodes and {MAX_GRAPH_EDGES} arrows"
BAD_EDGE = "Each arrow must join two different nodes of the graph"
DUPLICATE_EDGE = "The graph has the same arrow twice"
BAD_EDGE_LABEL = f"An arrow's label can be at most {MAX_GRAPH_EDGE_LABEL_CHARS} characters"
NOT_A_PROJECT = "A code project answer must be an object of file path to its code"
TOO_MANY_PROJECT_FILES = f"A code project can have at most {MAX_PROJECT_FILES} files"
BAD_PROJECT_PATH = (
    "File paths use letters, digits, - and _, with / between folders, such as src/Main.java"
)
_PROJECT_PATH = re.compile(PROJECT_PATH_PATTERN)


def parse_links(content: str) -> dict[str, str]:
    """The links in a link answer, by label. An empty or unreadable answer has none."""
    try:
        data = json.loads(content) if content.strip() else {}
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(label): str(url) for label, url in data.items() if isinstance(url, str)}


def is_valid_url(url: str) -> bool:
    """An https address with a host, no spaces, and not too long."""
    if len(url) > MAX_URL_CHARS or any(character.isspace() for character in url):
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and bool(parts.hostname) and "." in parts.hostname


def files_folder(submission_id: uuid.UUID, question_id: uuid.UUID) -> str:
    """Where a question's uploaded files live in the files bucket."""
    return f"{submission_id}/{question_id}/"


def parse_files(content: str) -> list[dict[str, str]]:
    """The files in a file answer. An empty or unreadable answer has none."""
    try:
        data = json.loads(content) if content.strip() else []
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return [
        {key: str(item.get(key, "")) for key in ("path", "name", "caption")}
        for item in data
        if isinstance(item, dict)
    ]


def parse_graph(content: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """A graph answer's nodes and arrows. An empty or unreadable answer has none."""
    try:
        data = json.loads(content) if content.strip() else {}
    except json.JSONDecodeError:
        return [], []
    if not isinstance(data, dict):
        return [], []
    nodes = data.get("nodes") if isinstance(data.get("nodes"), list) else []
    edges = data.get("edges") if isinstance(data.get("edges"), list) else []
    return (
        [{k: str(n.get(k, "")) for k in ("id", "label")} for n in nodes if isinstance(n, dict)],
        [
            {k: str(e.get(k, "")) for k in ("from", "to", "label")}
            for e in edges
            if isinstance(e, dict)
        ],
    )


def parse_project(content: str) -> dict[str, str]:
    """A code project answer's files by path. An empty or unreadable answer has none."""
    try:
        data = json.loads(content) if content.strip() else {}
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(path): code for path, code in data.items() if isinstance(code, str)}


def starter_project(question: Question) -> dict[str, str]:
    """The files a code project question starts with, by path."""
    return {str(f["path"]): str(f.get("content", "")) for f in question.starter_files or []}


def with_starter_files(question: Question, content: str) -> str:
    """A project answer with the question's starter files put back: read-only ones as
    provided, others only where the answer doesn't have them."""
    files = parse_project(content)
    for starter in question.starter_files or []:
        path = str(starter["path"])
        if starter.get("read_only") or path not in files:
            files[path] = str(starter.get("content", ""))
    return json.dumps(dict(sorted(files.items())))


def check_answer(question: Question, content: str, submission_id: uuid.UUID) -> None:
    """Refuse a saved answer whose shape is wrong for its question. Drafts may be incomplete."""
    if question.answer_type == AnswerType.CODE_PROJECT:
        _check_project(question, content)
        return
    if question.answer_type == AnswerType.GRAPH:
        _check_graph(content)
        return
    if question.answer_type == AnswerType.FILE:
        _check_files(question, content, submission_id)
        return
    if question.answer_type != AnswerType.LINK:
        return
    if content.strip():
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_LINKS) from exc
        if not isinstance(data, dict) or not all(isinstance(url, str) for url in data.values()):
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_LINKS)
    links = parse_links(content)
    if not set(links) <= set(question.link_labels or []):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=UNKNOWN_LINK)
    # An empty link is a draft still being filled in; a filled one must be a real address.
    if any(url.strip() and not is_valid_url(url.strip()) for url in links.values()):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=BAD_URL)


def _check_files(question: Question, content: str, submission_id: uuid.UUID) -> None:
    if not content.strip():
        return
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_FILES) from exc
    keys = {"path", "name", "caption"}
    if not isinstance(data, list) or not all(
        isinstance(item, dict)
        and set(item) == keys
        and all(isinstance(v, str) for v in item.values())
        for item in data
    ):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_FILES)
    if len(data) > MAX_FILES_PER_ANSWER:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=TOO_MANY_FILES)
    folder = files_folder(submission_id, question.id)
    for item in data:
        # Only files uploaded to this student's own question folder, so an answer can't
        # point at someone else's file. No "..", so the path can't climb out of it.
        if not item["path"].startswith(folder) or ".." in item["path"]:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_YOUR_FILE)
        if len(item["name"]) > MAX_FILE_NAME_CHARS or len(item["caption"]) > MAX_FILE_CAPTION_CHARS:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_FILES)


def _check_graph(content: str) -> None:
    if not content.strip():
        return
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_A_GRAPH) from exc
    if (
        not isinstance(data, dict)
        or set(data) != {"nodes", "edges"}
        or not isinstance(data["nodes"], list)
        or not isinstance(data["edges"], list)
    ):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_A_GRAPH)
    nodes, edges = data["nodes"], data["edges"]
    if len(nodes) > MAX_GRAPH_NODES or len(edges) > MAX_GRAPH_EDGES:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=TOO_BIG_GRAPH)

    ids: set[str] = set()
    labels: set[str] = set()
    for node in nodes:
        if not _has_string_keys(node, {"id", "label"}) or not node["id"]:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_A_GRAPH)
        label = node["label"].strip()
        if not label or len(label) > MAX_GRAPH_NODE_LABEL_CHARS:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=BAD_NODE)
        if node["id"] in ids or label.casefold() in labels:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=DUPLICATE_NODE)
        ids.add(node["id"])
        labels.add(label.casefold())

    pairs: set[tuple[str, str]] = set()
    for edge in edges:
        if not _has_string_keys(edge, {"from", "to", "label"}):
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_A_GRAPH)
        if edge["from"] not in ids or edge["to"] not in ids or edge["from"] == edge["to"]:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=BAD_EDGE)
        if (edge["from"], edge["to"]) in pairs:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=DUPLICATE_EDGE)
        if len(edge["label"]) > MAX_GRAPH_EDGE_LABEL_CHARS:
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=BAD_EDGE_LABEL)
        pairs.add((edge["from"], edge["to"]))


def _check_project(question: Question, content: str) -> None:
    if not content.strip():
        return
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_A_PROJECT) from exc
    if not isinstance(data, dict) or not all(isinstance(code, str) for code in data.values()):
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=NOT_A_PROJECT)
    if len(data) > MAX_PROJECT_FILES:
        raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=TOO_MANY_PROJECT_FILES)
    for path in data:
        if len(path) > MAX_PROJECT_PATH_CHARS or not _PROJECT_PATH.match(path):
            raise HTTPException(status_code=HTTP_UNPROCESSABLE, detail=BAD_PROJECT_PATH)
    # Provided code stays as provided: a read-only starter file can't change or go missing.
    for starter in question.starter_files or []:
        if starter.get("read_only") and data.get(str(starter["path"])) != starter.get(
            "content", ""
        ):
            raise HTTPException(
                status_code=HTTP_UNPROCESSABLE,
                detail=f"{starter['path']} is provided by the assignment and can't be changed",
            )


def _has_string_keys(item: object, keys: set[str]) -> bool:
    return (
        isinstance(item, dict)
        and set(item) == keys
        and all(isinstance(v, str) for v in item.values())
    )


def is_answered(question: Question, content: str) -> bool:
    """Whether the question counts as answered: text written, every link given, a file, or a
    graph with a node, or a code project with the student's own change."""
    if question.answer_type == AnswerType.CODE_PROJECT:
        # Untouched starter files don't count, like untouched starter code.
        return parse_project(content) != starter_project(question) and any(
            code.strip() for code in parse_project(content).values()
        )
    if question.answer_type == AnswerType.GRAPH:
        return len(parse_graph(content)[0]) > 0
    if question.answer_type == AnswerType.FILE:
        return len(parse_files(content)) > 0
    if question.answer_type == AnswerType.LINK:
        links = parse_links(content)
        return all(links.get(label, "").strip() for label in question.link_labels or [])
    return bool(content.strip())


def describe(question: Question, content: str) -> str:
    """The answer as the AI tutor reads it. Links are text only: nothing ever opens them.
    Files are their names and the student's captions. A graph is its nodes and arrows, with
    no analysis: spotting a cycle is the student's job. A code project is its files, each
    and all of them capped so the context stays bounded. Code is numbered by line, so the
    tutor can point to "line 4"."""
    if question.answer_type == AnswerType.CODE_PROJECT:
        return _describe_project(question, content)
    if question.answer_type == AnswerType.GRAPH:
        return _describe_graph(content)
    if question.answer_type == AnswerType.FILE:
        files = parse_files(content)
        if not files:
            return "(no files attached yet)"
        return "\n".join(
            f"File: {item['name']}"
            + (f". Student's caption: {item['caption']}" if item["caption"] else "")
            for item in files
        )
    if question.answer_type == AnswerType.LINK:
        links = parse_links(content)
        lines = [
            f"{label}: {links.get(label) or '(not given yet)'}"
            for label in question.link_labels or []
        ]
        return "\n".join(lines)
    if question.answer_type == AnswerType.CODE:
        return numbered(content)
    return content


def numbered(code: str) -> str:
    """Code with its line numbers, as `  4 | for ch in text:`, for the tutor to point at."""
    if not code.strip():
        return "(no code yet)"
    lines = code.split("\n")
    width = len(str(len(lines)))
    return "\n".join(f"{number:>{width}} | {line}" for number, line in enumerate(lines, start=1))


def _describe_graph(content: str) -> str:
    nodes, edges = parse_graph(content)
    if not nodes:
        return "(no graph drawn yet)"
    names = {node["id"]: node["label"] for node in nodes}
    arrows = [
        f"{names.get(e['from'], '?')} → {names.get(e['to'], '?')}"
        + (f" ({e['label']})" if e["label"] else "")
        for e in edges
    ]
    return f"Graph nodes: {', '.join(names.values())}\nArrows: {', '.join(arrows) or 'none'}"


def _describe_project(question: Question, content: str) -> str:
    files = parse_project(content)
    if not files:
        return "(no files yet)"
    read_only = {str(f["path"]) for f in question.starter_files or [] if f.get("read_only")}
    parts: list[str] = []
    budget = MAX_PROJECT_CHARS_FOR_AI
    for path in sorted(files):
        code = files[path]
        cut = len(code) > MAX_PROJECT_FILE_CHARS_FOR_AI
        code = numbered(code[:MAX_PROJECT_FILE_CHARS_FOR_AI]) + ("\n… (cut short)" if cut else "")
        if budget - len(code) < 0:
            parts.append(f"(and {len(files) - len(parts)} more files, left out for length)")
            break
        budget -= len(code)
        note = " (provided by the assignment, read-only)" if path in read_only else ""
        parts.append(f"--- {path}{note} ---\n{code}")
    return "\n".join(parts)
