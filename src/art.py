from pathlib import Path

from config import ROOT_DIR

try:
    from termcolor import colored
except ModuleNotFoundError:
    def colored(text, *_args, **_kwargs):
        return text

def print_banner() -> None:
    """
    Prints the introductory ASCII Art Banner.

    Returns:
        None
    """
    banner_path = Path(ROOT_DIR) / "assets" / "banner.txt"
    try:
        content = banner_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    print(colored(content, "green"))
