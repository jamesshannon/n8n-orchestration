#!/usr/bin/env python3

"""Generate an agent-friendly subset of the n8n docs without external deps.

Produces processed markdown files and a searchable index.json in the
create-workflow skill's references directory. Intended to be run by a
developer during setup or periodic refresh — not by the agent at runtime.

Usage:
    python tooling/generate_n8n_docs.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple


ZIP_URL = "https://github.com/n8n-io/n8n-docs/archive/refs/heads/main.zip"
CURATED_FOLDERS: Sequence[str] = (
    "integrations",
    "flow-logic",
    "code",
    "data",
    "advanced-ai",
    "api",
    "credentials",
    "workflows",
)
SKIPPED_MARKDOWN_FILES = {
    "api/api-reference.md",
}

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / ".claude" / "skills" / "create-workflow" / "references" / "n8n_docs"

FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.DOTALL)
INCLUDE_LINE_RE = re.compile(r'^\s*--8<--\s+"([^"]+)"\s*$', re.MULTILINE)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$", re.MULTILINE)
MARKDOWN_LINK_RE = re.compile(r"(!?\[[^\]]*\])\(([^)]+)\)")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


class FatalError(RuntimeError):
    """Raised when the upstream docs structure changes in a breaking way."""


def main() -> int:
    try:
        generate_docs()
    except FatalError as exc:
        print(f"Fatal error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover - defensive top-level handling
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1
    return 0


def generate_docs() -> None:
    with tempfile.TemporaryDirectory(prefix="n8n-docs-build-") as tmp_dir_name:
        tmp_dir = Path(tmp_dir_name)
        zip_path = tmp_dir / "n8n-docs.zip"
        extract_dir = tmp_dir / "extract"

        download_zip(zip_path)
        repo_root = unzip_repo(zip_path, extract_dir)
        docs_root = repo_root / "docs"

        validate_curated_folders(docs_root)
        openapi_source = docs_root / "api" / "v1" / "openapi.yml"
        if not openapi_source.is_file():
            raise FatalError(f"Missing required file: {openapi_source}")

        file_plan = build_file_plan(docs_root)

        if OUTPUT_DIR.exists():
            shutil.rmtree(OUTPUT_DIR)
        OUTPUT_DIR.mkdir(parents=True)

        index_entries: List[Dict[str, object]] = []
        for source_rel in sorted(file_plan):
            output_rel = file_plan[source_rel]
            source_path = docs_root / source_rel
            output_path = OUTPUT_DIR / output_rel
            output_path.parent.mkdir(parents=True, exist_ok=True)

            processed, metadata = process_markdown(
                source_path=source_path,
                source_rel=source_rel,
                docs_root=docs_root,
                repo_root=repo_root,
                file_plan=file_plan,
            )
            output_path.write_text(processed, encoding="utf-8")
            index_entries.append(
                build_index_entry(
                    metadata=metadata,
                    source_rel=source_rel,
                    output_rel=output_rel,
                )
            )

        shutil.copy2(openapi_source, OUTPUT_DIR / "openapi.yml")
        index_entries.append(
            {
                "path": "openapi.yml",
                "source_path": "api/v1/openapi.yml",
                "title": "n8n Public API OpenAPI Spec",
                "category": "api",
                "subcategory": "openapi",
                "doc_type": "openapi",
                "node_name": None,
                "description": None,
                "headings": [],
                "keywords": ["api", "openapi", "rest", "workflows"],
                "links": [],
            }
        )

        index_entries.sort(key=lambda entry: str(entry["path"]))
        index_payload = {
            "generated_from": ZIP_URL,
            "curated_folders": list(CURATED_FOLDERS),
            "output_dir": str(OUTPUT_DIR),
            "document_count": len(index_entries),
            "documents": index_entries,
        }
        (OUTPUT_DIR / "index.json").write_text(
            json.dumps(index_payload, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )

        print(f"Wrote {len(index_entries)} documents to {OUTPUT_DIR}")


def download_zip(destination: Path) -> None:
    print(f"Downloading {ZIP_URL}")
    with urllib.request.urlopen(ZIP_URL) as response, destination.open("wb") as output:
        shutil.copyfileobj(response, output)


def unzip_repo(zip_path: Path, extract_dir: Path) -> Path:
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(extract_dir)

    extracted_roots = [path for path in extract_dir.iterdir() if path.is_dir()]
    if len(extracted_roots) != 1:
        raise FatalError(
            f"Expected exactly one top-level directory in downloaded zip, found {len(extracted_roots)}"
        )
    return extracted_roots[0]


def validate_curated_folders(docs_root: Path) -> None:
    missing = [folder for folder in CURATED_FOLDERS if not (docs_root / folder).is_dir()]
    if missing:
        missing_display = ", ".join(sorted(missing))
        raise FatalError(
            "Required docs folders are missing from upstream docs: "
            f"{missing_display}. n8n may have reorganized the docs."
        )


def build_file_plan(docs_root: Path) -> Dict[str, str]:
    plan: Dict[str, str] = {}
    for folder in CURATED_FOLDERS:
        folder_root = docs_root / folder
        for source_path in sorted(folder_root.rglob("*.md")):
            source_rel = source_path.relative_to(docs_root).as_posix()
            if source_rel in SKIPPED_MARKDOWN_FILES:
                continue
            plan[source_rel] = source_rel
    return plan


def process_markdown(
    *,
    source_path: Path,
    source_rel: str,
    docs_root: Path,
    repo_root: Path,
    file_plan: Dict[str, str],
) -> Tuple[str, Dict[str, object]]:
    raw_text = source_path.read_text(encoding="utf-8")
    frontmatter, body = split_frontmatter(raw_text)
    expanded = expand_includes(
        text=body,
        current_path=source_path,
        docs_root=docs_root,
        repo_root=repo_root,
        seen={source_path.resolve()},
    )
    cleaned = cleanup_markdown(expanded)
    rewritten = rewrite_internal_links(
        text=cleaned,
        source_rel=source_rel,
        file_plan=file_plan,
    )
    normalized = normalize_spacing(rewritten).strip()

    title = extract_title(frontmatter, normalized, source_path)
    description = frontmatter.get("description")
    headings = extract_headings(normalized)
    links = extract_links(normalized)

    header_lines = [
        f"Source: {source_rel}",
        f"Title: {title}",
    ]
    if description:
        header_lines.append(f"Description: {description}")
    processed = "\n".join(f"> {line}" for line in header_lines) + "\n\n" + normalized + "\n"

    metadata: Dict[str, object] = {
        "title": title,
        "description": description,
        "headings": headings,
        "links": links,
    }
    return processed, metadata


def split_frontmatter(text: str) -> Tuple[Dict[str, str], str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}, text

    raw_frontmatter = match.group(1)
    frontmatter: Dict[str, str] = {}
    current_key: Optional[str] = None
    buffer: List[str] = []

    def flush_buffer() -> None:
        nonlocal current_key, buffer
        if current_key is None:
            return
        value = "\n".join(buffer).strip()
        if value:
            frontmatter[current_key] = value
        current_key = None
        buffer = []

    for line in raw_frontmatter.splitlines():
        key_match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if key_match:
            flush_buffer()
            current_key = key_match.group(1)
            remainder = key_match.group(2).strip()
            if remainder:
                frontmatter[current_key] = remainder
                current_key = None
            else:
                buffer = []
            continue
        if current_key is not None:
            buffer.append(line)
    flush_buffer()
    return frontmatter, text[match.end() :]


def expand_includes(
    *,
    text: str,
    current_path: Path,
    docs_root: Path,
    repo_root: Path,
    seen: Set[Path],
) -> str:
    def replace(match: re.Match[str]) -> str:
        include_ref = match.group(1).strip()
        include_path = resolve_include_path(
            include_ref=include_ref,
            current_path=current_path,
            docs_root=docs_root,
            repo_root=repo_root,
        )
        resolved_path = include_path.resolve()
        if resolved_path in seen:
            raise FatalError(
                f"Recursive include detected while processing {current_path}: {include_ref}"
            )
        include_text = include_path.read_text(encoding="utf-8")
        return expand_includes(
            text=include_text,
            current_path=include_path,
            docs_root=docs_root,
            repo_root=repo_root,
            seen=seen | {resolved_path},
        )

    return INCLUDE_LINE_RE.sub(replace, text)


def resolve_include_path(
    *,
    include_ref: str,
    current_path: Path,
    docs_root: Path,
    repo_root: Path,
) -> Path:
    raw_ref = include_ref.lstrip("/")
    candidates = (
        current_path.parent / raw_ref,
        docs_root / raw_ref,
        repo_root / raw_ref,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    fallback = find_include_fallback(include_ref=raw_ref, repo_root=repo_root)
    if fallback is not None:
        return fallback

    raise FatalError(
        f"Missing include '{include_ref}' referenced from {current_path.relative_to(repo_root)}"
    )


def find_include_fallback(*, include_ref: str, repo_root: Path) -> Optional[Path]:
    basename = Path(include_ref).name
    if not basename:
        return None

    matches = [path for path in repo_root.rglob(basename) if path.is_file()]
    if not matches:
        return None

    include_parts = Path(include_ref).parts

    def score(path: Path) -> Tuple[int, int, str]:
        path_parts = path.relative_to(repo_root).parts
        suffix_overlap = 0
        for index in range(1, min(len(include_parts), len(path_parts)) + 1):
            if include_parts[-index:] == path_parts[-index:]:
                suffix_overlap = index
            else:
                break
        return (suffix_overlap, -len(path_parts), path.as_posix())

    matches.sort(key=score, reverse=True)
    best = matches[0]
    if len(matches) == 1:
        return best

    best_score = score(best)
    second_score = score(matches[1])
    if best_score > second_score:
        return best
    return None


def cleanup_markdown(text: str) -> str:
    lines: List[str] = []
    in_script = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()

        if "<script" in stripped:
            in_script = True
            continue
        if in_script:
            if "</script>" in stripped:
                in_script = False
            continue

        if stripped.startswith("[[%") and stripped.endswith("%]]"):
            continue
        if stripped.startswith("[[") and stripped.endswith("]]"):
            continue
        if stripped.startswith("<div ") and stripped.endswith("</div>"):
            continue
        if stripped.startswith("<div ") and "id=" in stripped:
            continue
        if stripped.startswith("{%") and stripped.endswith("%}"):
            continue

        lines.append(line)

    cleaned = "\n".join(lines)
    cleaned = HTML_COMMENT_RE.sub("", cleaned)
    return cleaned


def rewrite_internal_links(text: str, source_rel: str, file_plan: Dict[str, str]) -> str:
    source_output = Path(file_plan[source_rel])

    def replace(match: re.Match[str]) -> str:
        label, target = match.groups()
        if target.startswith(("http://", "https://", "mailto:", "#")):
            return match.group(0)
        if target.startswith("file:///"):
            return match.group(0)
        if label.startswith("!"):
            return match.group(0)

        resolved = resolve_doc_target(target, file_plan)
        if not resolved:
            return match.group(0)

        relative_target, anchor = resolved
        relative_path = os.path.relpath(relative_target, start=source_output.parent.as_posix())
        if not relative_path.startswith("."):
            relative_path = f"./{relative_path}"
        return f"{label}({relative_path}{anchor})"

    return MARKDOWN_LINK_RE.sub(replace, text)


def resolve_doc_target(target: str, file_plan: Dict[str, str]) -> Optional[Tuple[str, str]]:
    path_part, anchor = split_anchor(target)
    if not path_part.startswith("/"):
        return None

    normalized = path_part.lstrip("/")
    candidates = []
    if normalized.endswith(".md"):
        candidates.append(normalized)
    else:
        candidates.append(f"{normalized}.md")
        candidates.append(f"{normalized}/index.md")

    for candidate in candidates:
        if candidate in file_plan:
            return file_plan[candidate], anchor
    return None


def split_anchor(target: str) -> Tuple[str, str]:
    if "#" not in target:
        return target, ""
    path_part, anchor = target.split("#", 1)
    return path_part, f"#{anchor}"


def normalize_spacing(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_title(frontmatter: Dict[str, str], text: str, source_path: Path) -> str:
    raw_title = frontmatter.get("title")
    if raw_title:
        return clean_inline_markup(raw_title)

    heading_match = HEADING_RE.search(text)
    if heading_match:
        return clean_inline_markup(heading_match.group(2))

    return source_path.stem


def extract_headings(text: str) -> List[str]:
    headings = []
    for match in HEADING_RE.finditer(text):
        headings.append(clean_inline_markup(match.group(2)))
    return headings


def extract_links(text: str) -> List[str]:
    links: List[str] = []
    seen: Set[str] = set()
    for _, target in MARKDOWN_LINK_RE.findall(text):
        if target.startswith("!"):
            continue
        if target not in seen:
            seen.add(target)
            links.append(target)
    return links


def clean_inline_markup(text: str) -> str:
    cleaned = re.sub(r"\{[^}]*\}", "", text)
    cleaned = re.sub(r"`+", "", cleaned)
    return " ".join(cleaned.split())


def build_index_entry(
    *,
    metadata: Dict[str, object],
    source_rel: str,
    output_rel: str,
) -> Dict[str, object]:
    path_parts = Path(source_rel).parts
    category = path_parts[0] if path_parts else ""
    subcategory = "/".join(path_parts[1:-1]) if len(path_parts) > 2 else ""

    title = str(metadata["title"])
    description = metadata.get("description")
    doc_type = infer_doc_type(source_rel)
    node_name = infer_node_name(title=title, source_rel=source_rel, doc_type=doc_type)

    keywords = build_keywords(
        source_rel=source_rel,
        title=title,
        headings=[str(item) for item in metadata["headings"]],
        doc_type=doc_type,
    )

    return {
        "path": output_rel,
        "source_path": source_rel,
        "title": title,
        "category": category,
        "subcategory": subcategory,
        "doc_type": doc_type,
        "node_name": node_name,
        "description": description,
        "headings": metadata["headings"],
        "keywords": keywords,
        "links": metadata["links"],
    }


def infer_doc_type(source_rel: str) -> str:
    if source_rel.startswith("api/"):
        return "api"
    if "/credentials/" in source_rel or source_rel.startswith("credentials/"):
        return "credential"
    if source_rel.startswith("workflows/executions/"):
        return "execution"
    if "/cookbook/" in source_rel:
        return "cookbook"
    if source_rel.startswith("integrations/"):
        if "/creating-nodes/" in source_rel:
            return "node-development"
        if "n8n-nodes-" in source_rel:
            return "node"
        return "integration"
    if source_rel.startswith(("flow-logic/", "data/", "code/", "workflows/")):
        return "concept"
    return "document"


def infer_node_name(*, title: str, source_rel: str, doc_type: str) -> Optional[str]:
    if doc_type not in {"node", "credential", "integration"}:
        return None

    normalized = title
    for suffix in (
        " documentation",
        " node documentation",
        " credentials",
        " credential",
    ):
        if normalized.lower().endswith(suffix):
            normalized = normalized[: -len(suffix)]
            break
    normalized = normalized.strip()

    if normalized:
        return normalized

    stem = Path(source_rel).stem
    return stem or None


def build_keywords(
    *,
    source_rel: str,
    title: str,
    headings: Iterable[str],
    doc_type: str,
) -> List[str]:
    candidates: List[str] = [title, doc_type, source_rel.replace("/", " ")]
    candidates.extend(headings)

    seen: Set[str] = set()
    keywords: List[str] = []
    for candidate in candidates:
        for token in re.split(r"[^A-Za-z0-9.+#-]+", candidate.lower()):
            if len(token) < 3:
                continue
            if token not in seen:
                seen.add(token)
                keywords.append(token)
    return keywords


if __name__ == "__main__":
    raise SystemExit(main())
