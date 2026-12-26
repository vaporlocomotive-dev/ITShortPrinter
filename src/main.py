import schedule
import subprocess
import sys
import threading

from art import *
from cache import *
from utils import *
from config import *
from status import *
from uuid import uuid4
from constants import *
from classes.Tts import TTS
from termcolor import colored
from classes.Twitter import Twitter
from classes.YouTube import YouTube
from prettytable import PrettyTable
from classes.Outreach import Outreach
from classes.AFM import AffiliateMarketing
from llm_provider import list_models, select_model, get_active_model
from news.collector import get_top_news
from post_bridge_integration import maybe_crosspost_youtube_short


_scheduler_lock = threading.Lock()
_scheduler_thread: threading.Thread | None = None
_scheduler_stop_event = threading.Event()


def _scheduler_loop(poll_interval: float = 1.0) -> None:
    while not _scheduler_stop_event.is_set():
        try:
            schedule.run_pending()
        except Exception as exc:
            error(f"Scheduled job loop error: {exc}")
        _scheduler_stop_event.wait(poll_interval)


def _ensure_scheduler_running(poll_interval: float = 1.0) -> threading.Thread:
    """Start a single guarded daemon thread running schedule.run_pending()."""
    global _scheduler_thread
    with _scheduler_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return _scheduler_thread
        _scheduler_stop_event.clear()
        thread = threading.Thread(
            target=_scheduler_loop,
            args=(poll_interval,),
            name="cron-scheduler",
            daemon=True,
        )
        thread.start()
        _scheduler_thread = thread
        return thread


def print_option_menu(options: list[str], title: str = "OPTIONS") -> None:
    """Print a numbered CLI menu."""
    info(f"\n============ {title} ============", False)

    for idx, option in enumerate(options):
        print(colored(f" {idx + 1}. {option}", "cyan"))

    info("=================================\n", False)


def prompt_numbered_option(options: list[str], prompt: str = "Select an option: ") -> int:
    """Prompt until the user selects a valid numbered option."""
    while True:
        print_option_menu(options)
        raw = input(prompt).strip()
        if raw == "":
            print("\n" * 100)
            print("Invalid input: Empty input is not allowed.")
            continue

        try:
            selected = int(raw)
        except ValueError as exc:
            print("\n" * 100)
            print(f"Invalid input: {exc}")
            continue

        if 1 <= selected <= len(options):
            return selected

        print("\n" * 100)
        print(f"Invalid input: choose a number from 1 to {len(options)}.")


def prompt_upload_and_crosspost(youtube: YouTube) -> None:
    """Prompt for YouTube upload and optional Post Bridge cross-post."""
    upload_to_yt = question("Do you want to upload this video to YouTube? (Yes/No): ")
    if upload_to_yt.strip().lower() != "yes":
        return

    upload_success = youtube.upload_video()
    if upload_success:
        metadata = youtube.metadata if isinstance(getattr(youtube, "metadata", None), dict) else {}
        maybe_crosspost_youtube_short(
            video_path=youtube.video_path,
            title=metadata.get("title", ""),
            interactive=True,
        )
    else:
        warning("YouTube upload failed. Skipping Post Bridge cross-post.")


def main():
    """Main entry point for the application, providing a menu-driven interface
    to manage YouTube, Twitter bots, Affiliate Marketing, and Outreach tasks.

    This function allows users to:
    1. Start the YouTube Shorts Automater to manage YouTube accounts, 
       generate and upload videos, and set up CRON jobs.
    2. Start a Twitter Bot to manage Twitter accounts, post tweets, and 
       schedule posts using CRON jobs.
    3. Manage Affiliate Marketing by creating pitches and sharing them via 
       Twitter accounts.
    4. Initiate an Outreach process for engagement and promotion tasks.
    5. Exit the application.

    The function continuously prompts users for input, validates it, and 
    executes the selected option until the user chooses to quit.

    Args:
        None

    Returns:
        None"""

    user_input = prompt_numbered_option(OPTIONS)

    # Start the selected option
    if user_input == 1:
        info("Starting YT Shorts Automater...")

        cached_accounts = get_accounts("youtube")

        if len(cached_accounts) == 0:
            warning("No accounts found in cache. Create one now?")
            user_input = question("Yes/No: ")

            if user_input.strip().lower() == "yes":
                generated_uuid = str(uuid4())

                success(f" => Generated ID: {generated_uuid}")
                nickname = question(" => Enter a nickname for this account: ")
                fp_profile = question(" => Enter the path to the Firefox profile: ")
                niche = question(" => Enter the account niche: ")
                language = question(" => Enter the account language: ")

                account_data = {
                    "id": generated_uuid,
                    "nickname": nickname,
                    "firefox_profile": fp_profile,
                    "niche": niche,
                    "language": language,
                    "videos": [],
                }

                add_account("youtube", account_data)

                success("Account configured successfully!")
        else:
            table = PrettyTable()
            table.field_names = ["ID", "UUID", "Nickname", "Niche"]

            for idx, account in enumerate(cached_accounts, start=1):
                table.add_row([
                    idx,
                    colored(str(account.get("id", "")), "cyan"),
                    colored(str(account.get("nickname", "")), "blue"),
                    colored(str(account.get("niche", "")), "green"),
                ])

            print(table)
            info("Type 'd' to delete an account.", False)

            user_input = question("Select an account to start (or 'd' to delete): ").strip()

            if user_input.lower() == "d":
                delete_input = question("Enter account number to delete: ").strip()
                account_to_delete = None

                for idx, account in enumerate(cached_accounts, start=1):
                    if str(idx) == delete_input:
                        account_to_delete = account
                        break

                if account_to_delete is None:
                    error("Invalid account selected. Please try again.", "red")
                else:
                    confirm = question(f"Are you sure you want to delete '{account_to_delete['nickname']}'? (Yes/No): ").strip().lower()

                    if confirm == "yes":
                        remove_account("youtube", account_to_delete["id"])
                        success("Account removed successfully!")
                    else:
                        warning("Account deletion canceled.", False)

                return

            selected_account = None

            for idx, account in enumerate(cached_accounts, start=1):
                if str(idx) == user_input:
                    selected_account = account
                    break

            if selected_account is None:
                error("Invalid account selected. Please try again.", "red")
                return
            else:
                youtube = YouTube.for_api_upload(
                    account_uuid=selected_account["id"],
                    account_nickname=selected_account["nickname"],
                    niche=selected_account["niche"],
                    language=selected_account["language"],
                )

                rem_temp_files()
                while True:
                    user_input = prompt_numbered_option(YOUTUBE_OPTIONS)

                    if user_input == 1:
                        tts = TTS()
                        top_news = get_top_news()
                        if not top_news:
                            warning("No ranked tech news found. Try again later or check RSS/network settings.")
                            continue

                        info("Selected top ranked news:", False)
                        print(colored(f" => {top_news.get('title', '')}", "cyan"))
                        print(colored(f" => Shorts Score: {top_news.get('shorts_score', 'N/A')}", "green"))
                        if top_news.get("url"):
                            print(colored(f" => Source: {top_news.get('url')}", "blue"))

                        youtube.generate_video_from_news(tts, top_news)
                        prompt_upload_and_crosspost(youtube)
                    elif user_input == 2:
                        tts = TTS()
                        youtube.generate_video(tts)
                        prompt_upload_and_crosspost(youtube)
                    elif user_input == 3:
                        videos = youtube.get_videos()

                        if len(videos) > 0:
                            videos_table = PrettyTable()
                            videos_table.field_names = ["ID", "Date", "Title"]

                            for idx, video in enumerate(videos, start=1):
                                if not isinstance(video, dict):
                                    continue
                                videos_table.add_row([
                                    idx,
                                    colored(str(video.get("date", "")), "blue"),
                                    colored(str(video.get("title", ""))[:60] + "...", "green")
                                ])

                            print(videos_table)
                        else:
                            warning(" No videos found.")
                    elif user_input == 4:
                        info("How often do you want to upload?")
                        user_input = prompt_numbered_option(
                            YOUTUBE_CRON_OPTIONS,
                            "Select an Option: ",
                        )

                        cron_script_path = os.path.join(ROOT_DIR, "src", "cron.py")
                        command = [
                            sys.executable,
                            cron_script_path,
                            "youtube",
                            selected_account["id"],
                            get_active_model() or "",
                        ]

                        def job():
                            subprocess.run(command, stdin=subprocess.DEVNULL)

                        if user_input == 1:
                            # Upload Once
                            schedule.every(1).day.do(job)
                            _ensure_scheduler_running()
                            success("Set up CRON Job.")
                        elif user_input == 2:
                            # Upload Twice a day
                            schedule.every().day.at("10:00").do(job)
                            schedule.every().day.at("16:00").do(job)
                            _ensure_scheduler_running()
                            success("Set up CRON Job.")
                        elif user_input == 3:
                            # Upload Thrice a day
                            schedule.every().day.at("08:00").do(job)
                            schedule.every().day.at("12:00").do(job)
                            schedule.every().day.at("18:00").do(job)
                            _ensure_scheduler_running()
                            success("Set up CRON Job.")
                        else:
                            break
                    elif user_input == 5:
                        if get_verbose():
                            info(" => Climbing Options Ladder...", False)
                        break
    elif user_input == 2:
        info("Starting Twitter Bot...")

        cached_accounts = get_accounts("twitter")

        if len(cached_accounts) == 0:
            warning("No accounts found in cache. Create one now?")
            user_input = question("Yes/No: ")

            if user_input.strip().lower() == "yes":
                generated_uuid = str(uuid4())

                success(f" => Generated ID: {generated_uuid}")
                nickname = question(" => Enter a nickname for this account: ")
                fp_profile = question(" => Enter the path to the Firefox profile: ")
                topic = question(" => Enter the account topic: ")

                add_account("twitter", {
                    "id": generated_uuid,
                    "nickname": nickname,
                    "firefox_profile": fp_profile,
                    "topic": topic,
                    "posts": []
                })
        else:
            table = PrettyTable()
            table.field_names = ["ID", "UUID", "Nickname", "Account Topic"]

            for idx, account in enumerate(cached_accounts, start=1):
                table.add_row([
                    idx,
                    colored(str(account.get("id", "")), "cyan"),
                    colored(str(account.get("nickname", "")), "blue"),
                    colored(str(account.get("topic", "")), "green"),
                ])

            print(table)
            info("Type 'd' to delete an account.", False)

            user_input = question("Select an account to start (or 'd' to delete): ").strip()

            if user_input.lower() == "d":
                delete_input = question("Enter account number to delete: ").strip()
                account_to_delete = None

                for idx, account in enumerate(cached_accounts, start=1):
                    if str(idx) == delete_input:
                        account_to_delete = account
                        break

                if account_to_delete is None:
                    error("Invalid account selected. Please try again.", "red")
                else:
                    confirm = question(f"Are you sure you want to delete '{account_to_delete['nickname']}'? (Yes/No): ").strip().lower()

                    if confirm == "yes":
                        remove_account("twitter", account_to_delete["id"])
                        success("Account removed successfully!")
                    else:
                        warning("Account deletion canceled.", False)

                return

            selected_account = None

            for idx, account in enumerate(cached_accounts, start=1):
                if str(idx) == user_input:
                    selected_account = account
                    break

            if selected_account is None:
                error("Invalid account selected. Please try again.", "red")
                return
            else:
                twitter = Twitter(selected_account["id"], selected_account["nickname"], selected_account["firefox_profile"], selected_account["topic"])

                try:
                    while True:
                        user_input = prompt_numbered_option(TWITTER_OPTIONS)

                        if user_input == 1:
                            twitter.post()
                        elif user_input == 2:
                            posts = twitter.get_posts()

                            posts_table = PrettyTable()

                            posts_table.field_names = ["ID", "Date", "Content"]

                            for idx, post in enumerate(posts, start=1):
                                if not isinstance(post, dict):
                                    continue
                                posts_table.add_row([
                                    idx,
                                    colored(str(post.get("date", "")), "blue"),
                                    colored(str(post.get("content", ""))[:60] + "...", "green")
                                ])

                            print(posts_table)
                        elif user_input == 3:
                            info("How often do you want to post?")
                            user_input = prompt_numbered_option(
                                TWITTER_CRON_OPTIONS,
                                "Select an Option: ",
                            )

                            cron_script_path = os.path.join(ROOT_DIR, "src", "cron.py")
                            command = [
                                sys.executable,
                                cron_script_path,
                                "twitter",
                                selected_account["id"],
                                get_active_model() or "",
                            ]

                            def job():
                                subprocess.run(command)

                            if user_input == 1:
                                # Post Once a day
                                schedule.every(1).day.do(job)
                                _ensure_scheduler_running()
                                success("Set up CRON Job.")
                            elif user_input == 2:
                                # Post twice a day
                                schedule.every().day.at("10:00").do(job)
                                schedule.every().day.at("16:00").do(job)
                                _ensure_scheduler_running()
                                success("Set up CRON Job.")
                            elif user_input == 3:
                                # Post thrice a day
                                schedule.every().day.at("08:00").do(job)
                                schedule.every().day.at("12:00").do(job)
                                schedule.every().day.at("18:00").do(job)
                                _ensure_scheduler_running()
                                success("Set up CRON Job.")
                            else:
                                break
                        elif user_input == 4:
                            if get_verbose():
                                info(" => Climbing Options Ladder...", False)
                            break
                finally:
                    try:
                        twitter.quit()
                    except Exception:
                        pass
    elif user_input == 3:
        info("Starting Affiliate Marketing...")

        cached_products = get_products()

        if len(cached_products) == 0:
            warning("No products found in cache. Create one now?")
            user_input = question("Yes/No: ")

            if user_input.strip().lower() == "yes":
                affiliate_link = question(" => Enter the affiliate link: ")
                twitter_uuid = question(" => Enter the Twitter Account UUID: ")

                # Find the account
                account = None
                for acc in get_accounts("twitter"):
                    if isinstance(acc, dict) and acc.get("id") == twitter_uuid:
                        account = acc
                        break

                if account is None:
                    error(f"Twitter account with UUID '{twitter_uuid}' not found.")
                    return

                try:
                    affiliate_link = validate_public_http_url(
                        affiliate_link, resolve_dns=True
                    )
                except ValueError as exc:
                    error(f"Invalid affiliate link: {exc}")
                    return

                add_product({
                    "id": str(uuid4()),
                    "affiliate_link": affiliate_link,
                    "twitter_uuid": twitter_uuid
                })

                afm = AffiliateMarketing(affiliate_link, account["firefox_profile"], account["id"], account["nickname"], account["topic"])

                try:
                    afm.generate_pitch()
                    afm.share_pitch("twitter")
                finally:
                    try:
                        afm.quit()
                    except Exception:
                        pass
        else:
            table = PrettyTable()
            table.field_names = ["ID", "Affiliate Link", "Twitter Account UUID"]

            for idx, product in enumerate(cached_products, start=1):
                table.add_row([
                    idx,
                    colored(str(product.get("affiliate_link", "")), "cyan"),
                    colored(str(product.get("twitter_uuid", "")), "blue"),
                ])

            print(table)

            user_input = question("Select a product to start: ").strip()

            selected_product = None

            for idx, product in enumerate(cached_products, start=1):
                if str(idx) == user_input:
                    selected_product = product
                    break

            if selected_product is None:
                error("Invalid product selected. Please try again.", "red")
                return
            else:
                # Find the account
                account = None
                for acc in get_accounts("twitter"):
                    if isinstance(acc, dict) and acc.get("id") == selected_product["twitter_uuid"]:
                        account = acc
                        break

                if account is None:
                    error(f"Twitter account with UUID '{selected_product['twitter_uuid']}' not found.")
                    return

                afm = AffiliateMarketing(selected_product["affiliate_link"], account["firefox_profile"], account["id"], account["nickname"], account["topic"])

                try:
                    afm.generate_pitch()
                    afm.share_pitch("twitter")
                finally:
                    try:
                        afm.quit()
                    except Exception:
                        pass

    elif user_input == 4:
        info("Starting Outreach...")

        outreach = Outreach()

        outreach.start()
    elif user_input == 5:
        if get_verbose():
            print(colored(" => Quitting...", "blue"))
        sys.exit(0)
    else:
        error("Invalid option selected. Please try again.", "red")
        return
    

if __name__ == "__main__":
    # Print ASCII Banner
    print_banner()

    first_time = get_first_time_running()

    if first_time:
        print(colored("Hey! It looks like you're running MoneyPrinter V2 for the first time. Let's get you setup first!", "yellow"))

    # Setup file tree
    assert_folder_structure()

    # Remove temporary files
    rem_temp_files()

    # Fetch MP3 Files
    fetch_songs()

    # Select default text model — use Hermes when configured, otherwise Ollama
    configured_model = get_default_text_model()
    if configured_model:
        select_model(configured_model)
        success(f"Using configured text model: {configured_model}")
    else:
        try:
            models = list_models()
        except Exception as e:
            error(f"Could not connect to Ollama: {e}")
            sys.exit(1)

        if not models:
            error("No models found on Ollama. Pull a model first (e.g. 'ollama pull llama3.2:3b').")
            sys.exit(1)

        info("\n========== OLLAMA MODELS =========", False)
        for idx, model_name in enumerate(models):
            print(colored(f" {idx + 1}. {model_name}", "cyan"))
        info("==================================\n", False)

        model_choice = None
        while model_choice is None:
            raw = input(colored("Select a model: ", "magenta")).strip()
            try:
                choice_idx = int(raw) - 1
                if 0 <= choice_idx < len(models):
                    model_choice = models[choice_idx]
                else:
                    warning("Invalid selection. Try again.")
            except ValueError:
                warning("Please enter a number.")

        select_model(model_choice)
        success(f"Using model: {model_choice}")

    while True:
        main()
