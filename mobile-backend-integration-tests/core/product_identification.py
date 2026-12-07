"""Compare a barcode read from a stored scan photo with the UPC the backend saved.

The photo and the product boxes come from the scan that was already taken, so the
check works for older tasks as long as that photo is still available.
"""

import io
import shutil
import ssl
import subprocess
import tempfile
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

Box = Tuple[float, float, float, float]
Reader = Callable[[bytes, Box], Optional[str]]

# One task can have hundreds of facings. Reading every crop makes the page wait.
MAX_READS = 40


def digits(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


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


def reader_name() -> str:
    """Which barcode reader this machine can run. Empty when none is installed."""
    try:
        import pyzbar.pyzbar  # noqa: F401
        return "pyzbar"
    except Exception:
        pass
    if shutil.which("zbarimg"):
        return "zbarimg"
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
    raise RuntimeError("No barcode reader is installed")


def compare_identifications(
    payloads: List[Dict[str, Any]],
    images: Dict[Any, Optional[bytes]],
    reader: Reader = read_barcode,
) -> Dict[str, Any]:
    """Judge each product the scan already labeled.

    A readable barcode is the package itself. It matches the backend, or the backend
    label does not match the package. A crop with no readable code is left unchecked.
    """
    reads = 0
    by_stage: Dict[str, Dict[str, Any]] = {}
    for payload in payloads or []:
        stage = str(payload.get("stage") or "scan")
        section = str(payload.get("section") or "")
        bucket = by_stage.setdefault(stage, {"matched": [], "backend_misidentified": [], "not_read": []})
        image = images.get(payload.get("id"))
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
            }
            box = box_of(item)
            if image is None or box is None or reads >= MAX_READS:
                bucket["not_read"].append(row)
                continue
            reads += 1
            found = reader(image, box)
            if not found:
                bucket["not_read"].append(row)
                continue
            row["barcode"] = found
            if codes_match(upc, found):
                bucket["matched"].append(row)
            else:
                bucket["backend_misidentified"].append(row)

    stages = {}
    for stage, bucket in by_stage.items():
        stages[stage] = {
            "matched": len(bucket["matched"]),
            "backend_misidentified": len(bucket["backend_misidentified"]),
            "not_read": len(bucket["not_read"]),
            "checked": len(bucket["matched"]) + len(bucket["backend_misidentified"]) + len(bucket["not_read"]),
            "mismatch_items": bucket["backend_misidentified"][:200],
            "match_items": bucket["matched"][:50],
        }
    return {"status": "ready", "reads": reads, "by_stage": stages}


def _crop(image_bytes: bytes, box: Box):
    from PIL import Image

    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    x0, y0, x1, y1 = box
    if max(x0, y0, x1, y1) <= 1.5:
        x0, x1 = x0 * image.width, x1 * image.width
        y0, y1 = y0 * image.height, y1 * image.height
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


def _read_pyzbar(crop) -> Optional[str]:
    from pyzbar.pyzbar import decode

    for symbol in decode(crop) or []:
        text = symbol.data.decode("utf-8", errors="ignore").strip()
        if digits(text):
            return text
    return None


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
