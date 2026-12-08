from collections.abc import Mapping
import json
from pathlib import Path
import re
import shutil
import time
from uuid import uuid4


PUBLICATIONS = Path("data") / ".published"
RUN_STATE_ENV = "WRA_RUN_STATE_FILE"
WINDOWS_DEVICE_NAMES = {"con", "prn", "aux", "nul", *(f"com{number}" for number in range(10)), *(f"lpt{number}" for number in range(10))}


def is_slug(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value)) and ".." not in value and not value.endswith(".") and value.split(".", 1)[0].lower() not in WINDOWS_DEVICE_NAMES


def replace_text(path: Path, text: str) -> None:
    staged = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        staged.write_text(text, encoding="utf-8")
        for attempt in range(10):
            try:
                staged.replace(path)
                break
            except PermissionError:
                if attempt == 9 or path.is_dir():
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        staged.unlink(missing_ok=True)


def snapshot_page(run_dir: Path, slug: str, html: str, screenshots: Path | None) -> str:
    publication = uuid4().hex
    snapshot = run_dir / PUBLICATIONS / publication
    snapshot.mkdir(parents=True)
    (snapshot / f"{slug}.html").write_text(html, encoding="utf-8")
    if screenshots is not None:
        shutil.copytree(screenshots, snapshot / "browser")
    return publication


def prune_snapshots(run_dir: Path, keep: set[str]) -> None:
    try:
        entries = list((run_dir / PUBLICATIONS).iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name not in keep and re.fullmatch(r"[0-9a-f]{32}", entry.name) and entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)


def _checked(root: Path, path: Path) -> Path:
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError(f"Unexpected publication path: {path}")
    return path


def published_html_path(run_dir: Path, slug: str, page_result: Mapping | None) -> Path | None:
    if not is_slug(slug) or (page_result is not None and not isinstance(page_result, Mapping)):
        return None
    root = run_dir.resolve()
    directory = root
    if page_result is not None and "publication" in page_result:
        token = page_result["publication"]
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
            return None
        directory = root / PUBLICATIONS / token
    try:
        return _checked(root, directory / f"{slug}.html")
    except (OSError, RuntimeError, ValueError):
        return None


def export_page(run_dir: Path, slug: str, publication: str) -> None:
    root = run_dir.resolve()
    artifact = published_html_path(root, slug, {"publication": publication})
    if artifact is None:
        raise ValueError("Invalid published page")
    replace_text(_checked(root, root / artifact.name), artifact.read_text(encoding="utf-8"))
    source = _checked(root, artifact.parent / "browser")
    destination = _checked(root, root / "data" / slug / "browser")
    if destination.exists():
        shutil.rmtree(destination)
    if source.is_dir():
        for path in source.rglob("*"):
            _checked(root, path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, destination)


def recover_publication(run_dir: Path) -> None:
    root = run_dir.resolve()
    pending = _checked(root, root / PUBLICATIONS / ".pending")
    if not pending.is_file():
        return
    result = json.loads(_checked(root, root / "result.json").read_text(encoding="utf-8"))
    for slug, page in result["pages"].items():
        if "publication" in page:
            export_page(root, slug, page["publication"])
    pending.unlink()
