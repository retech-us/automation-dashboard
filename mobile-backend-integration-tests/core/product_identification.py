"""Compare a barcode read from a stored scan photo with the UPC the backend saved.

The photo and the product boxes come from the scan that was already taken, so the
check works for older tasks as long as that photo is still available.
"""

import base64
import io
import json
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

Box = Tuple[float, float, float, float]
Reader = Callable[[bytes, Box], Optional[str]]

# A few packages from each bay. Reading every facing with the vision model holds the page for minutes.
MAX_READS = 48


def digits(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


# Short or generic words that show up on many packages and do not name one product.
_NAME_STOPWORDS = frozenset(
    "with from pack size ounce ounces fl oz lb lbs ml pk ct count the and for".split()
)


# Planogram names abbreviate the flavor. The words on the package use the full flavor.
_CANONICAL = {
    "chry": "cherry",
    "chscke": "cheesecake",
    "crml": "caramel",
    "straw": "strawberry",
    "stbry": "strawberry",
    "stwbry": "strawberry",
    "strawbrry": "strawberry",
    "strawbery": "strawberry",
    "bluebrry": "blueberry",
    "bluebry": "blueberry",
    "choc": "chocolate",
    "van": "vanilla",
}


def _name_tokens(value: Any) -> List[str]:
    words = re.findall(r"[a-z0-9]+", str(value or "").lower())
    tokens = []
    for word in words:
        if len(word) < 4 or word.isdigit() or word in _NAME_STOPWORDS:
            continue
        tokens.append(_CANONICAL.get(word, word))
    return tokens


def candidate_printed_names(text: Any, catalog: Optional[List[Dict[str, str]]], limit: int = 6) -> List[Dict[str, str]]:
    """Planogram products that still fit the words read from the package.

    One shared brand across the whole planogram is not a shortlist. Two or more
    words that leave only a few products, such as a brand plus a line, are.
    """
    seen = set(_name_tokens(text))
    if not seen or not catalog:
        return []
    scored = []
    for product in catalog:
        matched = {token for token in _name_tokens(product.get("name")) if token in seen}
        if matched and product.get("upc") and product.get("name"):
            scored.append((product, matched))
    kept = [
        (product, matched)
        for product, matched in scored
        if not any(matched < other for _, other in scored)
    ]
    if len(kept) < 2 or len(kept) > limit:
        return []
    shared = set.intersection(*(matched for _, matched in kept))
    if len(shared) < 2:
        return []
    return [{"upc": str(product["upc"]), "name": str(product["name"])} for product, _matched in kept]


def match_printed_name(text: Any, catalog: Optional[List[Dict[str, str]]]) -> Optional[Dict[str, str]]:
    """The one planogram product whose name is clearly printed, or nothing when several still fit.

    A brand shared by two products is not enough. The printed words have to single out one product.
    """
    seen = set(_name_tokens(text))
    if not seen or not catalog:
        return None
    scored: List[Tuple[Dict[str, str], set]] = []
    for product in catalog:
        matched = {token for token in _name_tokens(product.get("name")) if token in seen}
        if matched and product.get("upc") and product.get("name"):
            scored.append((product, matched))
    kept = [
        (product, matched)
        for product, matched in scored
        if not any(matched < other for _, other in scored)
    ]
    if len(kept) != 1:
        return None
    product, _matched = kept[0]
    return {"upc": str(product["upc"]), "name": str(product["name"])}


def codes_match(left: Any, right: Any) -> bool:
    """True when two codes are the same UPC, allowing a leading zero or a check digit wrapper."""
    a, b = digits(left), digits(right)
    if len(a) < 4 or len(b) < 4:
        return False
    if a == b or a.lstrip("0") == b.lstrip("0"):
        return True
    for width in (12, 11, 8):
        if len(a) >= width and len(b) >= width and a[-width:] == b[-width:]:
            return True
    return False


def box_of(item: Dict[str, Any]) -> Optional[Box]:
    """Pixel box around one product. Accepts x/y fields or a polygon from the stored scan."""
    xs: List[float] = []
    ys: List[float] = []
    for x_key, y_key in (("x_min", "y_min"), ("x_max", "y_max")):
        if item.get(x_key) is not None and item.get(y_key) is not None:
            xs.append(float(item[x_key]))
            ys.append(float(item[y_key]))
    for point in item.get("coordinates") or item.get("polygon") or []:
        if isinstance(point, (list, tuple)) and len(point) >= 2:
            xs.append(float(point[0]))
            ys.append(float(point[1]))
    if len(xs) < 2 or len(ys) < 2:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def scan_image_url(payload: Dict[str, Any]) -> str:
    """The shelf photo saved with the scan. The compressed jpeg is the one the boxes were drawn on."""
    return str(payload.get("merged_image_jpeg") or payload.get("merged_image") or "")


def name_reader_name() -> str:
    """Which printed-name reader this machine can run. Empty when none is installed."""
    if _vision_binary():
        return "vision"
    if _rapidocr_available():
        return "rapidocr"
    return "tesseract" if shutil.which("tesseract") else ""


def reader_name() -> str:
    """Which barcode reader this machine can run. Empty when none is installed."""
    try:
        import pyzbar.pyzbar  # noqa: F401
        return "pyzbar"
    except Exception:
        pass
    if shutil.which("zbarimg"):
        return "zbarimg"
    if _zxing_available():
        return "zxing"
    return ""


def download_scan_image(url: str) -> Optional[bytes]:
    """Fetch the shelf photo saved for a scan. Presigned photo links do not need the API token."""
    if not url:
        return None
    request = urllib.request.Request(url, headers={"Accept": "image/*,*/*"})
    context = ssl._create_unverified_context()
    with urllib.request.urlopen(request, context=context, timeout=20) as response:
        return response.read()


def read_barcode(image_bytes: bytes, box: Box) -> Optional[str]:
    """Read one barcode from the product's area of the stored shelf photo."""
    crop = _crop(image_bytes, box)
    if crop is None:
        return None
    name = reader_name()
    if name == "pyzbar":
        return _read_pyzbar(crop)
    if name == "zbarimg":
        return _read_zbarimg(crop)
    if name == "zxing":
        return _read_zxing(crop)
    return None


def package_model_name() -> str:
    """Vision model that can read a flavor from the shelf crop. Empty when it is not installed."""
    cached = getattr(package_model_name, "_cached", None)
    if cached is not None:
        return cached
    found = ""
    if shutil.which("ollama"):
        try:
            result = subprocess.run(["ollama", "list"], capture_output=True, text=True, timeout=10)
            for line in (result.stdout or "").splitlines():
                if line.split(" ", 1)[0].startswith("qwen2.5vl"):
                    found = "qwen2.5vl:3b"
                    break
        except Exception:
            found = ""
    setattr(package_model_name, "_cached", found)
    return found


def _read_qwen(image_bytes: bytes, box: Box) -> Optional[str]:
    crop = _crop(image_bytes, box)
    if crop is None:
        return None
    from PIL import Image
    prepared = crop.convert("RGB")
    if prepared.width < 500:
        scale = 500 / prepared.width
        prepared = prepared.resize((500, max(1, int(prepared.height * scale))), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    prepared.save(buffer, format="JPEG", quality=80)
    body = json.dumps({
        "model": package_model_name(),
        "prompt": "Read the brand and flavor printed on this package. Reply with only those words.",
        "images": [base64.b64encode(buffer.getvalue()).decode("ascii")],
        "stream": False,
        "keep_alive": "10m",
        "options": {"temperature": 0, "num_predict": 24},
    }).encode("utf-8")
    request = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        answer = str((json.loads(response.read().decode("utf-8")) or {}).get("response") or "")
    text = " ".join(answer.split())
    return text or None


def read_package_label(image_bytes: bytes, box: Box, hints: Optional[List[str]] = None) -> Optional[str]:
    """Read each package from the shelf crop. The vision model is used when it is installed."""
    if package_model_name():
        try:
            text = _read_qwen(image_bytes, box)
            if text:
                return text
        except Exception:
            pass
    return read_package_name(image_bytes, box, hints)


def read_package_name(image_bytes: bytes, box: Box, hints: Optional[List[str]] = None) -> Optional[str]:
    """Read the brand and product name printed on the front of one package."""
    crop = _crop(image_bytes, box)
    if crop is None:
        return None
    prepared = _for_reading_text(crop)
    return _read_vision(prepared, hints) or _read_rapidocr(prepared) or _read_tesseract(prepared)


def _across_bays(groups: List[List[Any]], limit: int) -> Tuple[List[Any], List[Any]]:
    """Take products from every bay before taking another from the first bay."""
    queues = [list(group) for group in groups]
    chosen: List[Any] = []
    while len(chosen) < limit and any(queues):
        for queue in queues:
            if queue and len(chosen) < limit:
                chosen.append(queue.pop(0))
    skipped = [job for queue in queues for job in queue]
    return chosen, skipped


def _hint_words(catalog: Optional[List[Dict[str, str]]]) -> List[str]:
    words: List[str] = []
    seen = set()
    for product in catalog or []:
        for word in re.findall(r"[A-Za-z][A-Za-z0-9]+", str(product.get("name") or "")):
            token = word.lower()
            if len(token) < 4 or token in _NAME_STOPWORDS or token in seen:
                continue
            seen.add(token)
            words.append(word)
            canonical = _CANONICAL.get(token)
            if canonical and canonical not in seen:
                seen.add(canonical)
                words.append(canonical)
            if len(words) >= 60:
                return words
    return words


def clean_package_text(text: Any) -> Optional[str]:
    """Keep a package name. Drop a line that is mostly symbols the reader invented."""
    raw = " ".join(str(text or "").split())
    if not raw:
        return None
    letters = sum(ch.isalpha() for ch in raw)
    symbols = sum(not ch.isalnum() and not ch.isspace() for ch in raw)
    words = [
        word for word in re.findall(r"[A-Za-z]{4,}", raw)
        if any(ch in "aeiouy" for ch in word.lower())
    ]
    if not words or letters < 4 or symbols > max(1, letters // 4):
        return None
    return raw


def _printed_text(name_reader: Optional[Reader], image: bytes, box: Box, catalog: Optional[List[Dict[str, str]]]) -> Optional[str]:
    if name_reader is None:
        return None
    try:
        text = name_reader(image, box, _hint_words(catalog))
    except TypeError:
        text = _safely(name_reader, image, box)
    except Exception:
        return None
    return clean_package_text(text)


def _remember(bucket: Dict[str, Any], row: Dict[str, Any]) -> None:
    bucket["labeled"].append({
        "section": row.get("section") or "",
        "slot": row.get("slot") or "",
        "product": row.get("product") or "",
        "read": row.get("printed_text") or row.get("printed_name") or row.get("barcode") or "",
        "scan_id": row.get("scan_id"),
        "item_id": row.get("item_id"),
    })


def _record(
    bucket: Dict[str, Any],
    row: Dict[str, Any],
    found: Optional[str],
    printed_text: Optional[str],
    catalog: Optional[List[Dict[str, str]]],
) -> None:
    if found:
        row["barcode"] = found
        row["identified_by"] = "barcode"
        if codes_match(row["backend_upc"], found):
            bucket["matched"].append(row)
        else:
            bucket["backend_misidentified"].append(row)
        _remember(bucket, row)
        return
    if printed_text:
        row["printed_text"] = " ".join(str(printed_text).split())
    printed = match_printed_name(printed_text, catalog)
    if printed is not None:
        row["printed_name"] = printed["name"]
        row["printed_upc"] = printed["upc"]
        row["identified_by"] = "printed_name"
        if codes_match(row["backend_upc"], printed["upc"]):
            bucket["matched"].append(row)
        else:
            bucket["backend_misidentified"].append(row)
        _remember(bucket, row)
        return
    candidates = candidate_printed_names(printed_text, catalog)
    if candidates:
        row["printed_text"] = " ".join(str(printed_text or "").split())
        row["candidates"] = [candidate["name"] for candidate in candidates]
        row["identified_by"] = "partial_name"
        bucket["partial"].append(row)
        _remember(bucket, row)
        return
    bucket["not_read"].append(row)
    if row.get("printed_text"):
        _remember(bucket, row)


def _judge_chosen(
    chosen: List[Any],
    images: Any,
    fetch: Optional[Callable[[Any], Optional[bytes]]],
    reader: Reader,
    name_reader: Optional[Reader],
    catalog: Optional[List[Dict[str, str]]],
) -> List[Tuple[Optional[str], Optional[str]]]:
    """Read the chosen products one scan photo at a time, and return results in chosen order.

    A photo is held only while its own products are read, so a task with many scans does not
    keep every photo in memory at once. A photo that cannot be fetched leaves its products unread.
    """
    judged: List[Tuple[Optional[str], Optional[str]]] = [(None, None)] * len(chosen)
    by_scan: Dict[Any, List[int]] = {}
    for index, job in enumerate(chosen):
        by_scan.setdefault(job[2], []).append(index)
    # The vision model reads one crop at a time. Extra workers only queue behind it.
    using_model = name_reader is read_package_label and bool(package_model_name())

    for scan_id, indexes in by_scan.items():
        image = fetch(scan_id) if fetch is not None else images.get(scan_id)
        if image is None:
            continue

        def judge(index: int) -> Tuple[Optional[str], Optional[str]]:
            box = chosen[index][3]
            found = _safely(reader, image, box)
            if found:
                return found, None
            return None, _printed_text(name_reader, image, box, catalog)

        workers = 1 if using_model else min(6, len(indexes))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for index, result in zip(indexes, pool.map(judge, indexes)):
                judged[index] = result
        del image
        _return_freed_memory()
    return judged


def _return_freed_memory() -> None:
    """Hand freed photo buffers back to the OS, so the process does not keep the peak of a task."""
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def compare_identifications(
    payloads: List[Dict[str, Any]],
    images: Union[Dict[Any, Optional[bytes]], Callable[[Any], Optional[bytes]]],
    reader: Reader = read_barcode,
    name_reader: Optional[Reader] = None,
    catalog: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Judge each product the scan already labeled.

    A readable barcode is the package itself. When the barcode is not visible, the
    printed name is matched to one product on this planogram. A shared brand, or text
    that does not single out one product, is left unchecked.

    `images` is either a dict of scan id to photo bytes, or a function that fetches one
    photo by scan id. A function is called only for scans that have products to read.
    """
    fetch = images if callable(images) else None
    by_stage: Dict[str, Dict[str, Any]] = {}
    groups: List[List[Tuple[Dict[str, Any], Dict[str, Any], Any, Box]]] = []
    for payload in payloads or []:
        stage = str(payload.get("stage") or "scan")
        section = str(payload.get("section") or "")
        bucket = by_stage.setdefault(
            stage, {"matched": [], "backend_misidentified": [], "not_read": [], "partial": [], "not_scanned": [], "labeled": []}
        )
        scan_id = payload.get("id")
        has_photo = fetch is not None or images.get(scan_id) is not None
        group: List[Tuple[Dict[str, Any], Dict[str, Any], Any, Box]] = []
        for item in payload.get("items") or []:
            upc = str(item.get("upc") or "")
            slot = str(item.get("on_shelf_position") or item.get("pos") or "")
            if not upc or not slot or item.get("type") == "missing":
                continue
            row = {
                "section": section,
                "slot": slot,
                "product": item.get("label") or "",
                "backend_upc": upc,
                "barcode": "",
                "scan_id": payload.get("id"),
                "item_id": item.get("id"),
            }
            box = box_of(item)
            if not has_photo or box is None:
                bucket["not_read"].append(row)
                continue
            group.append((bucket, row, scan_id, box))
        if group:
            groups.append(group)
    chosen, skipped = _across_bays(groups, MAX_READS)
    for bucket, row, _scan_id, _box in skipped:
        bucket["not_scanned"].append(row)

    judged = _judge_chosen(chosen, images, fetch, reader, name_reader, catalog)
    for (bucket, row, _scan_id, _box), (found, printed_text) in zip(chosen, judged):
        _record(bucket, row, found, printed_text, catalog)
    reads = len(chosen)

    stages = {}
    for stage, bucket in by_stage.items():
        stages[stage] = {
            "matched": len(bucket["matched"]),
            "backend_misidentified": len(bucket["backend_misidentified"]),
            "not_read": len(bucket["not_read"]),
            "partial": len(bucket["partial"]),
            "not_scanned": len(bucket["not_scanned"]),
            "checked": len(bucket["matched"]) + len(bucket["backend_misidentified"]) + len(bucket["not_read"]) + len(bucket["partial"]),
            "mismatch_items": bucket["backend_misidentified"][:300],
            "match_items": bucket["matched"][:50],
            "partial_items": bucket["partial"][:300],
            "labeled_items": bucket["labeled"][:500],
        }
    return {"status": "ready", "reads": reads, "by_stage": stages}


def _safely(reader: Reader, image: bytes, box: Box) -> Optional[str]:
    try:
        return reader(image, box)
    except Exception:
        return None


def _crop(image_bytes: bytes, box: Box):
    from PIL import Image

    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    x0, y0, x1, y1 = box
    if max(x0, y0, x1, y1) <= 1.5:
        x0, x1 = x0 * image.width, x1 * image.width
        y0, y1 = y0 * image.height, y1 * image.height
    # Some stored scans put the pair in (y, x) order. Swap when that is the pair that fits.
    if max(y0, y1) > image.height or max(x0, x1) > image.width:
        if max(y0, y1) <= image.width and max(x0, x1) <= image.height:
            x0, y0, x1, y1 = y0, x0, y1, x1
    pad = 8
    left = max(0, int(min(x0, x1)) - pad)
    top = max(0, int(min(y0, y1)) - pad)
    right = min(image.width, int(max(x0, x1)) + pad)
    bottom = min(image.height, int(max(y0, y1)) + pad)
    if right - left < 8 or bottom - top < 8:
        return None
    crop = image.crop((left, top, right, bottom))
    if crop.width < 160:
        crop = crop.resize((crop.width * 3, crop.height * 3))
    return crop


def _for_reading_text(crop):
    from PIL import ImageOps

    text = ImageOps.autocontrast(crop.convert("L"))
    if text.width < 600:
        scale = 600 / text.width
        text = text.resize((600, max(1, int(text.height * scale))))
    return text


def _read_tesseract(image) -> Optional[str]:
    if not name_reader_name():
        return None
    with tempfile.NamedTemporaryFile(suffix=".png") as handle:
        image.save(handle, format="PNG")
        handle.flush()
        result = subprocess.run(
            ["tesseract", handle.name, "stdout", "--psm", "6", "-l", "eng"],
            capture_output=True,
            timeout=8,
        )
    text = result.stdout.decode("utf-8", "replace").strip()
    return text or None


def _vision_binary() -> Optional[Path]:
    source = Path(__file__).with_name("vision_ocr.swift")
    binary = Path(__file__).resolve().parents[2] / "data" / "vision-ocr"
    if not source.exists() or not shutil.which("swiftc"):
        return None
    if not binary.exists() or binary.stat().st_mtime < source.stat().st_mtime:
        binary.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["swiftc", "-O", "-o", str(binary), str(source)], timeout=120)
    return binary if binary.exists() else None


def _read_vision(image, hints: Optional[List[str]] = None) -> Optional[str]:
    binary = _vision_binary()
    if binary is None:
        return None
    with tempfile.NamedTemporaryFile(suffix=".png") as handle:
        image.save(handle, format="PNG")
        handle.flush()
        command = [str(binary), handle.name]
        if hints:
            command.extend(hints[:60])
        result = subprocess.run(command, capture_output=True, timeout=8)
    text = result.stdout.decode("utf-8", "replace").strip()
    return text or None


def _read_pyzbar(crop) -> Optional[str]:
    from pyzbar.pyzbar import decode

    for symbol in decode(crop) or []:
        text = symbol.data.decode("utf-8", errors="ignore").strip()
        if digits(text):
            return text
    return None


def _zxing_available() -> bool:
    """zxing-cpp ships its own native code, so it runs on servers where zbar is not installed."""
    try:
        import zxingcpp  # noqa: F401
        return True
    except Exception:
        return False


def _rapidocr_available() -> bool:
    """RapidOCR ships its own models and runtime, so it runs where tesseract is not installed."""
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def _read_zxing(crop) -> Optional[str]:
    import zxingcpp

    for symbol in zxingcpp.read_barcodes(crop.convert("RGB")) or []:
        text = str(getattr(symbol, "text", "") or "").strip()
        if digits(text):
            return text
    return None


_RAPIDOCR_ENGINE = None
_RAPIDOCR_LOCK = threading.Lock()


def _read_rapidocr(image) -> Optional[str]:
    global _RAPIDOCR_ENGINE
    if not _rapidocr_available():
        return None
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR

    with _RAPIDOCR_LOCK:
        if _RAPIDOCR_ENGINE is None:
            _RAPIDOCR_ENGINE = RapidOCR()
    result, _ = _RAPIDOCR_ENGINE(np.array(image.convert("RGB")))
    lines = [str(item[1]) for item in (result or []) if len(item) > 1 and item[1]]
    text = " ".join(lines).strip()
    return text or None


def _read_zbarimg(crop) -> Optional[str]:
    with tempfile.NamedTemporaryFile(suffix=".png") as handle:
        crop.save(handle, format="PNG")
        handle.flush()
        result = subprocess.run(
            ["zbarimg", "--raw", "-q", handle.name],
            capture_output=True,
            text=True,
            timeout=8,
        )
    for line in (result.stdout or "").splitlines():
        if digits(line):
            return line.strip()
    return None
