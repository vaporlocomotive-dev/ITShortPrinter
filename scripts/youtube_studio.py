from __future__ import annotations

import shutil
import re
import time
import unicodedata
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

EXPECTED_YOUTUBE_CHANNEL_ID = ""
EXPECTED_YOUTUBE_CHANNEL_NAME = ""
SHORTS_CONTENT_URL = "https://studio.youtube.com/videos/short"
UPLOAD_URL = "https://www.youtube.com/upload"
HEX_UUID_TITLE_RE = re.compile(
    r"^(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{8}[- ][0-9a-fA-F]{4}[- ][0-9a-fA-F]{4}[- ][0-9a-fA-F]{4}[- ][0-9a-fA-F]{12})(?:\.[A-Za-z0-9]+)?$"
)
INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
PUBLIC_PUBLISH_LABELS = ("게시", "Publish")
WINDOWS_RESERVED_FILENAME_STEMS = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

VISIBILITY_OPTIONS = {
    "public": {
        "radio": "PUBLIC",
        "labels": ("공개", "Public"),
        "log": "PUBLIC",
    },
    "unlisted": {
        "radio": "UNLISTED",
        "labels": ("일부 공개", "Unlisted"),
        "log": "UNLISTED",
    },
}


def clean_title(value: str) -> str:
    title = re.sub(r"\s+", " ", (value or "")).strip()
    if is_hex_uuid_title(title):
        return ""
    return title[:95]


def is_hex_uuid_title(value: str) -> bool:
    compact = re.sub(r"\s+", " ", (value or "")).strip()
    return bool(HEX_UUID_TITLE_RE.match(compact))


def safe_video_filename(title: str, suffix: str = ".mp4") -> str:
    normalized = unicodedata.normalize("NFC", clean_title(title))
    normalized = INVALID_FILENAME_CHARS_RE.sub(" ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip(" .")
    if len(normalized) > 90:
        normalized = normalized[:90].rstrip(" .")
    if not normalized or is_hex_uuid_title(normalized):
        raise ValueError("A human-readable non-hex video title is required for the upload filename")
    first_part, *rest_parts = normalized.split(".", 1)
    if first_part.rstrip(" .").upper() in WINDOWS_RESERVED_FILENAME_STEMS:
        suffix_part = f".{rest_parts[0]}" if rest_parts else ""
        normalized = f"{first_part.rstrip(' .')}_{suffix_part}"[:90].rstrip(" .")
    return f"{normalized}{suffix}"


def prepare_upload_video_file(video_path: str, title: str, staging_dir: str | Path) -> str:
    """Copy the MP4 to a title-based filename so YouTube cannot prefill a UUID title."""
    source = Path(video_path)
    if not source.exists():
        raise FileNotFoundError(f"Upload video not found: {source}")
    staging = Path(staging_dir)
    staging.mkdir(parents=True, exist_ok=True)
    target = staging / safe_video_filename(title, source.suffix or ".mp4")
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)
    return str(target.resolve())


def studio_channel_url(channel_id: str = "") -> str:
    if channel_id:
        return f"https://studio.youtube.com/channel/{channel_id}"
    return "https://studio.youtube.com"


def studio_upload_url(channel_id: str = "") -> str:
    if channel_id:
        return f"https://studio.youtube.com/channel/{channel_id}/videos/upload"
    return "https://studio.youtube.com/videos/upload"


def clean_description(value: str) -> str:
    return (value or "").strip()[:4500]


def body_text(driver) -> str:
    return driver.find_element(By.TAG_NAME, "body").text


def has_identity_verification_gate(text: str) -> bool:
    lowered = (text or "").lower()
    return "본인 인증" in (text or "") or "verify it's you" in lowered or "verify your identity" in lowered


def verify_expected_studio_channel(
    driver,
    expected_channel_id: str = EXPECTED_YOUTUBE_CHANNEL_ID,
    expected_channel_name: str = EXPECTED_YOUTUBE_CHANNEL_NAME,
) -> None:
    expected_channel_id = (expected_channel_id or "").strip()
    expected_channel_name = (expected_channel_name or "").strip()
    if not expected_channel_id and not expected_channel_name:
        raise RuntimeError(
            "Expected YouTube Studio channel ID or name is required; refusing unverified Studio action"
        )

    text = body_text(driver)
    parsed_url = urlparse(str(getattr(driver, "current_url", "") or ""))
    is_studio_host = (
        parsed_url.scheme.lower() == "https"
        and (parsed_url.hostname or "").lower() == "studio.youtube.com"
    )
    path_segments = [segment for segment in (parsed_url.path or "").split("/") if segment]
    exact_channel_segment = (
        len(path_segments) >= 2
        and path_segments[0] == "channel"
        and path_segments[1] == expected_channel_id
    )
    active_channel_name = bool(expected_channel_name) and expected_channel_name in text
    active_channel_id = bool(expected_channel_id) and is_studio_host and exact_channel_segment
    print("ACTIVE_EXPECTED_CHANNEL_NAME=", active_channel_name, flush=True)
    print("ACTIVE_EXPECTED_CHANNEL_ID=", active_channel_id, flush=True)
    if has_identity_verification_gate(text):
        raise RuntimeError("YouTube Studio identity verification is still visible; aborting upload")
    if not is_studio_host:
        raise RuntimeError(
            f"Active browser URL is not studio.youtube.com ({parsed_url.geturl()!r}); aborting upload"
        )
    if expected_channel_id and not active_channel_id:
        raise RuntimeError(
            f"Active Studio channel is not the expected channel "
            f"({expected_channel_id}); aborting upload"
        )
    if expected_channel_name and not active_channel_name:
        raise RuntimeError(
            f"Active Studio channel text does not include expected channel name "
            f"({expected_channel_name}); aborting upload"
        )


def visible(element) -> bool:
    try:
        return element.is_displayed()
    except Exception:
        return False


def click_js(driver, element) -> None:
    driver.execute_script(
        'arguments[0].scrollIntoView({block:"center", inline:"center"});',
        element,
    )
    time.sleep(0.2)
    driver.execute_script("arguments[0].click();", element)


def _xpath_literal(value: str) -> str:
    if '"' not in value:
        return f'"{value}"'
    if "'" not in value:
        return f"'{value}'"
    parts = value.split('"')
    return "concat(" + ', \'"\', '.join(f'"{part}"' for part in parts) + ")"


def click_if_text(driver, texts: Iterable[str], timeout: int = 5) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        for text in texts:
            literal = _xpath_literal(str(text))
            elements = driver.find_elements(
                By.XPATH,
                f"//*[normalize-space()={literal} or contains(normalize-space(),{literal})]",
            )
            for element in elements:
                try:
                    if visible(element):
                        click_js(driver, element)
                        return True
                except Exception:
                    pass
        time.sleep(0.3)
    return False


def wait_click(driver, by, selector: str, timeout: int = 180):
    element = WebDriverWait(driver, timeout).until(
        EC.element_to_be_clickable((by, selector))
    )
    click_js(driver, element)
    return element


def set_textbox(element, value: str) -> None:
    # YouTube's contenteditable fields often ignore Ctrl+A/send_keys updates
    # for title changes. Use insertText + input/change events so Studio enables Save
    # and does not keep the filename/UUID prefill as the published title.
    script = """
        const el = arguments[0], value = arguments[1];
        el.scrollIntoView({block: "center"});
        el.focus();
        const selection = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(el);
        selection.removeAllRanges();
        selection.addRange(range);
        document.execCommand("insertText", false, value);
        el.dispatchEvent(new InputEvent("beforeinput", {bubbles:true, composed:true, inputType:"insertText", data:value}));
        el.dispatchEvent(new InputEvent("input", {bubbles:true, composed:true, inputType:"insertText", data:value}));
        el.dispatchEvent(new Event("change", {bubbles:true, composed:true}));
        el.blur();
        return el.innerText;
    """
    try:
        actual = element.parent.execute_script(script, element, value)
        if re.sub(r"\s+", " ", actual or "").strip() == re.sub(r"\s+", " ", value or "").strip():
            return
    except Exception:
        pass

    try:
        element.click()
        time.sleep(0.3)
        element.send_keys(Keys.ESCAPE)
    except Exception:
        pass
    element.send_keys(Keys.CONTROL, "a")
    time.sleep(0.1)
    element.send_keys(Keys.BACKSPACE)
    time.sleep(0.1)
    element.send_keys(value)
    time.sleep(0.2)
    try:
        element.send_keys(Keys.ESCAPE)
    except Exception:
        pass


def wait_for_upload_textboxes(driver, timeout: int = 180) -> list:
    WebDriverWait(driver, timeout).until(
        lambda active_driver: len(active_driver.find_elements(By.ID, "textbox")) >= 2
    )
    time.sleep(5)
    return driver.find_elements(By.ID, "textbox")


def fill_upload_metadata(driver, title: str, description: str) -> None:
    expected_title = re.sub(r"\s+", " ", str(title or "")).strip()
    if not expected_title or is_hex_uuid_title(expected_title):
        raise ValueError("Refusing to upload with an empty or UUID/hex-like title")
    textboxes = wait_for_upload_textboxes(driver)
    set_textbox(textboxes[0], expected_title)
    set_textbox(textboxes[-1], description)
    actual_title = re.sub(r"\s+", " ", textboxes[0].text or "").strip()
    if actual_title != expected_title:
        raise RuntimeError(
            f"Upload title field did not persist: expected={expected_title!r}, actual={actual_title!r}"
        )


def select_not_made_for_kids(driver) -> None:
    try:
        not_kids = driver.find_element(By.NAME, "VIDEO_MADE_FOR_KIDS_NOT_MFK")
        click_js(driver, not_kids)
    except Exception:
        click_if_text(
            driver,
            ("아니요, 아동용이 아닙니다", "No, it's not made for kids"),
            timeout=5,
        )
    time.sleep(1)


def log_next_button_timeout(driver, rank: int, step: int, screen_dir) -> None:
    debug_shot = str(screen_dir / f"upload_rank{rank}_next_timeout_step{step}.png")
    try:
        driver.save_screenshot(debug_shot)
        body_debug = body_text(driver).replace("\n", " | ")[:3000]
        print(f"UPLOAD_{rank}_NEXT_TIMEOUT_SCREEN={debug_shot}", flush=True)
        print(f"UPLOAD_{rank}_NEXT_TIMEOUT_BODY={body_debug}", flush=True)
        buttons_debug = []
        for button in driver.find_elements(
            By.CSS_SELECTOR,
            "ytcp-button, tp-yt-paper-button, button",
        )[:40]:
            try:
                buttons_debug.append(
                    (
                        button.get_attribute("id"),
                        button.text,
                        button.get_attribute("aria-disabled"),
                        button.get_attribute("disabled"),
                        button.is_displayed(),
                    )
                )
            except Exception:
                pass
        print(f"UPLOAD_{rank}_BUTTONS_DEBUG={buttons_debug}", flush=True)
    except Exception as debug_exc:
        print(f"UPLOAD_{rank}_DEBUG_FAILED={debug_exc}", flush=True)


def advance_upload_steps(
    driver,
    rank: int,
    count: int = 3,
    timeout: int = 180,
    screen_dir=None,
) -> None:
    for step in range(count):
        try:
            wait_click(driver, By.ID, "next-button", timeout=timeout)
        except Exception:
            if screen_dir is not None:
                log_next_button_timeout(driver, rank, step + 1, screen_dir)
            raise
        print(f"UPLOAD_{rank}_NEXT_{step + 1}", flush=True)
        time.sleep(3)


def visibility_config(visibility: str) -> dict:
    try:
        return VISIBILITY_OPTIONS[visibility]
    except KeyError as exc:
        raise ValueError(f"Unsupported visibility: {visibility}") from exc


def select_visibility(driver, visibility: str, timeout: int = 10) -> bool:
    config = visibility_config(visibility)
    radio_selector = f'tp-yt-paper-radio-button[name="{config["radio"]}"]'
    radios = driver.find_elements(By.CSS_SELECTOR, radio_selector)
    if radios:
        click_js(driver, radios[0])
        time.sleep(1)
        return radios[0].get_attribute("aria-checked") == "true"

    if click_if_text(driver, config["labels"], timeout=timeout):
        time.sleep(1)
        radios = driver.find_elements(By.CSS_SELECTOR, radio_selector)
        return bool(radios) and radios[0].get_attribute("aria-checked") == "true"

    labels = driver.find_elements(By.XPATH, '//*[@id="radioLabel"]')
    print("VISIBILITY_LABELS=", [label.text for label in labels], flush=True)
    for label in labels:
        if any(option in label.text for option in config["labels"]):
            click_js(driver, label)
            time.sleep(1)
            radios = driver.find_elements(By.CSS_SELECTOR, radio_selector)
            return bool(radios) and radios[0].get_attribute("aria-checked") == "true"
    return False


def go_to_visibility_step(driver, visibility: str, max_steps: int = 5) -> bool:
    config = visibility_config(visibility)
    radio_selector = f'tp-yt-paper-radio-button[name="{config["radio"]}"]'
    for _ in range(max_steps):
        if driver.find_elements(By.CSS_SELECTOR, radio_selector):
            return True
        next_buttons = driver.find_elements(By.ID, "next-button")
        if (
            next_buttons
            and visible(next_buttons[0])
            and next_buttons[0].get_attribute("aria-disabled") != "true"
        ):
            click_js(driver, next_buttons[0])
            time.sleep(3)
        else:
            time.sleep(2)
    return bool(driver.find_elements(By.CSS_SELECTOR, radio_selector))


def select_visibility_radio(driver, visibility: str) -> bool:
    config = visibility_config(visibility)
    radio = WebDriverWait(driver, 60).until(
        EC.presence_of_element_located(
            (By.CSS_SELECTOR, f'tp-yt-paper-radio-button[name="{config["radio"]}"]')
        )
    )
    click_js(driver, radio)
    time.sleep(1)
    if radio.get_attribute("aria-checked") != "true":
        for child_selector in ("#radioContainer", "#radioLabel"):
            try:
                child = radio.find_element(By.CSS_SELECTOR, child_selector)
                click_js(driver, child)
                time.sleep(0.8)
                if radio.get_attribute("aria-checked") == "true":
                    break
            except Exception:
                pass
    return radio.get_attribute("aria-checked") == "true"


def click_publish_or_done(
    driver,
    debug_label: str,
    retry_delay: int = 0,
    attempts: int = 1,
    allowed_labels: tuple[str, ...] | None = None,
) -> bool:
    default_labels = ("게시", "Publish", "저장", "Save")
    label_filter = tuple(allowed_labels) if allowed_labels is not None else None
    matched_labels = default_labels if label_filter is None else label_filter
    candidates = []
    for attempt in range(max(1, attempts)):
        if retry_delay and attempt > 0:
            time.sleep(retry_delay)

        candidates = []
        done_buttons = driver.find_elements(By.ID, "done-button")
        if label_filter is not None:
            done_buttons = [
                button
                for button in done_buttons
                if (getattr(button, "text", "") or "").strip() in label_filter
            ]
        candidates.extend(done_buttons)
        candidates.extend(
            [
                button
                for button in driver.find_elements(
                    By.CSS_SELECTOR,
                    "ytcp-button, tp-yt-paper-button, button",
                )
                if (getattr(button, "text", "") or "").strip() in matched_labels
            ]
        )

        for button in candidates:
            try:
                if (
                    visible(button)
                    and button.get_attribute("aria-disabled") != "true"
                    and button.get_attribute("disabled") is None
                ):
                    click_js(driver, button)
                    return True
            except Exception:
                continue

    debug_rows = []
    for button in candidates:
        try:
            debug_rows.append(
                (
                    button.get_attribute("id"),
                    button.text,
                    button.get_attribute("aria-disabled"),
                    button.get_attribute("disabled"),
                )
            )
        except Exception:
            debug_rows.append(("<stale>", "", None, None))
    print(f"{debug_label}_BUTTONS_DEBUG=", debug_rows, flush=True)
    return False


def capture_video_url(driver) -> str | None:
    match = re.search(r"https://youtube\.com/shorts/[A-Za-z0-9_-]+", body_text(driver))
    if match:
        return match.group(0)

    anchors = driver.find_elements(
        By.XPATH,
        '//a[contains(@href,"youtu.be/") or contains(@href,"youtube.com/watch") or contains(@href,"/shorts/")]',
    )
    for anchor in anchors:
        href = anchor.get_attribute("href")
        if href:
            return href
    return None


def read_opened_draft_title(driver) -> str | None:
    """Best-effort read of the opened Studio edit dialog title textbox."""
    selectors = (
        (By.CSS_SELECTOR, "ytcp-video-title #textbox, ytcp-video-title [contenteditable='true']"),
        (By.ID, "textbox"),
    )
    for by, selector in selectors:
        try:
            elements = driver.find_elements(by, selector)
            if not isinstance(elements, (list, tuple)):
                elements = list(elements)
        except Exception:
            continue
        if not elements:
            continue
        element = elements[0]
        raw_text = getattr(element, "text", "")
        text = re.sub(r"\s+", " ", raw_text).strip() if isinstance(raw_text, str) else ""
        if not text:
            try:
                script_text = driver.execute_script(
                    "return (arguments[0].innerText || arguments[0].textContent || '').trim();",
                    element,
                )
            except Exception:
                script_text = ""
            if isinstance(script_text, str):
                text = re.sub(r"\s+", " ", script_text).strip()
        if text:
            return text
    return None


def capture_latest_video_url_from_shorts_page(driver) -> str | None:
    driver.get(SHORTS_CONTENT_URL)
    time.sleep(8)
    anchors = driver.find_elements(
        By.XPATH,
        '//a[contains(@href,"/video/") or contains(@href,"watch")]',
    )
    for anchor in anchors:
        href = anchor.get_attribute("href")
        if href:
            return href
    return None


_DRAFT_STATUS_LINES = frozenset({"초안", "draft"})
_DURATION_LINE_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
_STATUS_OR_BADGE_LINES = frozenset(
    {
        "초안", "draft", "공개", "public", "일부 공개", "unlisted",
        "비공개", "private", "예약", "scheduled",
    }
)


def _row_edit_draft_buttons(row) -> list:
    try:
        buttons = row.find_elements(
            By.CSS_SELECTOR,
            "ytcp-button, tp-yt-paper-button, button",
        )
    except Exception:
        return []
    matched = []
    for button in buttons:
        text = str(getattr(button, "text", "") or "").strip()
        if "초안 수정" in text or "edit draft" in text.lower():
            matched.append(button)
    return matched


def _row_is_actual_draft(row) -> bool:
    lines = [
        line.strip()
        for line in str(getattr(row, "text", "") or "").splitlines()
        if line.strip()
    ]
    if _row_edit_draft_buttons(row):
        return True
    non_draft_status = _STATUS_OR_BADGE_LINES - _DRAFT_STATUS_LINES
    if any(line.casefold() in non_draft_status for line in lines):
        return False
    return any(line.casefold() in _DRAFT_STATUS_LINES for line in lines)


def _row_title_line(lines: list[str]) -> str:
    if len(lines) >= 2:
        candidate = lines[1]
        if (
            candidate.casefold() not in _STATUS_OR_BADGE_LINES
            and not _DURATION_LINE_RE.match(candidate)
        ):
            return candidate
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.casefold() in _STATUS_OR_BADGE_LINES:
            continue
        if _DURATION_LINE_RE.match(stripped):
            continue
        return stripped
    return ""


def open_first_draft(driver) -> str | None:
    WebDriverWait(driver, 120).until(
        EC.presence_of_element_located((By.TAG_NAME, "ytcp-video-row"))
    )
    rows = driver.find_elements(By.TAG_NAME, "ytcp-video-row")
    draft_rows = [row for row in rows if _row_is_actual_draft(row)]
    if not draft_rows:
        return None

    row = draft_rows[0]
    lines = [line.strip() for line in str(getattr(row, "text", "") or "").splitlines() if line.strip()]
    title_line = _row_title_line(lines)
    ActionChains(driver).move_to_element(row).perform()
    time.sleep(1)

    buttons = _row_edit_draft_buttons(row)
    if not buttons:
        raise RuntimeError("No draft edit button found")

    click_js(driver, buttons[0])
    return title_line
