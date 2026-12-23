import re
import json
import time
import os
from types import SimpleNamespace

from utils import *
from cache import *
from cache import _read_json_dict, _write_json_atomic
from .Tts import TTS
from llm_provider import generate_text
from gemini_image import generate_gemini_image_bytes
from config import *
from status import *
from uuid import uuid4
from constants import *
from news.shorts import build_shorts_script_prompt, choice_question_policy, remove_forbidden_choice_questions
from .youtube_content import clean_generated_korean_text
from .youtube_content import clean_metadata_title
from .youtube_content import normalize_news_article
from .youtube_content import script_quality_warnings
from . import youtube_visuals
from . import youtube_subtitles
from . import youtube_composer
from typing import List
from datetime import datetime, timezone
from PIL import Image

try:
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.firefox.service import Service
    from selenium.webdriver.firefox.options import Options
    from webdriver_manager.firefox import GeckoDriverManager
except ModuleNotFoundError:
    webdriver = SimpleNamespace(Firefox=None)
    By = SimpleNamespace(TAG_NAME="tag name", ID="id", NAME="name", XPATH="xpath")
    Service = None
    Options = None
    GeckoDriverManager = None

if not hasattr(Image, "ANTIALIAS"):
    Image.ANTIALIAS = Image.Resampling.LANCZOS


class YouTube:
    """
    Class for YouTube Automation.

    Steps to create a YouTube Short:
    1. Generate a topic [DONE]
    2. Generate a script [DONE]
    3. Generate metadata (Title, Description, Tags) [DONE]
    4. Generate AI Image Prompts [DONE]
    4. Generate Images based on generated Prompts [DONE]
    5. Convert Text-to-Speech [DONE]
    6. Show images each for n seconds, n: Duration of TTS / Amount of images [DONE]
    7. Combine Concatenated Images with the Text-to-Speech [DONE]
    """

    def __init__(
        self,
        account_uuid: str,
        account_nickname: str,
        fp_profile_path: str,
        niche: str,
        language: str,
        init_browser: bool = True,
    ) -> None:
        """
        Constructor for YouTube Class.

        Args:
            account_uuid (str): The unique identifier for the YouTube account.
            account_nickname (str): The nickname for the YouTube account.
            fp_profile_path (str): Path to the firefox profile that is logged into the specificed YouTube Account.
            niche (str): The niche of the provided YouTube Channel.
            language (str): The language of the Automation.

        Returns:
            None
        """
        self._account_uuid: str = account_uuid
        self._account_nickname: str = account_nickname
        self._fp_profile_path: str = fp_profile_path
        self._niche: str = niche
        self._language: str = language

        self.images = []
        self.news_article = None
        self.browser = None
        self.service = None
        self.options = None
        self.has_placeholder_visuals = False
        self.placeholder_visual_reasons: List[str] = []

        if not init_browser:
            return

        if Options is None or Service is None or GeckoDriverManager is None or webdriver.Firefox is None:
            raise RuntimeError(
                "Selenium and webdriver_manager are required for YouTube upload automation. "
                "Install project dependencies or use YouTube.for_local_generation()."
            )

        # Initialize the Firefox profile
        self.options: Options = Options()

        # Set headless state of browser
        if get_headless():
            self.options.add_argument("--headless")

        if not os.path.isdir(self._fp_profile_path):
            raise ValueError(
                f"Firefox profile path does not exist or is not a directory: {self._fp_profile_path}"
            )

        # Firefox profile locks protect a profile that may still be open in an
        # active browser. Do not remove them by default: deleting an active lock
        # can corrupt the logged-in upload profile. Operators may opt in to
        # clearing known-stale locks after confirming Firefox is not running.
        existing_locks = [
            os.path.join(self._fp_profile_path, lock_name)
            for lock_name in ("parent.lock", "lock", ".parentlock")
            if os.path.lexists(os.path.join(self._fp_profile_path, lock_name))
        ]
        if existing_locks:
            if os.environ.get("MONEYPRINTER_CLEAR_FIREFOX_LOCKS") == "1":
                for lock_path in existing_locks:
                    try:
                        os.remove(lock_path)
                    except OSError as exc:
                        raise RuntimeError(
                            f"Could not remove Firefox profile lock {lock_path}: {exc}"
                        ) from exc
            else:
                raise RuntimeError(
                    "Firefox profile lock files exist; close Firefox/Selenium or set "
                    "MONEYPRINTER_CLEAR_FIREFOX_LOCKS=1 only after confirming the "
                    f"profile is not active: {existing_locks}"
                )

        self.options.page_load_strategy = "eager"
        firefox_binary = os.environ.get("YOUTUBE_FIREFOX_BINARY", "").strip()
        if not firefox_binary:
            firefox_binary = "/opt/firefox-latest/firefox"
        if os.path.exists(firefox_binary):
            self.options.binary_location = firefox_binary

        self.options.add_argument("-profile")
        self.options.add_argument(self._fp_profile_path)
        self.options.add_argument("--width=1280")
        self.options.add_argument("--height=900")
        self.options.set_preference("app.update.enabled", False)
        self.options.set_preference("browser.shell.checkDefaultBrowser", False)
        self.options.set_preference("browser.startup.homepage_override.mstone", "ignore")

        # Set the service
        geckodriver_path = "/usr/local/bin/geckodriver"
        if os.path.exists(geckodriver_path):
            self.service: Service = Service(geckodriver_path)
        else:
            self.service: Service = Service(GeckoDriverManager().install())

        # Initialize the browser
        self.browser: webdriver.Firefox = webdriver.Firefox(
            service=self.service, options=self.options
        )

    @classmethod
    def for_local_generation(cls, niche: str = "IT News", language: str = "Korean"):
        """Create a YouTube instance for local MP4 generation without launching Firefox."""
        return cls(
            account_uuid="local-no-upload",
            account_nickname="local-no-upload",
            fp_profile_path="",
            niche=niche,
            language=language,
            init_browser=False,
        )

    @classmethod
    def for_api_upload(
        cls,
        account_uuid: str,
        account_nickname: str,
        niche: str,
        language: str,
    ):
        """Create a YouTube instance for API-only uploads without launching Firefox."""
        return cls(
            account_uuid=account_uuid,
            account_nickname=account_nickname,
            fp_profile_path="",
            niche=niche,
            language=language,
            init_browser=False,
        )

    @property
    def niche(self) -> str:
        """
        Getter Method for the niche.

        Returns:
            niche (str): The niche
        """
        return self._niche

    @property
    def language(self) -> str:
        """
        Getter Method for the language to use.

        Returns:
            language (str): The language
        """
        return self._language

    def generate_response(self, prompt: str, model_name: str = None) -> str:
        """
        Generates an LLM Response based on a prompt and the user-provided model.

        Args:
            prompt (str): The prompt to use in the text generation.

        Returns:
            response (str): The generated AI Repsonse.
        """
        return generate_text(prompt, model_name=model_name or get_default_text_model())

    def generate_topic(self) -> str:
        """
        Generates a topic based on the YouTube Channel niche.

        Returns:
            topic (str): The generated topic.
        """
        if self.news_article:
            completion = self.news_article.get("title", "").strip()
        else:
            completion = self.generate_response(
                f"Please generate a specific video idea that takes about the following topic: {self.niche}. Make it exactly one sentence. Only return the topic, nothing else."
            )

        if not completion:
            error("Failed to generate Topic.")

        self.subject = completion

        return completion

    def _normalize_news_article(self, article) -> dict:
        """Normalize supported news article shapes into the prompt contract."""
        return normalize_news_article(article)

    def _clean_generated_korean_text(self, text: str) -> str:
        """Clean common LLM artifacts before TTS/subtitles/metadata are rendered."""
        return clean_generated_korean_text(text)

    def _clean_metadata_title(self, title: str) -> str:
        """Normalize title text used for upload metadata and the persistent top overlay."""
        article = getattr(self, "news_article", None)
        source_values = (
            article.get("title"), article.get("raw_excerpt"), article.get("excerpt"), article.get("summary")
        ) if article is not None else (getattr(self, "subject", ""),)
        return clean_metadata_title(title, source_text=source_values)

    def _extract_json_object(self, text: str) -> dict:
        """Best-effort extraction for local LLM JSON review output."""
        raw = str(text or "").strip()
        if not raw:
            return {}
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.MULTILINE).strip()
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        decoder = json.JSONDecoder()
        for idx, ch in enumerate(raw):
            if ch != "{":
                continue
            try:
                parsed, _ = decoder.raw_decode(raw, idx)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
        return {}

    def _extract_json_array(self, text: str) -> list:
        """Best-effort extraction for an embedded JSON array in LLM output."""
        raw = str(text or "").strip()
        if not raw:
            return []
        decoder = json.JSONDecoder()
        for idx, ch in enumerate(raw):
            if ch != "[":
                continue
            try:
                parsed, _ = decoder.raw_decode(raw, idx)
                if isinstance(parsed, list):
                    return parsed
            except json.JSONDecodeError:
                continue
        return []

    def _persist_script_review(self, original_script: str, review_response: str, review_data: dict, final_script: str) -> None:
        """Save post-generation script review artifacts for daily quality review."""
        try:
            review_dir = os.path.join(ROOT_DIR, ".mp", "script_reviews")
            os.makedirs(review_dir, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            safe_subject = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", str(getattr(self, "subject", "shorts")))[:48]
            path = os.path.join(review_dir, f"{stamp}_{safe_subject}_{uuid4().hex[:8]}.json")
            payload = {
                "created_at_utc": stamp,
                "model": get_script_review_model(),
                "subject": getattr(self, "subject", ""),
                "article_url": (self.news_article or {}).get("url") if self.news_article else "",
                "article_title": (self.news_article or {}).get("title") if self.news_article else "",
                "original_script": original_script,
                "review_response": review_response,
                "review_data": review_data,
                "final_script": final_script,
            }
            # Write atomically so interrupted reviews do not leave partial artifacts.
            _write_json_atomic(path, payload)
            if get_verbose():
                print(colored(f"=> Saved script review: {path}", "green"))
        except Exception as exc:
            if get_verbose():
                warning(f"Failed to save script review artifact: {exc}")

    def review_script_with_local_ollama(self, script: str) -> str:
        """Review a generated Shorts script once with local Ollama and return the approved/revised script."""
        if not get_script_review_enabled():
            return remove_forbidden_choice_questions(script, self.news_article)

        article_context = ""
        if self.news_article:
            article_context = f"""
기사 제목: {self.news_article.get('title', '')}
기사 요약: {self.news_article.get('raw_excerpt') or self.news_article.get('excerpt') or self.news_article.get('summary') or ''}
출처명: {self.news_article.get('source_name') or self.news_article.get('source') or ''}
이벤트 유형: {self.news_article.get('event_type', '')}
선택 질문 정책: {choice_question_policy(self.news_article)}
""".strip()

        review_prompt = f"""
너는 한국어 IT 뉴스 쇼츠 채널의 대본 품질 검수자다.
아래 대본을 업로드 전 한 번 검토하고, 필요하면 최소한으로 수정한 최종 내레이션 대본을 제시해.

검수 기준:
- 전체 분량이 보통 말하기 속도로 30~40초에 맞는다.
- 첫 문장이 질문형 훅으로 시작하고, 첫 3초 안에 답의 방향까지 즉시 예고한다. 질문만 던지고 답을 미루면 수정한다.
- 무엇이 발표/출시/변경되었는지 바로 이해된다.
- 왜 중요한지 일반 IT 관심층 관점에서 설명된다.
- 한국어가 자연스럽고 말로 읽기 좋다.
- 과장, 허위 단정, 루머의 사실화, 출처/URL/도메인 언급이 없다.
- AI/소프트웨어/개발 이슈 중심으로 새지 않고, 소비자 기기/하드웨어 관점에 맞다.
- 마지막은 자연스러운 핵심 정리 또는 구독 CTA로 끝난다.
- 불필요한 라벨, 제목, 마크다운 없이 실제 나레이션 문장만 유지한다.
- 위 기사의 선택 질문 정책을 그대로 지키고, 금지 기사에는 댓글/선택 질문을 새로 만들지 않는다.

{article_context}

검토할 대본:
{script}

반드시 아래 JSON만 반환해. 코드블록 금지.
{{
  "approved": true 또는 false,
  "score": 0부터 100까지 정수,
  "issues": ["핵심 문제 1", "핵심 문제 2"],
  "revised_script": "최종 내레이션 대본. 문제가 없으면 원문을 그대로 넣기"
}}
""".strip()

        try:
            review_response = self.generate_response(review_prompt, model_name=get_script_review_model())
        except Exception as exc:
            if get_verbose():
                warning(f"Script review failed; using original script: {exc}")
            return remove_forbidden_choice_questions(script, self.news_article)

        review_data = self._extract_json_object(review_response)
        raw_revised = review_data.get("revised_script") if review_data else None
        if isinstance(raw_revised, str):
            revised = raw_revised
        elif isinstance(raw_revised, list):
            revised = " ".join(
                item.strip() for item in raw_revised if isinstance(item, str) and item.strip()
            )
        else:
            revised = ""
        final_script = self._clean_generated_korean_text(re.sub(r"\*", "", revised or script))
        if not final_script:
            final_script = script
        final_script = remove_forbidden_choice_questions(final_script, self.news_article).strip()
        if not final_script:
            final_script = remove_forbidden_choice_questions(script, self.news_article).strip()
        self._persist_script_review(script, review_response, review_data, final_script)

        score = review_data.get("score") if review_data else None
        approved = review_data.get("approved") if review_data else None
        if get_verbose():
            print(colored(f"=> Script review completed with {get_script_review_model()} (approved={approved}, score={score})", "green"))
        return final_script

    def _improve_script_for_quality(self, script: str, warnings_list: list[str]) -> str:
        """Ask the text model for one tighter rewrite when the first script misses pacing targets."""
        issues = ", ".join(warnings_list)
        prompt = f"""
        아래 한국어 쇼츠 내레이션 대본은 품질 기준을 일부 충족하지 못했습니다.
        문제: {issues}

        목표:
        - 보통 말하기 속도로 30~40초 분량
        - 첫 문장이 질문형 훅으로 시작하고 첫 3초 안에 답의 방향을 즉시 예고
        - 모바일 자막으로 읽기 쉬운 호흡
        - 마크다운, 제목, 번호, NARRATOR/VOICEOVER 라벨 없이 실제 내레이션 문장만 출력
        - 과장 광고 표현 없이 IT 뉴스 브리핑 톤 유지

        주제: {getattr(self, "subject", "")}

        현재 대본:
        {script}

        개선된 최종 내레이션 대본만 한국어로 반환하세요.
        """.strip()

        try:
            revised = self.generate_response(prompt)
        except Exception as exc:
            if get_verbose():
                warning(f"Script quality rewrite failed; using reviewed script: {exc}")
            return script

        revised = self._clean_generated_korean_text(re.sub(r"\*", "", revised))
        if not revised:
            return script

        original_warnings = script_quality_warnings(script)
        revised_warnings = script_quality_warnings(revised)
        if len(revised_warnings) <= len(original_warnings):
            return revised
        return script

    def generate_script(self, _attempt: int = 1, _max_attempts: int = 3) -> str:
        """
        Generate a script for a video, depending on the subject of the video, the number of paragraphs, and the AI model.

        Returns:
            script (str): The script of the video.
        """
        sentence_length = get_script_sentence_length()
        if self.news_article:
            prompt = build_shorts_script_prompt(
                self.news_article,
                language=self.language,
                sentence_length=sentence_length,
            )
        else:
            prompt = f"""
        {sentence_length}문장 이내, 보통 말하기 속도로 30~40초 분량의 한국어 유튜브 쇼츠 대본을 작성해.

        대본은 실제로 읽을 수 있는 짧은 문장들로만 구성해.
        예시 형식:
        "이것은 예시 문장입니다."

        절대 이 프롬프트를 언급하지 마.
        "안녕하세요", "오늘 영상에 오신 걸 환영합니다" 같은 불필요한 도입 없이 바로 핵심으로 들어가.
        첫 문장은 짧은 질문형 훅으로 시작하고 같은 문장 안에서 답의 방향을 즉시 예고해. 이 둘이 첫 3초 안에 들려야 하며 질문만 던지고 답을 미루면 안 돼.
        대본은 반드시 주제와 직접 관련되어야 한다.
        
        반드시 {sentence_length}문장 제한을 지켜. 각 문장은 짧게 작성해.
        반드시 한국어로만 작성해. 영어 제목/소재가 들어오더라도 자연스러운 한국어로 번역·재구성해.
        마크다운, 제목, 서식, VOICEOVER, NARRATOR 같은 라벨을 절대 쓰지 마.
        대본 자체나 문장 수에 대해 말하지 말고, 실제 내레이션 원문만 반환해.
        
        주제: {self.subject}
        출력 언어: 한국어
        """
        completion = self.generate_response(prompt)

        # Apply regex to remove * and clean common LLM artifacts before TTS/subtitles.
        completion = self._clean_generated_korean_text(re.sub(r"\*", "", completion))

        if not completion:
            error("The generated script is empty.")
            if _attempt >= _max_attempts:
                raise RuntimeError(
                    f"Generated script was empty after {_max_attempts} attempts."
                )
            return self.generate_script(_attempt=_attempt + 1, _max_attempts=_max_attempts)

        quality_warnings = script_quality_warnings(completion)
        if quality_warnings:
            improved = self._improve_script_for_quality(completion, quality_warnings)
            completion = improved

        completion = self.review_script_with_local_ollama(completion)

        if not completion or not str(completion).strip():
            error("The generated script is empty after review/policy filtering.")
            if _attempt >= _max_attempts:
                raise RuntimeError(
                    f"Generated script was empty after {_max_attempts} attempts."
                )
            return self.generate_script(_attempt=_attempt + 1, _max_attempts=_max_attempts)

        if len(completion) > 5000:
            if _attempt >= _max_attempts:
                raise RuntimeError(
                    f"Generated script exceeded 5000 characters after {_max_attempts} attempts."
                )
            if get_verbose():
                warning(
                    f"Generated Script is too long (attempt {_attempt}/{_max_attempts}). Retrying..."
                )
            return self.generate_script(_attempt=_attempt + 1, _max_attempts=_max_attempts)

        self.script = completion

        return completion

    def generate_metadata(self, _attempt: int = 1, _max_attempts: int = 3) -> dict:
        """
        Generates Video metadata for the to-be-uploaded YouTube Short (Title, Description).

        Returns:
            metadata (dict): The generated metadata.
        """
        article = getattr(self, "news_article", None)
        metadata_source_values = (
            article.get("title"), article.get("raw_excerpt"), article.get("excerpt"), article.get("summary")
        ) if article is not None else (getattr(self, "subject", ""),)
        metadata_source_text = " ".join(str(value or "") for value in metadata_source_values).strip()
        title = self._clean_metadata_title(self.generate_response(
            f"다음 주제에 맞는 유튜브 쇼츠 제목을 반드시 한국어로만 작성해. 제품명과 브랜드명은 뉴스 이해에 꼭 필요할 때만 최소한으로 유지하되, S27 Pro, S26 FE, A37 5G, RTX 5090, M5처럼 숫자·영문이 섞인 공식 모델명은 한글로 풀어 쓰거나 번역하지 말고 원문 표기를 그대로 유지해. 공식 광고처럼 보이는 과장 표현(국내 최초!, 역대급, 폭발, 극대화하는 법, 새로운 기준)은 피해서 중립적인 뉴스 제목으로 써. 첫 3초 시청자를 잡아끄는 Hook(질문·충격 수치·반전 제시)을 자연스럽게 녹여내고, 해시태그 3~4개를 포함하되 원문 제목이나 요약에 없는 모델명·세대명 또는 모델 코드형 해시태그를 절대 만들지 말고, 원문으로 확인되는 모델 해시태그와 일반 주제 해시태그만 사용해. 전체 110자 미만으로 제한해. 깨진 문자, 한글 자모만 남은 글자, 이모지, 따옴표를 쓰지 마. 제목만 반환해. 원문 제목/요약: {metadata_source_text}"
        ))

        if len(title) > 110:
            if _attempt >= _max_attempts:
                raise RuntimeError(
                    f"Generated Title exceeded 110 characters after {_max_attempts} attempts."
                )
            if get_verbose():
                warning(f"Generated Title is too long (attempt {_attempt}/{_max_attempts}). Retrying...")
            return self.generate_metadata(_attempt=_attempt + 1, _max_attempts=_max_attempts)

        description = self._clean_generated_korean_text(self.generate_response(
            f"다음 쇼츠 대본을 바탕으로 유튜브 영상 설명을 반드시 한국어로만 작성해. 제품명과 브랜드명은 뉴스 이해에 필요한 경우만 최소한으로 유지해. 구독 유도는 허용하지만 저장 유도는 하지 마. 공식 광고처럼 보이는 과장 표현, 마크다운 굵게 표시, 목록 기호, 영어 섹션 제목은 쓰지 말고 자연스러운 한국어 설명문만 반환해. 대본: {self.script}"
        ))

        self.metadata = {"title": title, "description": description}

        return self.metadata

    def generate_prompts(self, _attempt: int = 1, _max_attempts: int = 3) -> List[str]:
        """
        Generates AI Image Prompts based on the provided Video Script.

        Args:
            _attempt (int): Internal retry counter for malformed LLM output.
            _max_attempts (int): Maximum number of generation attempts before
                giving up, to avoid unbounded recursion on a persistently
                malformed LLM response.

        Returns:
            image_prompts (List[str]): Generated List of image prompts.
        """
        n_prompts = get_max_image_prompts()

        prompt = f"""
        AI 이미지 생성을 위한 이미지 프롬프트를 정확히 {n_prompts}개 작성해.
        모든 출력은 반드시 한국어로만 작성해.
        주제: {self.subject}

        출력 형식은 문자열만 담긴 JSON 배열이어야 한다.
        JSON 배열 안의 문자열도 한국어로 작성한다.

        각 이미지 프롬프트는 한 문장으로 작성하고, 영상의 핵심 주제를 반드시 포함한다.
        컷마다 서로 다른 역할을 맡긴다:
        1) 첫 3초 훅을 시각화하는 오프닝 컷
        2) 핵심 제품/기술 변화를 보여주는 설명 컷
        3) 사용자가 체감할 변화를 보여주는 컷
        4) 경쟁 구도나 시장 의미를 보여주는 분석 컷
        5) 핵심 요약에 어울리는 클로징 컷

        감정적인 형용사와 구체적인 시각 묘사를 사용해서
        세로형 유튜브 쇼츠 이미지에 어울리게 만든다.

        중요 금지 조건:
        - 이미지 안에 유튜브 쇼츠 UI, 틱톡/릴스 UI, 좋아요/댓글/공유 버튼, 계정명, 하단 캡션 UI를 절대 넣지 않는다.
        - 스마트폰 화면 캡처처럼 보이게 만들지 않는다. 완전한 배경/일러스트/제품 비주얼만 만든다.
        - 실제 회사 로고, Apple 로고, 공식 브랜드 워드마크, 앱 아이콘, 상표 텍스트를 넣지 않는다.
        - 이미지 안에는 글자, 자막, 홍보 문구, UI 텍스트를 넣지 않는다.
        - 뉴스 주제가 실제 브랜드여도 시각 요소는 generic device, generic chip, generic technology scene으로 표현한다.

        반드시 JSON 배열만 반환해.
        다른 설명, 마크다운, 대본 원문은 절대 반환하지 마.

        예시:
        ["미래적인 스마트폰이 어두운 배경에서 빛나는 한국어 IT 뉴스 쇼츠 이미지", "AI 칩셋의 성능 변화를 직관적으로 보여주는 세로형 기술 뉴스 이미지"]

        참고 대본:
        {self.script}
        """

        completion = (
            str(self.generate_response(prompt))
            .replace("```json", "")
            .replace("```", "")
        )

        image_prompts = []

        # The LLM may return a bare JSON list, an object wrapping the list under
        # "image_prompts", or fenced/prose-wrapped output. Try each shape
        # defensively so a single malformed response does not abort the run.
        try:
            parsed = json.loads(completion)
            if isinstance(parsed, dict):
                image_prompts = parsed.get("image_prompts", [])
            elif isinstance(parsed, list):
                image_prompts = parsed
        except json.JSONDecodeError:
            obj = self._extract_json_object(completion)
            if isinstance(obj.get("image_prompts"), list):
                image_prompts = obj["image_prompts"]
            else:
                # Fall back to the first valid JSON array embedded in the text.
                image_prompts = self._extract_json_array(completion)

        if not isinstance(image_prompts, list):
            image_prompts = []

        # Keep only string prompts (or {"prompt": str} dicts) to guard against
        # None/empty containers being stringified into "None"/"{}".
        cleaned_prompts = []
        for item in image_prompts:
            if isinstance(item, str):
                prompt_text = item.strip()
            elif isinstance(item, dict) and isinstance(item.get("prompt"), str):
                prompt_text = item["prompt"].strip()
            else:
                continue
            if prompt_text:
                cleaned_prompts.append(prompt_text)
        image_prompts = cleaned_prompts

        if not image_prompts:
            if _attempt >= _max_attempts:
                raise RuntimeError(
                    f"Failed to generate image prompts after {_max_attempts} attempts; "
                    "the LLM did not return a usable JSON array."
                )
            if get_verbose():
                warning(
                    f"Failed to generate Image Prompts (attempt {_attempt}/{_max_attempts}). Retrying..."
                )
            return self.generate_prompts(_attempt=_attempt + 1, _max_attempts=_max_attempts)

        image_prompts = youtube_visuals.finalize_image_prompts(
            image_prompts,
            target_count=n_prompts,
            subject=self.subject,
        )

        if get_verbose():
            info(f" => Generated Image Prompts: {image_prompts}")

        self.image_prompts = image_prompts

        success(f"Generated {len(image_prompts)} Image Prompts.")

        return image_prompts

    def _persist_image(self, image_bytes: bytes, provider_label: str) -> str:
        """Writes generated image bytes to a PNG file in .mp."""
        return youtube_visuals.persist_image_bytes(
            image_bytes,
            provider_label,
            self.images,
        )

    def download_image(self, image_url: str) -> str | None:
        """Download an article image and persist it as a local PNG for MoviePy."""
        return youtube_visuals.download_image(image_url, self.images)

    def _mark_placeholder_visual(self, reason: str) -> None:
        """Record that the current video used fallback placeholder imagery."""
        self.has_placeholder_visuals = True
        normalized = re.sub(r"\s+", " ", str(reason or "placeholder visual generated")).strip()
        if normalized and normalized not in self.placeholder_visual_reasons:
            self.placeholder_visual_reasons.append(normalized)

    def _article_lead_image_url(self) -> str:
        """Return the best available image URL for the current news article."""
        article = getattr(self, "news_article", None) or {}
        if not isinstance(article, dict):
            return ""

        for key in (
            "image_url",
            "thumbnail_url",
            "thumbnail",
            "image",
            "urlToImage",
        ):
            value = article.get(key)
            if isinstance(value, dict):
                value = value.get("url") or value.get("src")
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def _add_article_lead_image(self) -> str | None:
        """Use the article's lead image as the first visual when it is usable."""
        image_url = self._article_lead_image_url()
        if not image_url:
            return None

        try:
            image_path = self.download_image(image_url)
        except Exception as exc:
            if get_verbose():
                warning(f"Article lead image download failed; using generated visuals only: {exc}")
            return None

        if image_path and get_verbose():
            info(f' => Added article lead image "{image_path}"')
        return image_path

    def create_contextual_thumbnail(self, topic: str) -> str:
        """Create a deterministic local visual when no article image is available."""
        prompt = youtube_visuals.contextual_thumbnail_prompt(topic)
        return self.generate_placeholder_image(prompt, reason="contextual thumbnail fallback")

    def generate_placeholder_image(self, prompt: str, reason: str = "placeholder visual generated") -> str:
        """Generate a visually rich vertical fallback PNG and mark the video as non-uploadable."""
        self._mark_placeholder_visual(reason)
        return youtube_visuals.generate_placeholder_image(prompt, self.images)

    def generate_image_hermes(self, prompt: str) -> str:
        """Use queued Hermes art, or generate one through Hermes CLI when enabled."""
        image_path = youtube_visuals.consume_hermes_queued_image(self.images)
        if image_path:
            return image_path

        image_path = youtube_visuals.generate_hermes_cli_image(prompt, self.images)
        if image_path:
            return image_path

        warning("Hermes image queue is empty and CLI image generation is unavailable. Falling back to placeholder image.")
        return self.generate_placeholder_image(prompt, reason="Hermes image queue empty")

    def generate_image_nanobanana2(self, prompt: str) -> str | None:
        """
        Generates an AI Image using Nano Banana 2 API (Gemini image API).

        Args:
            prompt (str): Prompt for image generation

        Returns:
            path (str): The path to the generated image.
        """
        print(f"Generating Image using Nano Banana 2 API: {prompt}")

        api_key = get_nanobanana2_api_key()
        if not api_key:
            error("nanobanana2_api_key is not configured.")
            return None

        base_url = get_nanobanana2_api_base_url().rstrip("/")
        model = get_nanobanana2_model()
        aspect_ratio = get_nanobanana2_aspect_ratio()

        try:
            image_bytes = generate_gemini_image_bytes(
                prompt=prompt,
                api_key=api_key,
                base_url=base_url,
                model=model,
                aspect_ratio=aspect_ratio,
                timeout=300,
            )
            if image_bytes:
                return self._persist_image(image_bytes, "Nano Banana 2 API")

            if get_verbose():
                warning("Nano Banana 2 did not return an image payload.")
            return None
        except Exception as e:
            if get_verbose():
                warning(f"Failed to generate image with Nano Banana 2 API: {str(e)}")
            return None

    def generate_image(self, prompt: str) -> str:
        """
        Generates an AI Image based on the given prompt using Nano Banana 2.

        Args:
            prompt (str): Reference for image generation

        Returns:
            path (str): The path to the generated image.
        """
        provider = get_image_provider()
        if provider == "placeholder":
            warning("Using placeholder image provider for local smoke testing. Do not use for production uploads.")
            return self.generate_placeholder_image(prompt, reason="image_provider=placeholder")
        if provider == "hermes":
            return self.generate_image_hermes(prompt)
        if provider != "gemini":
            warning(f"Unknown image_provider '{provider}'. Falling back to Gemini.")

        image_path = self.generate_image_nanobanana2(prompt)
        if image_path:
            return image_path

        warning("Gemini image generation failed or was rate-limited. Falling back to placeholder image so video generation can continue.")
        return self.generate_placeholder_image(prompt, reason="Gemini image unavailable or rate-limited")

    def generate_script_to_speech(self, tts_instance: TTS) -> str:
        """
        Converts the generated script into Speech using KittenTTS and returns the path to the wav file.

        Args:
            tts_instance (tts): Instance of TTS Class.

        Returns:
            path_to_wav (str): Path to generated audio (WAV Format).
        """
        path = os.path.join(ROOT_DIR, ".mp", str(uuid4()) + ".wav")
        os.makedirs(os.path.dirname(path), exist_ok=True)

        # Keep common punctuation so TTS keeps natural pauses and numeric context,
        # without mutating self.script so subtitles keep +, /, $, ₩, €, &, ·, etc.
        tts_text = re.sub(r"[^\w\s.,?!%~:;()가-힣-]", "", str(getattr(self, "script", "") or ""))

        tts_instance.synthesize(tts_text, path)

        self.tts_path = path

        if get_verbose():
            info(f' => Wrote TTS to "{path}"')

        return path

    def add_video(self, video: dict) -> None:
        """
        Adds a video to the cache.

        Args:
            video (dict): The video to add

        Returns:
            None
        """
        cache = get_youtube_cache_path()
        os.makedirs(os.path.dirname(cache), exist_ok=True)

        if os.path.exists(cache):
            previous_json = _read_json_dict(cache)
        else:
            previous_json = {}

        if not isinstance(previous_json, dict):
            previous_json = {}
        accounts = previous_json.setdefault("accounts", [])
        if not isinstance(accounts, list):
            accounts = []
            previous_json["accounts"] = accounts

        account_data = None
        for account in accounts:
            if isinstance(account, dict) and account.get("id") == self._account_uuid:
                account_data = account
                break

        if account_data is None:
            account_data = {
                "id": self._account_uuid,
                "nickname": self._account_nickname,
                "firefox_profile": self._fp_profile_path,
                "niche": self._niche,
                "language": self._language,
                "videos": [],
            }
            accounts.append(account_data)

        videos = account_data.setdefault("videos", [])
        if not isinstance(videos, list):
            videos = []
            account_data["videos"] = videos
        videos.append(video)

        _write_json_atomic(cache, previous_json)

    def _split_script_for_subtitles(self, text: str, max_chars: int = 34) -> List[str]:
        """Split a Korean narration script into short subtitle chunks."""
        return youtube_subtitles.split_script_for_subtitles(text, max_chars=max_chars)

    def generate_subtitles_from_script(self, duration_seconds: float, max_chars: int = 24) -> str:
        """Generate deterministic Korean SRT subtitles from the already-generated script.

        When STT is unavailable, align fallback subtitles by estimated spoken length
        instead of giving every caption the same duration. Korean narration timing is
        much closer when each chunk's duration is proportional to text length, with
        small pauses for punctuation.
        """
        srt_path = os.path.join(ROOT_DIR, ".mp", str(uuid4()) + ".srt")
        youtube_subtitles.write_script_srt(
            getattr(self, "script", ""),
            srt_path,
            duration_seconds=duration_seconds,
            max_chars=max_chars,
        )
        if get_verbose():
            info(f' => Wrote script-timed subtitles to "{srt_path}"')
        return srt_path

    def generate_safe_subtitles(self, audio_path: str, duration_seconds: float) -> str:
        """Generate upload-safe subtitles.

        Default to the already-approved narration script rather than transcribing
        the TTS audio back through STT. Product/model names in IT news are often
        alphanumeric, and STT can corrupt them (for example A37 5G -> A375G).
        Set SHORTS_USE_STT_SUBTITLES=1 only when audio-derived captions are
        explicitly desired.
        """
        use_stt = os.environ.get("SHORTS_USE_STT_SUBTITLES", "").strip().lower() in {"1", "true", "yes"}
        force_script = os.environ.get("SHORTS_FORCE_SCRIPT_SUBTITLES", "").strip().lower() in {"1", "true", "yes"}
        if force_script or not use_stt:
            return self.generate_subtitles_from_script(
                duration_seconds=duration_seconds,
                max_chars=get_subtitle_max_chars(),
            )
        try:
            return self.generate_subtitles(audio_path)
        except Exception as e:
            warning(f"STT subtitle generation failed, falling back to script subtitles: {e}")
            return self.generate_subtitles_from_script(
                duration_seconds=duration_seconds,
                max_chars=get_subtitle_max_chars(),
            )

    def _parse_srt_timestamp(self, timestamp: str) -> float:
        """Parse an SRT timestamp into seconds."""
        return youtube_subtitles.parse_srt_timestamp(timestamp)

    def _parse_srt_entries(self, srt_path: str) -> list:
        """Parse SRT entries into (start, end, text) tuples."""
        return youtube_subtitles.parse_srt_entries(srt_path)

    def _subtitle_font_path(self) -> str:
        """Pick the subtitle font, preferring Malgun Gothic when available.

        The user's requested subtitle font is 맑은 고딕 (Malgun Gothic). In this
        Docker/WSL runtime the Windows font directory may not be mounted, so keep
        Malgun Gothic as the first choice and fall back to bundled Korean-capable
        fonts only when the actual file is unavailable.
        """
        candidates = [
            os.path.join(get_fonts_dir(), "malgun.ttf"),
            os.path.join(get_fonts_dir(), "malgunbd.ttf"),
            "C:/Windows/Fonts/malgun.ttf",
            "C:/Windows/Fonts/malgunbd.ttf",
            "/c/Windows/Fonts/malgun.ttf",
            "/c/Windows/Fonts/malgunbd.ttf",
            "/mnt/c/Windows/Fonts/malgun.ttf",
            "/mnt/c/Windows/Fonts/malgunbd.ttf",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/opentype/unifont/unifont.otf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
            "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
            os.path.join(get_fonts_dir(), get_font()),
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                if "malgun" not in os.path.basename(candidate).lower() and get_verbose():
                    warning("Malgun Gothic font file was not found; using the best available Korean subtitle font fallback.")
                return candidate
        return ""

    def _render_subtitle_image(self, text: str, width: int = 1080, height: int = 360):
        """Render one subtitle block as a transparent RGBA image using Pillow."""
        return youtube_subtitles.render_subtitle_image(
            text,
            self._subtitle_font_path(),
            width=width,
            height=height,
        )

    def _create_subtitle_clips(self, srt_path: str) -> list:
        """Create MoviePy ImageClips for subtitles without using ImageMagick TextClip."""
        return youtube_subtitles.create_subtitle_clips(
            srt_path,
            self._subtitle_font_path(),
        )

    def _overlay_title_text(self) -> str:
        """Return a concise Korean topic title for the persistent top overlay."""
        title = ""
        metadata = getattr(self, "metadata", {}) or {}
        if isinstance(metadata, dict):
            title = str(metadata.get("title") or "")
        if not title:
            title = str(getattr(self, "subject", "") or "")
        # Remove hashtags and over-enthusiastic metadata clutter; keep the core topic.
        title = self._clean_metadata_title(title)
        title = re.sub(r"#[^\s#]+", "", title)
        title = re.sub(r"[\U00010000-\U0010ffff]", "", title)
        title = re.sub(r"\s+", " ", title).strip(" -|·•\t\n")
        if len(title) > 48:
            title = title[:47].rstrip() + "…"
        return title or "오늘의 IT 핵심 이슈"

    def _render_title_overlay_image(self, width: int = 1080, height: int = 292):
        """Render a persistent top title banner as a transparent RGBA image."""
        return youtube_subtitles.render_title_overlay_image(
            self._overlay_title_text(),
            self._subtitle_font_path(),
            width=width,
            height=height,
        )

    def _create_title_overlay_clip(self, duration: float):
        """Create a full-duration top title overlay clip."""
        return youtube_subtitles.create_title_overlay_clip(
            self._overlay_title_text(),
            self._subtitle_font_path(),
            duration,
        )

    def generate_subtitles(self, audio_path: str) -> str:
        """
        Generates subtitles for the audio using the configured STT provider.

        Args:
            audio_path (str): The path to the audio file.

        Returns:
            path (str): The path to the generated SRT File.
        """
        provider = str(get_stt_provider() or "local_whisper").lower()

        if provider == "local_whisper":
            return self.generate_subtitles_local_whisper(audio_path)

        if provider == "third_party_assemblyai":
            return self.generate_subtitles_assemblyai(audio_path)

        warning(f"Unknown stt_provider '{provider}'. Falling back to local_whisper.")
        return self.generate_subtitles_local_whisper(audio_path)

    def generate_subtitles_assemblyai(self, audio_path: str) -> str:
        """
        Generates subtitles using AssemblyAI.

        Args:
            audio_path (str): Audio file path

        Returns:
            path (str): Path to SRT file
        """
        import assemblyai

        assemblyai.settings.api_key = get_assemblyai_api_key()
        config = assemblyai.TranscriptionConfig()
        transcriber = assemblyai.Transcriber(config=config)
        transcript = transcriber.transcribe(audio_path)
        subtitles = youtube_subtitles.normalize_subtitle_text(transcript.export_subtitles_srt())
        if not subtitles.strip():
            raise RuntimeError("AssemblyAI returned empty subtitles.")

        srt_path = os.path.join(ROOT_DIR, ".mp", str(uuid4()) + ".srt")
        os.makedirs(os.path.dirname(srt_path), exist_ok=True)

        with open(srt_path, "w", encoding="utf-8") as file:
            file.write(subtitles)

        return srt_path

    def _format_srt_timestamp(self, seconds: float) -> str:
        """
        Formats a timestamp in seconds to SRT format.

        Args:
            seconds (float): Seconds

        Returns:
            ts (str): HH:MM:SS,mmm
        """
        return youtube_subtitles.format_srt_timestamp(seconds)

    def generate_subtitles_local_whisper(self, audio_path: str) -> str:
        """
        Generates subtitles using local Whisper (faster-whisper).

        Args:
            audio_path (str): Audio file path

        Returns:
            path (str): Path to SRT file
        """
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            error(
                "Local STT selected but 'faster-whisper' is not installed. "
                "Install it or switch stt_provider to third_party_assemblyai."
            )
            raise

        model = WhisperModel(
            get_whisper_model(),
            device=get_whisper_device(),
            compute_type=get_whisper_compute_type(),
        )
        segments, _ = model.transcribe(audio_path, vad_filter=True)

        lines = []
        cue_index = 0
        for segment in segments:
            start = self._format_srt_timestamp(segment.start)
            end = self._format_srt_timestamp(segment.end)
            text = youtube_subtitles.normalize_subtitle_text(str(segment.text).strip())

            if not text:
                continue

            cue_index += 1
            lines.append(str(cue_index))
            lines.append(f"{start} --> {end}")
            lines.append(text)
            lines.append("")

        if not lines:
            raise RuntimeError("Local Whisper returned no subtitle segments.")

        subtitles = "\n".join(lines)
        srt_path = os.path.join(ROOT_DIR, ".mp", str(uuid4()) + ".srt")
        os.makedirs(os.path.dirname(srt_path), exist_ok=True)
        with open(srt_path, "w", encoding="utf-8") as file:
            file.write(subtitles)

        return srt_path

    def _safe_video_filename(self) -> str:
        """Return a human-readable MP4 filename based on the video title."""
        title = ""
        if isinstance(getattr(self, "metadata", None), dict):
            title = self.metadata.get("title") or ""
        title = title or getattr(self, "subject", "") or "오늘의 IT 핵심 이슈"
        title = self._clean_metadata_title(title)
        title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
        title = re.sub(r"\s+", " ", title).strip(" .")
        if not title:
            title = "오늘의 IT 핵심 이슈"
        base_stem = title[:47].rstrip(" .") or "오늘의 IT 핵심 이슈"
        reserved_names = {
            "CON", "PRN", "AUX", "NUL",
            *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)),
        }
        first_part, *rest_parts = base_stem.split(".", 1)
        if first_part.rstrip(" ").upper() in reserved_names:
            suffix_part = f".{rest_parts[0]}" if rest_parts else ""
            base_stem = f"{first_part.rstrip(' ')}_{suffix_part}"[:47].rstrip(" .") or "video"
        stem = f"{base_stem}_{uuid4().hex[:8]}"
        return f"{stem}.mp4"

    def combine(self) -> str:
        """
        Combines everything into the final video.

        Returns:
            path (str): The path to the generated MP4 File.
        """
        combined_image_path = os.path.join(ROOT_DIR, ".mp", self._safe_video_filename())
        if not self.images:
            raise ValueError("Cannot combine video because no images were generated.")
        duration = youtube_composer.audio_duration(self.tts_path)
        background_music_path = choose_random_song()

        info("[+] Combining images...")

        subtitles = []
        title_overlay = None
        try:
            try:
                subtitles_path = self.generate_safe_subtitles(self.tts_path, duration)
                try:
                    equalize_subtitles(subtitles_path, get_subtitle_max_chars())
                except Exception as e:
                    warning(f"Failed to equalize subtitles, using raw subtitles: {e}")
                subtitles = self._create_subtitle_clips(subtitles_path)
                self.subtitles_path = subtitles_path
            except Exception as e:
                warning(f"Failed to create subtitles, continuing without subtitles: {e}")

            title_overlay = self._create_title_overlay_clip(duration)
            threads = get_threads()
            music_volume = get_background_music_volume()
            music_fade_seconds = get_background_music_fade_seconds()
            verbose = get_verbose()
        except Exception:
            youtube_composer._close_clip(title_overlay)
            for clip in subtitles:
                youtube_composer._close_clip(clip)
            raise

        youtube_composer.compose_short_video(
            image_paths=self.images,
            tts_path=self.tts_path,
            background_music_path=background_music_path,
            output_path=combined_image_path,
            subtitle_clips=subtitles,
            title_overlay_clip=title_overlay,
            threads=threads,
            music_volume=music_volume,
            music_fade_seconds=music_fade_seconds,
            verbose=verbose,
            info_callback=info,
        )

        success(f'Wrote Video to "{combined_image_path}"')

        return combined_image_path

    def generate_video(self, tts_instance: TTS) -> str:
        """
        Generates a YouTube Short based on the provided niche and language.

        Args:
            tts_instance (TTS): Instance of TTS Class.

        Returns:
            path (str): The path to the generated MP4 File.
        """
        # Reset per-video state so reusing a YouTube instance does not leak
        # prior images, scripts, metadata, subtitle paths, or placeholder flags.
        self.subject = ""
        self.script = ""
        self.metadata = {}
        self.tts_path = ""
        self.video_path = ""
        self.images = []
        self.image_prompts = []
        self.subtitles_path = ""
        self.has_placeholder_visuals = False
        self.placeholder_visual_reasons = []

        # Generate the Topic
        self.generate_topic()

        # Generate the Script
        self.generate_script()

        # Generate the Metadata
        self.generate_metadata()

        # Use real article imagery first when the news source exposes a usable visual.
        self._add_article_lead_image()

        # Generate the Image Prompts
        self.generate_prompts()

        # Generate the Images
        for prompt in self.image_prompts:
            self.generate_image(prompt)

        # Generate the TTS
        self.generate_script_to_speech(tts_instance)

        # Combine everything
        path = self.combine()

        if get_verbose():
            info(f" => Generated Video: {path}")

        self.video_path = os.path.abspath(path)

        return path

    def generate_video_from_news(self, tts_instance: TTS, article) -> str:
        """
        Generates a YouTube Short from a ranked tech-news article.

        Args:
            tts_instance (TTS): Instance of TTS Class.
            article (dict): Ranked/normalized article from news.collector.

        Returns:
            path (str): The path to the generated MP4 File.
        """
        self.news_article = self._normalize_news_article(article)
        try:
            return self.generate_video(tts_instance)
        finally:
            self.news_article = None

    def get_channel_id(self) -> str:
        """
        Gets the Channel ID of the YouTube Account.

        Returns:
            channel_id (str): The Channel ID.
        """
        driver = self.browser
        if driver is None:
            raise RuntimeError("YouTube browser is not initialized for get_channel_id().")
        driver.get("https://studio.youtube.com")
        time.sleep(2)
        current_url = str(getattr(driver, "current_url", "") or "")
        match = re.search(r"/channel/([^/?#]+)", current_url)
        channel_id = match.group(1) if match else current_url.rstrip("/").split("?")[0].split("/")[-1]
        self.channel_id = channel_id

        return channel_id

    def upload_video(self, skip_quality_gate: bool = False) -> bool:
        """
        Uploads the video to YouTube through the official YouTube Data API.

        Args:
            skip_quality_gate (bool): Bypass pre-upload subtitle/video/structure QC gate when True.

        Returns:
            success (bool): Whether the upload was successful or not.
        """
        try:
            from youtube_api.uploader import upload_video

            if not getattr(self, "video_path", ""):
                raise ValueError("Cannot upload because no video_path is set.")
            if getattr(self, "has_placeholder_visuals", False):
                reasons = getattr(self, "placeholder_visual_reasons", []) or []
                reason_text = ", ".join(reasons) if reasons else "placeholder visuals detected"
                raise ValueError(
                    "Upload blocked because this video used placeholder visuals. "
                    f"Resolve the image generation fallback and regenerate before uploading. Reasons: {reason_text}"
                )
            metadata = getattr(self, "metadata", {}) or {}
            if not skip_quality_gate:
                subtitles_path = getattr(self, "subtitles_path", "")
                if not subtitles_path or not os.path.isfile(subtitles_path):
                    raise ValueError(
                        "Upload blocked because required subtitles file is missing."
                    )
                import tempfile
                from . import youtube_review

                with tempfile.TemporaryDirectory(prefix="yt-upload-qc-") as qc_dir:
                    frame_path = os.path.join(qc_dir, "review-frame.png")
                    review = youtube_review.extract_video_review_frame(
                        self.video_path,
                        frame_path,
                        subtitle_path=subtitles_path,
                        title_overlay_expected=True,
                        temp_dir=qc_dir,
                    )
                structure = youtube_review.build_structure_quality_fields(
                    script=getattr(self, "script", ""),
                    images=list(getattr(self, "images", None) or []),
                    image_prompts=list(getattr(self, "image_prompts", None) or []),
                    duration=review.get("duration"),
                    metadata=metadata,
                    subtitle_path=subtitles_path,
                    validate_image_files=True,
                    subtitle_max_chars=get_subtitle_max_chars(),
                    placeholder_visuals_used=bool(getattr(self, "has_placeholder_visuals", False)),
                    placeholder_visual_reasons=list(getattr(self, "placeholder_visual_reasons", None) or []),
                )
                if youtube_review.review_archive_status(review, structure) != "generated":
                    warnings_summary = [
                        *(review.get("review_warnings") or []),
                        *(structure.get("structure_warnings") or []),
                    ]
                    raise ValueError(
                        "Upload blocked by quality gate "
                        f"(warnings: {', '.join(warnings_summary) or 'needs_review'})."
                    )
            title = metadata.get("title") or getattr(self, "subject", "")
            description = metadata.get("description", "")
            uploaded = upload_video(
                video_path=self.video_path,
                title=title,
                description=description,
                visibility="unlisted",
                made_for_kids=get_is_for_kids(),
                expected_channel_id=get_youtube_channel_config()["id"],
            )
            url = uploaded["uploaded_url"]

            self.uploaded_video_url = url

            if get_verbose():
                success(f" => Uploaded Video: {url}")

            # Add video to cache (do not report live upload as failed if cache write fails)
            try:
                self.add_video(
                    {
                        "title": uploaded["title"],
                        "description": uploaded["description"],
                        "url": url,
                        "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    }
                )
            except Exception as cache_exc:
                warning(f"Video uploaded ({url}) but failed to update local cache: {cache_exc}")

            return True
        except Exception as exc:
            warning(f"YouTube upload failed: {exc}")
            if self.browser is not None:
                browser = self.browser
                self.browser = None
                try:
                    browser.quit()
                except Exception:
                    pass
            return False

    def get_videos(self) -> List[dict]:
        """
        Gets the uploaded videos from the YouTube Channel.

        Returns:
            videos (List[dict]): The uploaded videos.
        """
        cache = get_youtube_cache_path()
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        if not os.path.exists(cache):
            # Create the cache file
            _write_json_atomic(cache, {"accounts": []})
            return []

        videos = []
        # Read the cache file
        previous_json = _read_json_dict(cache)
        accounts = previous_json.get("accounts", [])
        if not isinstance(accounts, list):
            accounts = []
        for account in accounts:
            if isinstance(account, dict) and account.get("id") == self._account_uuid:
                account_videos = account.get("videos", [])
                videos = account_videos if isinstance(account_videos, list) else []

        return videos
