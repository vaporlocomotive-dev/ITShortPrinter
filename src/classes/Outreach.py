import os
import io
import re
import csv
import time
import glob
import shlex
import tempfile
import zipfile
import yagmail
import requests
import subprocess
import platform
from pathlib import Path

from cache import *
from status import *
from config import *
from utils import (
    DEFAULT_MAX_ARCHIVE_BYTES,
    DEFAULT_MAX_HTTP_BYTES,
    safe_extract_zip,
    safe_http_get,
    validate_http_url,
)

# Default timeout (seconds) for outbound HTTP calls so a slow or unresponsive
# host cannot hang the outreach run indefinitely.
HTTP_TIMEOUT = 30
EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,7}\b")
EMAIL_FULLMATCH_PATTERN = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,7}$")


class Outreach:
    """
    Class that houses the methods to reach out to businesses.
    """

    def __init__(self) -> None:
        """
        Constructor for the Outreach class.

        Returns:
            None
        """
        # Check if go is installed
        self.go_installed = self.is_go_installed()

        # Set niche
        self.niche = get_google_maps_scraper_niche()

        # Set email credentials
        self.email_creds = get_email_credentials()

    def _find_scraper_dir(self) -> str:
        candidates = sorted(glob.glob("google-maps-scraper-*"))
        for candidate in candidates:
            if os.path.isdir(candidate) and os.path.exists(
                os.path.join(candidate, "go.mod")
            ):
                return candidate
        return ""

    def is_go_installed(self) -> bool:
        """
        Check if go is installed.

        Returns:
            bool: True if go is installed, False otherwise.
        """
        # Check if go is installed
        try:
            completed = subprocess.run(
                ["go", "version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            return completed.returncode == 0
        except Exception:
            return False

    def unzip_file(self, zip_link: str) -> None:
        """
        Unzip the file.

        Args:
            zip_link (str): The link to the zip file.

        Returns:
            None
        """
        if self._find_scraper_dir():
            info("=> Scraper already unzipped. Skipping unzip.")
            return

        r = safe_http_get(
            zip_link,
            timeout=HTTP_TIMEOUT,
            max_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
            requester=requests.get,
        )
        try:
            r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                safe_extract_zip(zf, Path.cwd())
        finally:
            close_fn = getattr(r, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def build_scraper(self) -> None:
        """
        Build the scraper.

        Returns:
            None
        """
        binary_name = (
            "google-maps-scraper.exe"
            if platform.system() == "Windows"
            else "google-maps-scraper"
        )
        if os.path.exists(binary_name):
            print(colored("=> Scraper already built. Skipping build.", "blue"))
            return

        scraper_dir = self._find_scraper_dir()
        if not scraper_dir:
            raise FileNotFoundError(
                "Could not locate extracted google-maps-scraper directory."
            )

        subprocess.run(["go", "mod", "download"], cwd=scraper_dir, check=True)
        subprocess.run(["go", "build"], cwd=scraper_dir, check=True)

        built_binary = os.path.join(scraper_dir, binary_name)
        if not os.path.exists(built_binary):
            raise FileNotFoundError(f"Expected built scraper binary at: {built_binary}")

        os.replace(built_binary, binary_name)

    def run_scraper_with_args_for_30_seconds(
        self, args: list[str] | tuple[str, ...] | str, timeout=300
    ) -> None:
        """
        Run the scraper with the specified arguments for 30 seconds.

        Args:
            args (list[str] | tuple[str, ...] | str): The arguments to run the scraper with.
            timeout (int): The time to run the scraper for.

        Returns:
            None
        """
        info(" => Running scraper...")
        binary_name = (
            "google-maps-scraper.exe"
            if platform.system() == "Windows"
            else "google-maps-scraper"
        )
        if isinstance(args, str):
            if os.name == "nt":
                raw_tokens = shlex.split(args, posix=False)
                arg_list = [
                    token[1:-1]
                    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'")
                    else token
                    for token in raw_tokens
                ]
            else:
                arg_list = shlex.split(args)
        elif isinstance(args, (list, tuple)):
            arg_list = [str(arg) for arg in args]
        else:
            raise TypeError(f"Expected args to be str, list, or tuple, got {type(args).__name__}")
        command = [os.path.join(os.getcwd(), binary_name)] + arg_list
        try:
            scraper_process = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                timeout=float(timeout),
            )

            if scraper_process.returncode == 0:
                print(colored("=> Scraper finished successfully.", "green"))
            else:
                print(colored("=> Scraper finished with an error.", "red"))
        except subprocess.TimeoutExpired:
            print(colored("=> Scraper timed out.", "red"))
        except Exception as e:
            print(colored("An error occurred while running the scraper:", "red"))
            print(str(e))

    def get_items_from_file(self, file_name: str) -> list[list[str]]:
        """
        Read and return CSV rows (excluding header) from a scraper output file.

        Args:
            file_name (str): The name of the file to read from.

        Returns:
            list[list[str]]: Parsed CSV rows from the file.
        """
        with open(file_name, "r", encoding="utf-8", newline="", errors="ignore") as f:
            rows = list(csv.reader(f))
            return rows[1:] if len(rows) > 1 else []

    def set_email_for_website(
        self, index: int, website: str, output_file: str, response=None
    ):
        """Extracts an email address from a website and updates a CSV file with it.

        This method sends a GET request to the specified website (unless an already
        fetched response is provided), searches for the first email address in the
        HTML content, and appends it to the specified row in a CSV file atomically.
        If no email address is found, no changes are made to the CSV file.

        Args:
            index (int): The row index in the CSV file where the email should be appended.
            website (str): The URL of the website to extract the email address from.
            output_file (str): The path to the CSV file to update with the extracted email.
            response: Optional pre-fetched HTTP response to reuse instead of re-fetching."""
        # Extract and set an email for a website
        email = ""

        r = (
            response
            if response is not None
            else safe_http_get(
                website,
                timeout=HTTP_TIMEOUT,
                max_bytes=DEFAULT_MAX_HTTP_BYTES,
                requester=requests.get,
            )
        )
        if r.status_code == 200:
            # Find all email addresses in the HTML string
            email_addresses = EMAIL_PATTERN.findall(r.text)
            email = email_addresses[0] if len(email_addresses) > 0 else ""

        if email:
            print(f"=> Setting email {email} for website {website}")
            with open(output_file, "r", encoding="utf-8", newline="", errors="ignore") as csvfile:
                csvreader = csv.reader(csvfile)
                items = list(csvreader)
                if 0 <= index < len(items):
                    items[index].append(email)

            target_dir = os.path.dirname(os.path.abspath(output_file)) or "."
            os.makedirs(target_dir, exist_ok=True)
            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    newline="",
                    errors="ignore",
                    dir=target_dir,
                    prefix=f".{os.path.basename(output_file)}.",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = tmp_file.name
                    csvwriter = csv.writer(tmp_file)
                    csvwriter.writerows(items)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                for attempt in range(5):
                    try:
                        os.replace(tmp_path, output_file)
                        tmp_path = None
                        break
                    except PermissionError:
                        if attempt == 4:
                            raise
                        time.sleep(0.05 * (attempt + 1))
            finally:
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

        return email

    def start(self) -> None:
        """
        Start the outreach process.

        Returns:
            None
        """
        # Check if go is installed
        if not self.is_go_installed():
            error("Go is not installed. Please install go and try again.")
            return

        # Unzip the scraper
        self.unzip_file(get_google_maps_scraper_zip_url())

        # Build the scraper
        self.build_scraper()

        output_path = get_results_cache_path()
        message_subject = get_outreach_message_subject()
        message_body_path = get_outreach_message_body_file()
        yag = None

        try:
            # Write the niche to a file
            with open("niche.txt", "w", encoding="utf-8") as f:
                f.write(self.niche)

            # Run
            self.run_scraper_with_args_for_30_seconds(
                ["-input", "niche.txt", "-results", str(output_path)],
                timeout=get_scraper_timeout(),
            )

            if not os.path.exists(output_path):
                error(
                    f" => Scraper output not found at {output_path}. Check scraper logs and configuration."
                )
                return

            # Get the items from the file
            items = self.get_items_from_file(output_path)
            success(f" => Scraped {len(items)} items.")

            if not items:
                return

            message_body_template: str | None = None
            if message_body_path and os.path.isfile(message_body_path):
                with open(message_body_path, "r", encoding="utf-8") as f:
                    message_body_template = f.read()

            time.sleep(2)

            # Create a yagmail SMTP client outside the loop
            yag = yagmail.SMTP(
                user=self.email_creds["username"],
                password=self.email_creds["password"],
                host=self.email_creds["smtp_server"],
                port=self.email_creds["smtp_port"],
            )

            # Get the email for each business
            for index, item in enumerate(items, start=1):
                try:
                    fields = item if isinstance(item, list) else next(csv.reader([str(item)]))
                    if not fields:
                        continue

                    # Check if the item's website is valid
                    website = ""
                    for candidate in fields:
                        cleaned = candidate.strip()
                        if not cleaned.startswith(("http://", "https://")):
                            continue
                        try:
                            validate_http_url(cleaned)
                            website = cleaned
                            break
                        except ValueError:
                            continue
                    if website != "":
                        test_r = safe_http_get(
                            website,
                            timeout=HTTP_TIMEOUT,
                            max_bytes=DEFAULT_MAX_HTTP_BYTES,
                            requester=requests.get,
                        )
                        if test_r.status_code == 200:
                            extracted_email = self.set_email_for_website(
                                index, website, output_path, response=test_r
                            )

                            # Send emails using the existing SMTP connection
                            fallback_email = fields[-1].strip() if fields else ""
                            receiver_email = extracted_email.strip() if extracted_email else ""
                            if not receiver_email and EMAIL_FULLMATCH_PATTERN.fullmatch(fallback_email):
                                receiver_email = fallback_email

                            if not receiver_email or not EMAIL_FULLMATCH_PATTERN.fullmatch(receiver_email):
                                warning(" => No valid email provided. Skipping...")
                                continue

                            if message_body_template is None:
                                with open(message_body_path, "r", encoding="utf-8") as f:
                                    message_body_template = f.read()

                            company_name = fields[0].strip()
                            subject = message_subject.replace(
                                "{{COMPANY_NAME}}", company_name
                            )
                            body = message_body_template.replace(
                                "{{COMPANY_NAME}}", company_name
                            )

                            info(f" => Sending email to {receiver_email}...")

                            yag.send(
                                to=receiver_email,
                                subject=subject,
                                contents=body,
                            )

                            success(f" => Sent email to {receiver_email}")
                        else:
                            warning(f" => Website {website} is invalid. Skipping...")
                except Exception as err:
                    error(f" => Error: {err}...")
                    continue
        finally:
            if yag is not None:
                try:
                    yag.close()
                except Exception:
                    pass
            if os.path.exists("niche.txt"):
                try:
                    os.remove("niche.txt")
                except OSError:
                    pass
