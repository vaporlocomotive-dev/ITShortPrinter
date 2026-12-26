# RUN THIS N AMOUNT OF TIMES
import sys
from unittest.mock import NonCallableMock

from status import *
from cache import get_accounts
from config import get_default_text_model
from config import get_verbose
from classes.Tts import TTS
from classes.Twitter import Twitter
from classes.YouTube import YouTube
from llm_provider import select_model
from post_bridge_integration import maybe_crosspost_youtube_short


def _find_account(accounts, account_id: str) -> dict | None:
    if not isinstance(accounts, list):
        return None
    for acc in accounts:
        if isinstance(acc, dict) and acc.get("id") == account_id:
            return acc
    return None


def _close_twitter_browser(twitter) -> None:
    quit_fn = getattr(twitter, "quit", None)
    if callable(quit_fn) and not (
        isinstance(quit_fn, NonCallableMock)
        and "quit" not in getattr(twitter, "__dict__", {})
    ):
        quit_fn()
        return
    browser = getattr(twitter, "browser", None)
    browser_quit = getattr(browser, "quit", None)
    if callable(browser_quit):
        browser_quit()


def main():
    """Main function to post content to Twitter or upload videos to YouTube.

    This function determines its operation based on command-line arguments:
    - If the purpose is "twitter", it initializes a Twitter account and posts a message.
    - If the purpose is "youtube", it initializes a YouTube account, generates a video with TTS, and uploads it.

    Command-line arguments:
        sys.argv[1]: A string indicating the purpose, either "twitter" or "youtube".
        sys.argv[2]: A string representing the account UUID.

    The function also handles verbose output based on user settings and reports success or errors as appropriate.

    Args:
        None. The function uses command-line arguments accessed via sys.argv.

    Returns:
        None. The function performs operations based on the purpose and account UUID and does not return any value."""
    if len(sys.argv) < 3:
        error("Usage: cron.py <twitter|youtube> <account_id> [model]")
        sys.exit(1)

    purpose = str(sys.argv[1]).strip()
    account_id = str(sys.argv[2]).strip()
    model = str(sys.argv[3]).strip() if len(sys.argv) > 3 and str(sys.argv[3]).strip() else None

    if purpose not in {"twitter", "youtube"}:
        error("Invalid Purpose, exiting...")
        sys.exit(1)

    if not account_id:
        error("Account UUID cannot be empty.")
        sys.exit(1)

    accounts = get_accounts(purpose)
    acc = _find_account(accounts, account_id)
    if acc is None:
        error(f"Account UUID not found for {purpose}: {account_id}")
        sys.exit(1)

    selected_model = model or get_default_text_model()
    if selected_model:
        select_model(selected_model)
    else:
        error("No default text model configured. Set text_provider/hermes_model or pass a model explicitly.")
        sys.exit(1)

    verbose = get_verbose()

    if purpose == "twitter":
        missing = [k for k in ("id", "nickname", "firefox_profile", "topic") if not acc.get(k)]
        if missing:
            error(f"Twitter account {account_id} is missing required fields: {', '.join(missing)}")
            sys.exit(1)
        if verbose:
            info("Initializing Twitter...")
        twitter = Twitter(
            acc["id"],
            acc["nickname"],
            acc["firefox_profile"],
            acc["topic"]
        )
        try:
            twitter.post()
            if verbose:
                success("Done posting.")
        finally:
            _close_twitter_browser(twitter)
    elif purpose == "youtube":
        missing = [k for k in ("id", "nickname", "niche", "language") if not acc.get(k)]
        if missing:
            error(f"YouTube account {account_id} is missing required fields: {', '.join(missing)}")
            sys.exit(1)
        tts = TTS()
        if verbose:
            info("Initializing YouTube...")
        youtube = YouTube.for_api_upload(
            account_uuid=acc["id"],
            account_nickname=acc["nickname"],
            niche=acc["niche"],
            language=acc["language"],
        )
        youtube.generate_video(tts)
        upload_success = youtube.upload_video()
        if upload_success:
            if verbose:
                success("Uploaded Short.")
            metadata = youtube.metadata if isinstance(getattr(youtube, "metadata", None), dict) else {}
            maybe_crosspost_youtube_short(
                video_path=youtube.video_path,
                title=metadata.get("title", ""),
                interactive=False,
            )
        else:
            warning("YouTube upload failed. Skipping Post Bridge cross-post.")

if __name__ == "__main__":
    main()
