"""Discover complete model variants without loading tensor data."""

import json
import os
import re
import stat
import struct
from functools import lru_cache
from pathlib import Path


FORMATS = {".basalt": "Basalt", ".gguf": "GGUF", ".safetensors": "SafeTensors"}
HELPER = re.compile(
    r"(?:^|[._-])(?:mmproj|mtp|dspark|vocoder|tokenizer|adapter|lora|projector)(?:[._-]|$)", re.I
)
SHARD = re.compile(r"(.+)-(\d+)-of-(\d+)$")
SUFFIX = re.compile(
    r"[._-]((?:UD-)?(?:I?Q\d[A-Z0-9_]*|TQ\d[A-Z0-9_]*)|"
    r"(?:STQ-)?\d+(?:\.\d+)?bpw(?:-Attn\d+(?:\.\d+)?)?|"
    r"(?:QUASAR-)?(?:MXFP|NVFP|BF|FP|F)\d+(?:-(?:F\d+|MX\d+|DQ\d+(?:_K)?))?)$",
    re.I,
)
MAX_METADATA = 16 * 1024 * 1024


def _label(stem):
    """Keep distinct model sizes and fine-tunes, normalize only display conventions."""
    quant = "Unknown"
    suffix = SUFFIX.search(stem)
    if suffix:
        stem = stem[:suffix.start()]
        quant = suffix[1].upper().replace("BPW", " bpw").replace("STQ-", "STQ ")
        quant = quant.replace("-ATTN", " / Attn ")
        quant = re.sub(r"-(?=(?:F|MX|DQ)\d)", " + ", quant)
    stem = re.sub(r"(-Flash)-\d{4}$", r"\1", stem)
    stem = re.sub(r"^translategemma[-_]?", "TranslateGemma ", stem, flags=re.I)
    stem = re.sub(r"^gemma[-_]?", "Gemma ", stem, flags=re.I)
    stem = re.sub(r"(?<=\d)b\b", "B", stem)
    stem = re.sub(r"[-_]it$", "-IT", stem, flags=re.I)
    name = re.sub(r"[-_ ]+", " ", stem).strip()
    name = name.replace("gpt oss ", "gpt-oss ").replace("HY MT", "HY-MT")
    return name, quant


def _read(path, length, offset=0):
    if not 0 < length <= MAX_METADATA:
        raise ValueError("Invalid metadata length")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        f.seek(offset)
        data = f.read(length)
    if len(data) != length:
        raise ValueError("Incomplete header")
    return data


@lru_cache(maxsize=256)
def _safetensors(path, size, mtime):
    length = int.from_bytes(_read(path, 8), "little")
    header = json.loads(_read(path, length, 8))
    tensors = [v for k, v in header.items() if k != "__metadata__"]
    if not tensors or max(t["data_offsets"][1] for t in tensors) != size - length - 8:
        raise ValueError("Incomplete SafeTensors payload")
    dtypes = frozenset(t["dtype"] for t in tensors)
    if not all(isinstance(d, str) and d for d in dtypes):
        raise ValueError("Invalid SafeTensors dtype")
    return dtypes


@lru_cache(maxsize=256)
def _expert_format(path, offset, length, mtime):
    metadata = json.loads(_read(path, length, offset))
    experts = metadata.get("checkpoint", {}).get("experts")
    if isinstance(experts, dict) and isinstance(experts.get("format"), str):
        return experts["format"].upper()
    return "Unknown"


def _basalt(first, files):
    # Basalt v2/v3 model_file.py layout. Only part 1 indexes all sections.
    header = _read(first, 65536)
    magic, version, count, size, index, extra, pack = struct.unpack_from("<8sIIQBB6x32s", header)
    if (magic != b"BASALTMF" or version not in (2, 3) or index or size != files[first].st_size
            or not 1 <= count <= 511 or (version == 2 and extra)):
        return None
    stem = first.stem
    paths = [first]
    # Version 3 can also describe a single file with no part table.
    if extra:
        if not stem.endswith("-01"):
            return None
        stem = stem[:-3]
        for i in range(1, extra + 1):
            part = first.with_name(f"{stem}-{i + 1:02d}{first.suffix}")
            if part not in files:
                return None
            expected, part_id = struct.unpack_from("<Q32s", header, 64 + count * 128 + (i - 1) * 40)
            identity = struct.unpack("<8sI4xQBB6x32s", _read(part, 64))
            if (part_id != pack or files[part].st_size != expected
                    or identity != (magic, version, expected, i, extra, pack)):
                return None
            paths.append(part)
    name, quant = _label(stem)
    for i in range(count):
        key, offset, length, index = struct.unpack_from("<64sQQ32xB", header, 64 + 128 * i)
        if index > extra:
            return None
        if quant == "Unknown" and key.rstrip(b"\0") == b"meta":
            part = paths[index]
            quant = _expert_format(part, offset, length, files[part].st_mtime_ns)
    return name, quant, paths


def _weights(first, files):
    ext = first.suffix.lower()
    if ext == ".basalt":
        return _basalt(first, files)
    stem, paths = first.stem, [first]
    match = SHARD.fullmatch(stem)
    if match:
        stem, index, total = match.groups()
        if int(index) != 1 or not 1 <= int(total) <= len(files):
            return None
        paths = [first.with_name(f"{stem}-{i:0{len(index)}d}-of-{total}{first.suffix}")
                 for i in range(1, int(total) + 1)]
        if not all(p in files for p in paths):
            return None
    if stem.lower() in ("model", "pytorch_model", "weights"):
        stem = first.parent.name
    name, quant = _label(stem)
    if ext == ".gguf":
        for p in paths:
            magic, version, tensors, _ = struct.unpack("<4sIQQ", _read(p, 24))
            if magic != b"GGUF" or version not in (2, 3) or not tensors or files[p].st_size <= 24:
                return None
    else:
        dtypes = set()
        for p in paths:
            dtypes.update(_safetensors(p, files[p].st_size, files[p].st_mtime_ns))
        if quant == "Unknown":
            quant = dtypes.pop() if len(dtypes) == 1 else "Mixed"
    return name, quant, paths


def scan(root: Path) -> list[dict]:
    """Report one entry per variant. Missing directories are not empty libraries."""
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise NotADirectoryError(root)
    files = {}
    folders = [root]
    while folders:
        folder = folders.pop()
        # Skip hidden staging trees and never follow a directory symlink.
        for filename in os.listdir(folder):
            if filename.startswith("."):
                continue
            path = folder / filename
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(info.st_mode):
                folders.append(path)
            elif (stat.S_ISREG(info.st_mode) and info.st_size
                    and path.suffix.lower() in FORMATS and not HELPER.search(path.stem)):
                files[path] = info
    result = []
    labels = {}
    for first in sorted(files):
        try:
            variant = _weights(first, files)
        except (FileNotFoundError, ValueError, TypeError, AttributeError, IndexError,
                KeyError, OverflowError, RecursionError, struct.error):
            continue  # Incomplete download, malformed header, or a rename during discovery.
        if variant:
            name, quant, paths = variant
            members = [{"path": p.relative_to(root).as_posix(), "size": files[p].st_size}
                       for p in paths]
            result.append(dict(name=labels.setdefault(name.casefold(), name),
                               format=FORMATS[first.suffix.lower()], quant=quant,
                               size=sum(f["size"] for f in members), files=members))
    return result
