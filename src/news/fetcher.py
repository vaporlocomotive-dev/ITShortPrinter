from __future__ import annotations

import codecs
import html
import re
import time
from urllib.parse import urljoin
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from utils import DEFAULT_MAX_HTTP_BYTES, safe_urlopen_read, validate_http_url


_ILLEGAL_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_UNSUPPORTED_XML_ENTITY_RE = re.compile(
    r"&(?!amp;|lt;|gt;|apos;|quot;|#[0-9]+;|#x[0-9a-fA-F]+;)"
)
_XML_ENCODING_RE = re.compile(
    r'<\?xml[^>]*?\bencoding\s*=\s*["\']([^"\']+)["\']',
    flags=re.IGNORECASE,
)


def _decode_xml_bytes(raw_bytes: bytes) -> str:
    if raw_bytes.startswith(codecs.BOM_UTF8):
        return raw_bytes.decode("utf-8-sig", errors="replace")
    if raw_bytes.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return raw_bytes.decode("utf-32", errors="replace")
    if raw_bytes.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw_bytes.decode("utf-16", errors="replace")

    prolog = raw_bytes[:512].decode("ascii", errors="ignore")
    match = _XML_ENCODING_RE.search(prolog)
    if match:
        declared = match.group(1).strip()
        try:
            codec = codecs.lookup(declared)
            if getattr(codec, "_is_text_encoding", True):
                return raw_bytes.decode(codec.name, errors="replace")
        except (LookupError, UnicodeError):
            pass

    return raw_bytes.decode("utf-8", errors="replace")


def _escape_unsupported_xml_entities(xml_text: str) -> str:
    cleaned = _ILLEGAL_XML_CTRL_RE.sub("", str(xml_text or "")).lstrip("\ufeff \t\r\n")
    out: list[str] = []
    pos = 0
    length = len(cleaned)
    while pos < length:
        cdata_start = cleaned.find("<![CDATA[", pos)
        if cdata_start == -1:
            out.append(_UNSUPPORTED_XML_ENTITY_RE.sub("&amp;", cleaned[pos:]))
            break
        cdata_end = cleaned.find("]]>", cdata_start + 9)
        if cdata_end == -1:
            out.append(_UNSUPPORTED_XML_ENTITY_RE.sub("&amp;", cleaned[pos:]))
            break
        if cdata_start > pos:
            out.append(_UNSUPPORTED_XML_ENTITY_RE.sub("&amp;", cleaned[pos:cdata_start]))
        out.append(cleaned[cdata_start : cdata_end + 3])
        pos = cdata_end + 3
    return "".join(out)


def _atom_entry_link(item: ET.Element) -> str:
    links = item.findall("{http://www.w3.org/2005/Atom}link")
    if not links:
        links = item.findall("link")
    fallback = ""
    for link_el in links:
        href = (link_el.attrib.get("href") or "").strip()
        if not href:
            continue
        rel = (link_el.attrib.get("rel") or "alternate").strip().lower()
        if rel == "alternate":
            return href
        if not fallback:
            fallback = href
    return fallback


def _text(element: ET.Element | None, default: str = "", *, unescape: bool = True) -> str:
    if element is None:
        return default
    text = "".join(element.itertext()).strip()
    if not text:
        return default
    return html.unescape(text) if unescape else text


def _child_text(
    element: ET.Element,
    local_name: str,
    default: str = "",
    *,
    unescape: bool = True,
) -> str:
    return _text(element.find(local_name), unescape=unescape) or _text(
        element.find(f"{{http://www.w3.org/2005/Atom}}{local_name}"),
        default,
        unescape=unescape,
    )


def _parse_date(raw: str) -> str | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).isoformat()
    except Exception:
        return raw


def parse_rss(xml_text: str, source_id: str, source_name: str, source_tier: str, base_url: str = "") -> list[dict]:
    root = ET.fromstring(_escape_unsupported_xml_entities(xml_text))
    items = root.findall(".//item")
    if not items:
        items = root.findall(".//{http://www.w3.org/2005/Atom}entry")

    articles = []
    fetched_at = datetime.now(timezone.utc).isoformat()
    for item in items:
        title = _child_text(item, "title")
        link = _child_text(item, "link", unescape=False)
        if not link:
            link = _atom_entry_link(item)
        if link:
            raw_link = link.strip()
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_link):
                continue
            link = urljoin(base_url, raw_link)
            try:
                validate_http_url(link)
            except ValueError:
                continue
        excerpt = _child_text(item, "description") or _child_text(item, "summary") or _child_text(item, "content")
        published = _child_text(item, "pubDate") or _child_text(item, "published") or _child_text(item, "updated")

        if not title or not link:
            continue

        articles.append(
            {
                "source_id": source_id,
                "source_name": source_name,
                "source_tier": source_tier,
                "language": "unknown",
                "title": title,
                "url": link,
                "canonical_url": link,
                "published_at": _parse_date(published),
                "fetched_at": fetched_at,
                "author": None,
                "raw_excerpt": excerpt,
            }
        )
    return articles


def fetch_rss(
    url: str,
    source_id: str,
    source_name: str,
    source_tier: str,
    timeout: int = 20,
    max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
) -> list[dict]:
    raw_bytes, final_url = safe_urlopen_read(
        url,
        headers={"User-Agent": "PersonalTechNewsBot/0.1 (+local personal use)"},
        timeout=timeout,
        max_bytes=max_bytes,
    )
    xml_text = _decode_xml_bytes(raw_bytes)
    time.sleep(1)
    return parse_rss(
        xml_text,
        source_id=source_id,
        source_name=source_name,
        source_tier=source_tier,
        base_url=final_url,
    )
