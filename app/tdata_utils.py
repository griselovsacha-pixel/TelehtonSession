"""Безопасная распаковка ZIP с tdata и поиск папок tdata (перенесено из Shopme)."""
import io
import shutil
import tempfile
import zipfile
from pathlib import Path

MAX_ZIP_MB = 50
MAX_UNPACKED_MB = 300
MAX_FILES = 5000
MAX_TDATA_MB = 20


class TdataError(Exception):
    pass


def safe_extract(data: bytes, dest: Path) -> None:
    if len(data) > MAX_ZIP_MB * 1024 * 1024:
        raise TdataError(f"Архив больше {MAX_ZIP_MB} МБ")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise TdataError("Это не zip-архив")
    infos = zf.infolist()
    if len(infos) > MAX_FILES:
        raise TdataError("Слишком много файлов в архиве")
    if sum(i.file_size for i in infos) > MAX_UNPACKED_MB * 1024 * 1024:
        raise TdataError("Архив слишком большой после распаковки")
    root = dest.resolve()
    for info in infos:
        target = (dest / info.filename).resolve()
        if root != target and root not in target.parents:
            raise TdataError("Недопустимый путь в архиве")
    zf.extractall(dest)


def find_tdata_dirs(root: Path) -> list[Path]:
    found: list[Path] = []
    for p in sorted(root.rglob("*")):
        if p.is_dir() and (p / "key_datas").is_file():
            found.append(p)
    result: list[Path] = []
    for p in found:
        if not any(parent in found for parent in p.parents):
            result.append(p)
    return result


def pack_dir(path: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in path.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(path).as_posix())
    data = buf.getvalue()
    if len(data) > MAX_TDATA_MB * 1024 * 1024:
        raise TdataError(f"tdata больше {MAX_TDATA_MB} МБ")
    return data


def extract_tdata_items(zip_bytes: bytes) -> list[tuple[str, bytes]]:
    tmp = Path(tempfile.mkdtemp(prefix="tdata_"))
    try:
        safe_extract(zip_bytes, tmp)
        dirs = find_tdata_dirs(tmp)
        if not dirs:
            raise TdataError("В архиве не найден tdata (нет файла key_datas)")
        items = []
        for d in dirs:
            name = d.parent.name if d.name == "tdata" and d.parent != tmp else d.name
            items.append((name or "tdata", pack_dir(d)))
        return items
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
