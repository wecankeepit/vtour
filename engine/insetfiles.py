"""The inset's files in a web package, versioned per publish (2026-11-24): inset-<v>/NNNN.jpg, inset-lo-<v>/NNNN.jpg
and the list inset-<v>.json, which the manifest names (manifest.inset.file). A publish uploads the new version beside
the old one, the manifest last, so the live tour switches in one step and never shows a list next to another
publish's pictures (LA's inset upload stopped half-way on 2026-11-24 with the old list over new files). The old
version is deleted once the new manifest is live. Tours from before keep the unversioned inset/, inset-lo/ and
inset.json until their next publish."""
import json
import re
import time
from pathlib import Path

DIR_RE = re.compile(r"^inset(-lo)?(-\d{8}T\d{6})?$")
LIST_RE = re.compile(r"^inset(-\d{8}T\d{6})?\.json$")


def version() -> str:
    return time.strftime("%Y%m%dT%H%M%S")


def names(v: str) -> tuple[str, str, str]:
    """(the panoramas' folder, the small copies' folder, the list) of version v."""
    return f"inset-{v}", f"inset-lo-{v}", f"inset-{v}.json"


def is_inset(rel: str) -> bool:
    """Whether a package path (relative, posix) belongs to an inset of any version, the unversioned one included."""
    head = rel.split("/", 1)[0]
    return bool(DIR_RE.match(head) and "/" in rel) or bool(LIST_RE.match(rel))


def paths(out: Path) -> list[Path]:
    """Every inset folder and list in a local web package, of any version."""
    if not out.is_dir():
        return []
    return sorted(p for p in out.iterdir() if (p.is_dir() and DIR_RE.match(p.name)) or (p.is_file() and LIST_RE.match(p.name)))


def current(out: Path) -> Path | None:
    """The local inset list: the one the manifest names, else the newest version's, else inset.json, else None."""
    m = out / "manifest.json"
    if m.exists():
        try:
            f = (json.loads(m.read_text(encoding="utf-8")).get("inset") or {}).get("file")
        except (OSError, ValueError, AttributeError):
            f = None
        if f and (out / f).is_file():
            return out / f
    lists = [p for p in paths(out) if p.is_file()]
    return max(lists, key=lambda p: (p.name != "inset.json", p.name)) if lists else None


def parts_of(out: Path, list_name: str) -> list[str]:
    """The upload paths of the inset whose list is list_name: its two folders (from its entries) and the list."""
    doc = json.loads((out / list_name).read_text(encoding="utf-8"))
    dirs = []
    for e in doc.get("panos") or []:
        for k in ("file", "lo"):
            d = str(e.get(k) or "").rsplit("/", 1)[0]
            if d and d + "/" not in dirs:
                dirs.append(d + "/")
    return dirs + [list_name]


def stale(rels: list[str], keep: list[str]) -> list[str]:
    """Of a package's paths, the inset ones not in the version kept (keep: parts_of's folders, ending with /, and
    list)."""
    def kept(rel):
        return any(rel == k or (k.endswith("/") and rel.startswith(k)) for k in keep)
    return [r for r in rels if is_inset(r) and not kept(r)]
