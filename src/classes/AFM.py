import os
from typing import Any

from status import *
from config import *
from constants import *
from llm_provider import generate_text
from utils import validate_public_http_url
from .Twitter import Twitter
from selenium_firefox import *
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.firefox.options import Options
from webdriver_manager.firefox import GeckoDriverManager


class AffiliateMarketing:
    """
    This class will be used to handle all the affiliate marketing related operations.
    """

    def __init__(
        self,
        affiliate_link: str,
        fp_profile_path: str,
        twitter_account_uuid: str,
        account_nickname: str,
        topic: str,
    ) -> None:
        """
        Initializes the Affiliate Marketing class.

        Args:
            affiliate_link (str): The affiliate link
            fp_profile_path (str): The path to the Firefox profile
            twitter_account_uuid (str): The Twitter account UUID
            account_nickname (str): The account nickname
            topic (str): The topic of the product

        Returns:
            None
        """
        # Validate affiliate link before launching Firefox
        self.affiliate_link: str = validate_public_http_url(
            affiliate_link, resolve_dns=True
        )
        self._fp_profile_path: str = fp_profile_path
        self.browser: webdriver.Firefox | None = None

        if not os.path.isdir(fp_profile_path):
            raise ValueError(
                f"Firefox profile path does not exist or is not a directory: {fp_profile_path}"
            )

        # Initialize the Firefox profile
        self.options: Options = Options()

        # Set headless state of browser
        if get_headless():
            self.options.add_argument("--headless")

        # Set the profile path
        self.options.add_argument("-profile")
        self.options.add_argument(fp_profile_path)

        # Set the service
        self.service: Service = Service(GeckoDriverManager().install())

        # Initialize the browser
        self.browser = webdriver.Firefox(
            service=self.service, options=self.options
        )

        try:
            # Set the Twitter account UUID
            self.account_uuid: str = twitter_account_uuid

            # Set the Twitter account nickname
            self.account_nickname: str = account_nickname

            # Set the Twitter topic
            self.topic: str = topic

            # Scrape the product information
            self.scrape_product_information()
        except Exception:
            try:
                self.quit()
            except Exception:
                pass
            raise

    def scrape_product_information(self) -> None:
        """
        This method will be used to scrape the product
        information from the affiliate link.
        """
        if self.browser is None:
            raise RuntimeError("AffiliateMarketing browser is not initialized.")
        # Open the affiliate link
        self.browser.get(self.affiliate_link)

        # Get the product name
        product_title: str = self.browser.find_element(
            By.ID, AMAZON_PRODUCT_TITLE_ID
        ).text.strip()

        # Get the features of the product
        feature_elements: Any = self.browser.find_elements(
            By.ID, AMAZON_FEATURE_BULLETS_ID
        )
        features: list[str] = [
            element.text.strip()
            for element in feature_elements
            if getattr(element, "text", None) and element.text.strip()
        ]

        if get_verbose():
            info(f"Product Title: {product_title}")

        if get_verbose():
            info(f"Features: {features}")

        # Set the product title
        self.product_title: str = product_title

        # Set the features
        self.features: list[str] = features

    def generate_response(self, prompt: str) -> str:
        """
        This method will be used to generate the response for the user.

        Args:
            prompt (str): The prompt for the user.

        Returns:
            response (str): The response for the user.
        """
        return generate_text(prompt)

    def generate_pitch(self) -> str:
        """
        This method will be used to generate a pitch for the product.

        Returns:
            pitch (str): The pitch for the product.
        """
        # Generate the response
        pitch: str = (
            self.generate_response(
                f'I want to promote this product on my website. Generate a brief pitch about this product, return nothing else except the pitch. Information:\nTitle: "{self.product_title}"\nFeatures: "{str(self.features)}"'
            )
            + "\nYou can buy the product here: "
            + self.affiliate_link
        )

        self.pitch: str = pitch

        # Return the response
        return pitch

    def share_pitch(self, where: str) -> None:
        """
        This method will be used to share the pitch on the specified platform.

        Args:
            where (str): The platform where the pitch will be shared.
        """
        if where == "twitter":
            pitch = getattr(self, "pitch", None)
            if not isinstance(pitch, str) or not pitch.strip():
                raise RuntimeError("No pitch has been generated yet; call generate_pitch() first.")
            # Close our own browser before opening another Firefox instance with the same profile
            self.quit()

            twitter: Twitter = Twitter(
                self.account_uuid,
                self.account_nickname,
                self._fp_profile_path,
                self.topic,
            )
            try:
                # Share the pitch
                twitter.post(pitch)
            finally:
                try:
                    twitter_browser = getattr(twitter, "browser", None)
                    if twitter_browser is not None:
                        twitter.browser = None
                        twitter_browser.quit()
                except Exception:
                    pass

    def quit(self) -> None:
        """
        This method will be used to quit the browser.
        """
        if getattr(self, "browser", None) is not None:
            browser = self.browser
            self.browser = None
            browser.quit()
