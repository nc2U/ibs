import base64
from datetime import datetime, timedelta
from html import escape as html_escape
from html.parser import HTMLParser
from io import BytesIO
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode, urlparse

from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.utils import timezone
from PIL import Image, UnidentifiedImageError
import requests

from notice.models import is_valid_korean_phone, normalize_korean_phone_digits

logger = logging.getLogger(__name__)

_SAFE_LMS_TITLE_CHARS_RE = re.compile(r'[^가-힣a-zA-Z0-9\s\[\]()<>]')

_ALLOWED_EMAIL_TAGS = frozenset({
    'a', 'b', 'blockquote', 'br', 'code', 'div', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'hr', 'i', 'img', 'li', 'ol', 'p', 'pre', 's', 'span', 'strong', 'sub', 'sup',
    'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul',
})
_STRIP_WITH_CONTENT_TAGS = frozenset({
    'script', 'style', 'iframe', 'object', 'embed', 'svg', 'math', 'form', 'textarea', 'select', 'button',
})
_VOID_EMAIL_TAGS = frozenset({'br', 'hr', 'img'})
_ALLOWED_EMAIL_ATTRS = frozenset({
    'href', 'title', 'target', 'rel', 'src', 'alt', 'width', 'height',
    'align', 'valign', 'colspan', 'rowspan', 'border', 'cellpadding', 'cellspacing', 'style',
})
_DANGEROUS_CSS_RE = re.compile(r'(?:expression\s*\(|javascript:|vbscript:|url\s*\(|@import|-moz-binding)', re.IGNORECASE)


class SMSConfigurationError(Exception):
    """SMS API 인증 키 설정 누락 예외"""


class SMSValidationError(ValueError):
    """SMS 요청 데이터 검증 실패 예외"""


class SMSUpstreamError(Exception):
    """SMS 외부 API 연동 오류 예외"""


def get_euckr_byte_length(text: str) -> int:
    """국내 통신사 기준(CP949/EUC-KR) 바이트 길이 계산"""
    if not text:
        return 0
    total = 0
    for ch in text:
        try:
            total += len(ch.encode('cp949'))
        except UnicodeEncodeError:
            total += 2
    return total


def build_safe_lms_title(message: str, max_bytes: int = 40) -> str:
    """iwinv 제목 허용 문자셋 및 40 Byte(EUC-KR) 제한에 맞춘 안전한 LMS 자동 제목 생성"""
    cleaned = _SAFE_LMS_TITLE_CHARS_RE.sub(' ', message or '')
    cleaned = ' '.join(cleaned.split()).strip()
    if not cleaned:
        return '안내'

    out = []
    used = 0
    for ch in cleaned:
        ch_len = get_euckr_byte_length(ch)
        if used + ch_len > max_bytes:
            break
        out.append(ch)
        used += ch_len
    return ''.join(out).strip() or '안내'


class _EmailHTMLSanitizer(HTMLParser):
    """이메일 본문용 allowlist HTML 새니타이저"""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.parts: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        if tag_lower in _STRIP_WITH_CONTENT_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0 or tag_lower not in _ALLOWED_EMAIL_TAGS:
            return
        self.parts.append(self._format_start_tag(tag_lower, attrs, self_closing=False))

    def handle_startendtag(self, tag, attrs):
        tag_lower = tag.lower()
        if tag_lower in _STRIP_WITH_CONTENT_TAGS or self._skip_depth > 0 or tag_lower not in _ALLOWED_EMAIL_TAGS:
            return
        self.parts.append(self._format_start_tag(tag_lower, attrs, self_closing=True))

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if tag_lower in _STRIP_WITH_CONTENT_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0 or tag_lower not in _ALLOWED_EMAIL_TAGS or tag_lower in _VOID_EMAIL_TAGS:
            return
        self.parts.append(f'</{tag_lower}>')

    def handle_data(self, data):
        if self._skip_depth == 0:
            self.parts.append(html_escape(data, quote=False))

    def handle_entityref(self, name):
        if self._skip_depth == 0:
            self.parts.append(f'&{name};')

    def handle_charref(self, name):
        if self._skip_depth == 0:
            self.parts.append(f'&#{name};')

    def handle_comment(self, data):
        return

    @staticmethod
    def _sanitize_url(val: str, allow_mailto: bool = True) -> Optional[str]:
        stripped = (val or '').strip()
        if not stripped or any(ord(c) < 32 for c in stripped):
            return None
        parsed = urlparse(stripped)
        scheme = parsed.scheme.lower()
        allowed = ('', 'http', 'https', 'mailto') if allow_mailto else ('', 'http', 'https')
        if scheme not in allowed:
            return None
        if scheme == '' and stripped.startswith('//'):
            return None
        return stripped

    @classmethod
    def _format_start_tag(cls, tag: str, attrs, self_closing: bool) -> str:
        safe_attrs = []
        for k, v in attrs:
            if not k:
                continue
            attr_name = k.lower().strip()
            if attr_name.startswith('on') or attr_name not in _ALLOWED_EMAIL_ATTRS:
                continue
            val = '' if v is None else str(v)
            if attr_name == 'href':
                val = cls._sanitize_url(val, allow_mailto=True)
                if val is None:
                    continue
            elif attr_name == 'src':
                val = cls._sanitize_url(val, allow_mailto=False)
                if val is None:
                    continue
            elif attr_name == 'style':
                if _DANGEROUS_CSS_RE.search(val):
                    continue
            elif attr_name == 'target':
                if val.lower() not in ('_blank', '_self'):
                    continue
            safe_attrs.append(f' {attr_name}="{html_escape(val, quote=True)}"')
        closing = ' />' if self_closing and tag in _VOID_EMAIL_TAGS else '>'
        return f'<{tag}{"".join(safe_attrs)}{closing}'


def sanitize_email_html(raw_html: str) -> str:
    """이메일 본문 HTML에서 스크립트·이벤트 핸들러·위험 스킴 제거"""
    if not raw_html:
        return ''
    parser = _EmailHTMLSanitizer()
    parser.feed(raw_html)
    parser.close()
    return ''.join(parser.parts)


class IwinvSMSService:
    """iwinv SMS/알림톡 API 서비스 클래스"""

    DEFAULT_SMS_V2_URL = "https://sms.bizservice.iwinv.kr/api/v2/send/"
    DEFAULT_SMS_V1_URL = "https://sms.bizservice.iwinv.kr/api/send/"
    DEFAULT_KAKAO_URL = "https://alimtalk.bizservice.iwinv.kr/api/v2/send/"
    DEFAULT_HISTORY_URL = "https://sms.bizservice.iwinv.kr/api/history/"
    DEFAULT_BALANCE_URL = "https://sms.bizservice.iwinv.kr/api/charge/"

    SMS_ERROR_MESSAGES = {
        0: "전송 성공",
        1: "메시지가 전송되지 않았습니다.",
        11: "운영 중인 서비스가 아닙니다.",
        12: "요금제 충전 중입니다. 잠시 후 다시 시도해 보시기 바랍니다.",
        13: "등록되지 않은 발신번호입니다.",
        14: "인증 요청이 올바르지 않습니다.",
        15: "등록하지 않은 IP에서는 발송되지 않습니다.",
        21: "장문 메시지는 2000 Bytes까지만 입력이 가능합니다.",
        22: "제목 입력 가능 문자 : 한글, 영어, 숫자 허용된 특수문자는 [ ] ( ) <> 입니다.",
        23: "제목은 40 Byte까지만 입력이 가능합니다.",
        31: "파일 업로드는 100KB까지 가능합니다.",
        32: "허용되지 않는 파일 확장자입니다.",
        33: "이미지 업로드에 실패했습니다.",
        41: "수신 번호를 입력하여 주세요.",
        42: "예약 전송은 현재 시간 15분 이후 한달 이전까지만 가능",
        43: "날짜와 시간 표현 형식(예: 2015-09-02 14:17:03)에 맞춰 입력하여 주십시오.",
        44: "최대 1000건 전송 가능합니다.",
        50: "SMS 자동 충전 하루 5번 충전 한도를 초과하였습니다.",
    }

    KAKAO_ERROR_MESSAGES = {
        200: "메시지가 발송되었습니다.",
        501: "{templateCode}값을 정확히 입력해 주세요.",
        502: "{list}값을 정확히 입력해 주세요.",
        503: "{reSend}값을 정확히 입력해 주세요.",
        504: "유효하지 않는 값(resendType)입니다.",
        505: "발신번호는 발신번호 관리에서 사전에 등록된 발신번호로만 발송이 가능합니다.",
        506: "유효하지 않는 값(sendDate)입니다.",
        507: "예약 전송은 현재 시간 15분 이후 이틀 이전까지만 가능합니다.",
        508: "templateParam은(는) 필수 입력 항목입니다.",
        509: "메시지 내용이 템플릿과 일치하지 않습니다.",
        510: "제목은 40 Bytes 까지만 입력이 가능합니다.",
        511: "제목 입력 가능 문자 : 한글, 영어, 숫자, 허용된 특수문자는 ( [ ] ( ) < > )입니다.",
        512: "수신 번호를 입력하여 주세요.",
        513: "핸드폰 번호 형식(예: 010-1234-5678 혹은 01012345678)에 맞춰 입력하여 주십시오.",
        514: "알림톡 발송은 1회 최대 10,000건까지 전송 가능합니다.",
        515: "대체 발송 메시지는 1,000자까지만 입력이 가능합니다.",
        516: "대체 발송으로 알림톡 내용 발송 시 변수가 치환되어 1,000자까지만 입력할 수 있습니다.",
        517: "알림톡 메시지 변수가 치환되어 1,000자까지만 입력할 수 있습니다.",
        518: "요금 충전 호출에 실패했습니다.",
        519: "잔액이 부족합니다.",
        540: "금칙어가 포함되어 메시지 발송이 금지됩니다.",
    }

    SMS_STATUS_MESSAGES = {
        "0": "전송 대기 중",
        "WAIT": "전송 대기 중",
        "01": "시스템 장애",
        "02": "인증실패, 직후 연결을 끊음",
        "03": "메시지 형식 오류",
        "04": "BIND 안됨",
        "06": "전송 성공",
        "07": "비가입자, 결번, 서비스정지",
        "08": "단말기 Power-off 상태",
        "09": "음영",
        "10": "단말기 메시지 FULL",
        "11": "타임아웃",
        "17": "CallbackURL 사용자 아님",
        "18": "메시지 중복 발송",
        "19": "월 송신 건수 초과",
        "20": "이동통신사에서 정의되지 않은 결과 코드",
        "21": "착신번호 에러(자리수 에러)",
        "22": "착신번호 에러(없는 국번)",
        "23": "수신거부 메시지 없음",
        "24": "21시 이후 광고",
        "25": "성인광고, 대출광고 등 기타 제한",
        "26": "데이콤 스팸 필터링",
        "27": "야간 발송차단",
        "28": "사전 미등록 발신번호 사용",
        "29": "전화번호 세칙 미준수 발신번호 사용",
        "30": "발신번호 변작으로 등록된 발신번호 사용",
        "31": "번호 도용 문자 차단 서비스에 가입된 발신번호 사용",
        "40": "단말기착신거부(스팸등)",
        "91": "발송 미허용 시간 때 발송 실패 처리",
        "92": "발신 번호 사전 등록 테이블(PCB)에 등록되지 않은 발신 번호 차단",
        "93": "수신 거부 테이블(SPAM)에 등록된 수신 번호 차단",
        "99": "적용 시간(초) 이내에 수신자번호+메시지내용 이 중복되어 실패",
    }

    LMS_MMS_STATUS_MESSAGES = {
        "0": "전송 대기 중",
        "WAIT": "전송 대기 중",
        "1000": "전송 성공",
        "2000": "포맷 에러",
        "2001": "잘못된 번호",
        "2002": "컨텐츠 사이즈 및 개수 초과",
        "2003": "잘못된 컨텐츠",
        "3000": "기업형 MMS 미지원 단말기",
        "3001": "단말기 메시지 저장개수 초과",
        "3002": "전송시간 초과",
        "3004": "전원 꺼짐",
        "3005": "음영지역",
        "3006": "기타",
        "4000": "서버문제로 인한 접수 실패",
        "4001": "단말기 일시 서비스 정지",
        "4002": "통신사 내부 실패(무선망단)",
        "4003": "서비스의 일시적인 에러",
        "4101": "계정 차단",
        "4102": "허용되지 않은 IP 접근",
        "4104": "건수 부족",
        "4201": "국제 MMS 발송 권한이 없음",
        "4202": "PUSH 권한 없음",
        "5000": "번호이동에러",
        "5001": "선불발급 발송건수 초과",
        "5003": "스팸",
        "5201": "중복된 키 접수 차단",
        "5202": "중복된 수신번호 접수 차단",
        "5301": "사전 미등록 발신번호 사용",
        "5302": "전화번호 세칙 미 준수 발신번호 사용",
        "5303": "발신번호 변작으로 등록된 발신번호 사용",
        "5304": "번호 도용 문자 차단 서비스에 가입된 발신번호 사용",
        "6000": "폰 정보 조회 실패",
        "6100": "이미지 변환 실패",
        "9001": "발송 미허용 시간 때 발송 실패",
        "9002": "폰 넘버 에러",
        "9003": "스팸 번호",
        "9004": "이통사에서 응답 없음",
        "9005": "파일크기 오류",
        "9006": "지원되지 않는 파일",
        "9007": "파일오류",
        "9008": "MMS_MSG의 MSG_TYPE 값이 잘못되었음",
        "9010": "재전송 횟수 초과로 실패",
        "9011": "발송 지연으로 인한 실패",
        "9012": "발신 번호 사전 등록 테이블(PCB)에 등록되지 않은 발신 번호 차단",
        "9013": "수신 거부 테이블(SPAM)에 등록된 수신 번호 차단",
        "9014": "템플릿 키 값 없음",
        "9015": "바코드 키 값 없음",
        "9016": "CLI_EXT_OBJ 데이터값 오류",
    }

    def __init__(self):
        self.sms_api_url_v2 = getattr(settings, 'IWINV_SMS_API_URL_V2', self.DEFAULT_SMS_V2_URL)
        self.sms_api_url_v1 = getattr(settings, 'IWINV_SMS_API_URL_V1', self.DEFAULT_SMS_V1_URL)
        self.kakao_api_url = getattr(settings, 'IWINV_KAKAO_API_URL', self.DEFAULT_KAKAO_URL)
        self.history_api_url = getattr(settings, 'IWINV_HISTORY_API_URL', self.DEFAULT_HISTORY_URL)
        self.balance_api_url = getattr(settings, 'IWINV_BALANCE_API_URL', self.DEFAULT_BALANCE_URL)

        self.api_key = (getattr(settings, 'IWINV_API_KEY', '') or '').strip()
        self.auth_key = (getattr(settings, 'IWINV_AUTH_KEY', '') or '').strip()

        if not self.api_key or not self.auth_key:
            raise SMSConfigurationError("문자 발송 서비스 인증 설정이 완료되지 않았습니다.")

        self.session = requests.Session()

    def _get_secret_header(self) -> str:
        """SMS API 인증을 위한 Secret 헤더 생성"""
        secret_string = f"{self.api_key}&{self.auth_key}"
        return base64.b64encode(secret_string.encode('utf-8')).decode('utf-8')

    def _get_kakao_auth_header(self) -> str:
        """카카오 알림톡 API 인증을 위한 AUTH 헤더 생성"""
        return base64.b64encode(self.api_key.encode('utf-8')).decode('utf-8')

    @staticmethod
    def _format_phone_number(phone: str) -> str:
        """전화번호 포맷 정리 (공백/하이픈 제거, 비문자열 방어)"""
        if not isinstance(phone, str):
            raise SMSValidationError("전화번호 형식이 올바르지 않습니다.")
        return normalize_korean_phone_digits(phone)

    def _validate_sender_number(self, sender_number: str) -> str:
        """발신번호 유효성 검증 및 숫자 정규화 (8자리 대표번호 포함)"""
        if not isinstance(sender_number, str) or not is_valid_korean_phone(sender_number, allow_representative=True):
            raise SMSValidationError("올바른 발신번호 형식이 아닙니다.")
        return normalize_korean_phone_digits(sender_number)

    def _validate_recipients(self, recipients: List[str]) -> List[str]:
        """수신자 번호 유효성 검사, 정규화 및 순서 유지 중복 제거"""
        if not isinstance(recipients, list) or not recipients:
            raise SMSValidationError("수신자를 입력해주세요.")

        if len(recipients) > 1000:
            raise SMSValidationError("최대 1000건까지 전송 가능합니다.")

        seen = set()
        formatted_recipients = []
        for phone in recipients:
            if not isinstance(phone, str) or not is_valid_korean_phone(phone, allow_representative=False):
                raise SMSValidationError(f"잘못된 전화번호 형식: {phone}")
            formatted_phone = normalize_korean_phone_digits(phone)
            if formatted_phone not in seen:
                seen.add(formatted_phone)
                formatted_recipients.append(formatted_phone)

        return formatted_recipients

    @staticmethod
    def _format_datetime(
        date_str: Optional[str],
        time_str: Optional[str],
        *,
        max_days: int = 31,
    ) -> Optional[str]:
        """예약 발송을 위한 날짜/시간 포맷팅 및 KST 예약 가능 창 검증"""
        has_date = bool(date_str and str(date_str).strip())
        has_time = bool(time_str and str(time_str).strip())
        if not has_date and not has_time:
            return None
        if has_date != has_time:
            raise SMSValidationError("예약 발송 날짜와 시간을 모두 입력해야 합니다.")

        raw_d = str(date_str).strip()
        raw_t = str(time_str).strip()
        parsed_dt = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                parsed_dt = datetime.strptime(f"{raw_d} {raw_t}", fmt)
                break
            except ValueError:
                continue

        if parsed_dt is None:
            raise SMSValidationError("날짜와 시간 표현 형식(예: 2026-09-02 14:17)에 맞춰 입력하여 주십시오.")

        tz = timezone.get_current_timezone()
        aware_dt = timezone.make_aware(parsed_dt, tz)
        now_kst = timezone.localtime(timezone.now(), tz)
        if aware_dt < now_kst + timedelta(minutes=15):
            raise SMSValidationError("예약 전송은 현재 시간 기준 15분 이후부터 가능합니다.")
        if aware_dt > now_kst + timedelta(days=max_days):
            raise SMSValidationError(f"예약 전송은 최대 {max_days}일 이내까지만 가능합니다.")

        return parsed_dt.strftime("%Y-%m-%d %H:%M:%S")

    def _post_json(
        self,
        url: str,
        *,
        headers: Dict[str, str],
        json_payload: Optional[Dict[str, Any]] = None,
        data: Optional[Dict[str, Any]] = None,
        files: Optional[Dict[str, Any]] = None,
        timeout: tuple = (5, 25),
    ) -> Dict[str, Any]:
        """외부 iwinv API POST 호출 및 응답 JSON 안전 파싱"""
        kwargs: Dict[str, Any] = {'headers': headers, 'timeout': timeout, 'verify': True}
        if json_payload is not None:
            kwargs['json'] = json_payload
        if data is not None:
            kwargs['data'] = data
        if files is not None:
            kwargs['files'] = files

        response = self.session.post(url, **kwargs)
        result = None
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                result = parsed
        except ValueError:
            result = None

        if response.status_code >= 400:
            logger.warning("iwinv API HTTP error %s at %s", response.status_code, url)
            if isinstance(result, dict):
                return result
            raise SMSUpstreamError(f"HTTP {response.status_code}")

        if not isinstance(result, dict):
            logger.error("iwinv API returned non-object JSON at %s", url)
            raise SMSUpstreamError("Invalid JSON payload")

        if 'resultCode' in result and isinstance(result['resultCode'], str):
            try:
                result['resultCode'] = int(result['resultCode'])
            except ValueError:
                pass
        if 'code' in result and isinstance(result['code'], str):
            try:
                result['code'] = int(result['code'])
            except ValueError:
                pass
        return result

    def send_sms(self,
                 recipients: List[str],
                 message: str,
                 sender_number: str,
                 schedule_date: Optional[str] = None,
                 schedule_time: Optional[str] = None,
                 use_v2_api: bool = True) -> Dict[str, Any]:
        """단문(SMS) 발송 (90 Byte 초과 시 iwinv 측 LMS 자동 처리 가능, 최대 2000 Byte)"""
        try:
            if not isinstance(message, str) or not message.strip():
                raise SMSValidationError("메시지 내용을 입력해주세요.")
            if get_euckr_byte_length(message) > 2000:
                raise SMSValidationError("메시지는 2000 Bytes까지만 입력이 가능합니다.")

            formatted_recipients = self._validate_recipients(recipients)
            formatted_sender = self._validate_sender_number(sender_number)
            scheduled_datetime = self._format_datetime(schedule_date, schedule_time, max_days=31)

            payload = {
                "version": "1.0",
                "from": formatted_sender,
                "to": formatted_recipients,
                "text": message,
                "date": scheduled_datetime,
            }
            headers = {
                'Content-Type': 'application/json;charset=UTF-8',
                'secret': self._get_secret_header(),
            }
            api_url = self.sms_api_url_v2 if use_v2_api else self.sms_api_url_v1
            return self._post_json(api_url, headers=headers, json_payload=payload, timeout=(5, 25))

        except SMSValidationError as e:
            return {"resultCode": -1, "message": str(e), "errorType": "validation", "requestNo": None, "msgType": "SMS"}
        except (requests.exceptions.RequestException, SMSUpstreamError):
            logger.exception("iwinv SMS API request failed")
            return {
                "resultCode": -1,
                "message": "문자 발송 서버와의 통신에 실패했습니다.",
                "errorType": "upstream",
                "requestNo": None,
                "msgType": "SMS",
            }
        except Exception:
            logger.exception("Unexpected error during send_sms")
            return {
                "resultCode": -1,
                "message": "문자 발송 중 내부 오류가 발생했습니다.",
                "errorType": "internal",
                "requestNo": None,
                "msgType": "SMS",
            }

    def send_lms(self,
                 recipients: List[str],
                 message: str,
                 title: str,
                 sender_number: str,
                 schedule_date: Optional[str] = None,
                 schedule_time: Optional[str] = None,
                 use_v2_api: bool = True) -> Dict[str, Any]:
        """장문(LMS) 발송"""
        try:
            if not isinstance(title, str) or not title.strip():
                raise SMSValidationError("장문 메시지 제목을 입력해주세요.")
            if get_euckr_byte_length(title) > 40:
                raise SMSValidationError("제목은 40 Byte까지만 입력이 가능합니다.")
            if not isinstance(message, str) or not message.strip():
                raise SMSValidationError("메시지 내용을 입력해주세요.")
            if get_euckr_byte_length(message) > 2000:
                raise SMSValidationError("장문 메시지는 2000 Bytes까지만 입력이 가능합니다.")

            formatted_recipients = self._validate_recipients(recipients)
            formatted_sender = self._validate_sender_number(sender_number)
            scheduled_datetime = self._format_datetime(schedule_date, schedule_time, max_days=31)

            payload = {
                "version": "1.0",
                "from": formatted_sender,
                "to": formatted_recipients,
                "title": title,
                "text": message,
                "date": scheduled_datetime,
            }
            headers = {
                'Content-Type': 'application/json;charset=UTF-8',
                'secret': self._get_secret_header(),
            }
            api_url = self.sms_api_url_v2 if use_v2_api else self.sms_api_url_v1
            return self._post_json(api_url, headers=headers, json_payload=payload, timeout=(5, 25))

        except SMSValidationError as e:
            return {"resultCode": -1, "message": str(e), "errorType": "validation", "requestNo": None, "msgType": "LMS"}
        except (requests.exceptions.RequestException, SMSUpstreamError):
            logger.exception("iwinv LMS API request failed")
            return {
                "resultCode": -1,
                "message": "장문 문자 발송 서버와의 통신에 실패했습니다.",
                "errorType": "upstream",
                "requestNo": None,
                "msgType": "LMS",
            }
        except Exception:
            logger.exception("Unexpected error during send_lms")
            return {
                "resultCode": -1,
                "message": "장문 문자 발송 중 내부 오류가 발생했습니다.",
                "errorType": "internal",
                "requestNo": None,
                "msgType": "LMS",
            }

    @staticmethod
    def _read_and_validate_mms_jpeg(image_file: UploadedFile) -> bytes:
        """MMS 첨부 이미지 크기(<100KB) 및 실제 JPEG 바이너리 매직바이트/Pillow 검증"""
        if image_file is None or not hasattr(image_file, 'read'):
            raise SMSValidationError("이미지 파일을 첨부해주세요.")

        if hasattr(image_file, 'seek'):
            image_file.seek(0)
        image_bytes = image_file.read(100 * 1024)
        if hasattr(image_file, 'seek'):
            image_file.seek(0)

        if not image_bytes:
            raise SMSValidationError("빈 이미지 파일은 업로드할 수 없습니다.")
        if len(image_bytes) >= 100 * 1024:
            raise SMSValidationError("파일 업로드는 100KB 미만만 가능합니다.")

        if image_bytes[:3] != b'\xff\xd8\xff':
            raise SMSValidationError("실제 JPG(JPEG) 이미지 파일만 업로드 가능합니다.")

        try:
            with Image.open(BytesIO(image_bytes)) as img:
                img.verify()
                if img.format != 'JPEG':
                    raise SMSValidationError("실제 JPG(JPEG) 이미지 파일만 업로드 가능합니다.")
        except (UnidentifiedImageError, OSError):
            raise SMSValidationError("유효하지 않거나 손상된 JPG 이미지 파일입니다.")

        return image_bytes

    def send_mms(self,
                 recipients: List[str],
                 message: str,
                 title: str,
                 sender_number: str,
                 image_file: UploadedFile,
                 schedule_date: Optional[str] = None,
                 schedule_time: Optional[str] = None,
                 use_v2_api: bool = True) -> Dict[str, Any]:
        """포토(MMS) 발송"""
        try:
            if not isinstance(title, str) or not title.strip():
                raise SMSValidationError("포토 문자 제목을 입력해주세요.")
            if get_euckr_byte_length(title) > 40:
                raise SMSValidationError("제목은 40 Byte까지만 입력이 가능합니다.")
            if not isinstance(message, str) or not message.strip():
                raise SMSValidationError("메시지 내용을 입력해주세요.")
            if get_euckr_byte_length(message) > 2000:
                raise SMSValidationError("장문 메시지는 2000 Bytes까지만 입력이 가능합니다.")

            image_bytes = self._read_and_validate_mms_jpeg(image_file)
            formatted_recipients = self._validate_recipients(recipients)
            formatted_sender = self._validate_sender_number(sender_number)
            scheduled_datetime = self._format_datetime(schedule_date, schedule_time, max_days=31)

            # PHP http_build_query 호환: 0=010...&1=010... 순차 인덱스 인코딩
            to_query_string = urlencode({idx: phone for idx, phone in enumerate(formatted_recipients)})

            form_data = {
                'version': '1.0',
                'from': formatted_sender,
                'to': to_query_string,
                'title': title,
                'text': message,
                'date': scheduled_datetime or '',
            }
            files = {
                'image': ('mms_image.jpg', image_bytes, 'image/jpeg')
            }
            headers = {'secret': self._get_secret_header()}
            api_url = self.sms_api_url_v2 if use_v2_api else self.sms_api_url_v1
            return self._post_json(api_url, headers=headers, data=form_data, files=files, timeout=(5, 55))

        except SMSValidationError as e:
            return {"resultCode": -1, "message": str(e), "errorType": "validation", "requestNo": None, "msgType": "MMS"}
        except (requests.exceptions.RequestException, SMSUpstreamError):
            logger.exception("iwinv MMS API request failed")
            return {
                "resultCode": -1,
                "message": "포토 문자 발송 서버와의 통신에 실패했습니다.",
                "errorType": "upstream",
                "requestNo": None,
                "msgType": "MMS",
            }
        except Exception:
            logger.exception("Unexpected error during send_mms")
            return {
                "resultCode": -1,
                "message": "포토 문자 발송 중 내부 오류가 발생했습니다.",
                "errorType": "internal",
                "requestNo": None,
                "msgType": "MMS",
            }

    def send_auto_message(self,
                          recipients: List[str],
                          message: str,
                          sender_number: str,
                          title: Optional[str] = None,
                          schedule_date: Optional[str] = None,
                          schedule_time: Optional[str] = None,
                          use_v2_api: bool = True) -> Dict[str, Any]:
        """자동 메시지 타입 판별 발송 (EUC-KR 90 Byte 이하: SMS, 초과: LMS)"""
        message_bytes = get_euckr_byte_length(message or '')

        if message_bytes <= 90:
            return self.send_sms(
                recipients=recipients,
                message=message,
                sender_number=sender_number,
                schedule_date=schedule_date,
                schedule_time=schedule_time,
                use_v2_api=use_v2_api,
            )

        safe_title = (title or '').strip() or build_safe_lms_title(message, max_bytes=40)
        return self.send_lms(
            recipients=recipients,
            message=message,
            title=safe_title,
            sender_number=sender_number,
            schedule_date=schedule_date,
            schedule_time=schedule_time,
            use_v2_api=use_v2_api,
        )

    def send_kakao_alimtalk(self,
                            recipients: List[Dict[str, Any]],
                            template_code: str,
                            sender_number: str,
                            reserve: bool = False,
                            send_date: Optional[str] = None,
                            send_time: Optional[str] = None,
                            re_send: bool = False,
                            resend_type: str = 'Y',
                            resend_title: Optional[str] = None,
                            resend_content: Optional[str] = None) -> Dict[str, Any]:
        """카카오 알림톡 발송"""
        recipient_count = len(recipients) if isinstance(recipients, list) else 0
        try:
            if not isinstance(recipients, list) or not recipients or len(recipients) > 10000:
                raise SMSValidationError("수신자는 1명 이상 10,000명 이하여야 합니다.")
            if not isinstance(template_code, str) or not template_code.strip():
                raise SMSValidationError("알림톡 템플릿 코드를 입력해주세요.")

            seen_phones = set()
            formatted_recipients = []
            for recipient in recipients:
                if not isinstance(recipient, dict):
                    raise SMSValidationError("수신자 항목 형식이 올바르지 않습니다.")
                raw_phone = recipient.get('phone', '')
                if not isinstance(raw_phone, str) or not is_valid_korean_phone(raw_phone, allow_representative=False):
                    raise SMSValidationError(f"잘못된 전화번호 형식: {raw_phone}")
                phone = normalize_korean_phone_digits(raw_phone)
                if phone in seen_phones:
                    continue
                seen_phones.add(phone)

                params = recipient.get('template_param')
                if params is None:
                    params = []
                if not isinstance(params, list) or not all(isinstance(p, str) for p in params):
                    raise SMSValidationError("template_param은 문자열 리스트여야 합니다.")

                formatted_recipients.append({
                    "phone": phone,
                    "templateParam": params,
                })

            scheduled_datetime = None
            if reserve:
                if not send_date or not send_time:
                    raise SMSValidationError("예약 발송 시 날짜와 시간을 모두 입력해야 합니다.")
                scheduled_datetime = self._format_datetime(send_date, send_time, max_days=2)

            formatted_sender = self._validate_sender_number(sender_number)

            payload: Dict[str, Any] = {
                "templateCode": template_code.strip(),
                "reserve": "Y" if reserve else "N",
                "list": formatted_recipients,
            }
            if scheduled_datetime:
                payload["sendDate"] = scheduled_datetime

            if re_send:
                if resend_type not in ('Y', 'N'):
                    raise SMSValidationError("유효하지 않은 대체 발송 타입입니다.")
                payload.update({
                    "reSend": "Y",
                    "resendCallback": formatted_sender,
                    "resendType": resend_type,
                })
                if resend_type == "N":
                    if not isinstance(resend_content, str) or not resend_content.strip():
                        raise SMSValidationError("대체 발송 내용 타입이 직접 입력일 때 대체 문자 내용이 필요합니다.")
                    if len(resend_content) > 1000:
                        raise SMSValidationError("대체 발송 메시지는 1,000자까지만 입력이 가능합니다.")
                    payload["resendContent"] = resend_content
                    if resend_title:
                        if get_euckr_byte_length(resend_title) > 40:
                            raise SMSValidationError("대체 발송 제목은 40 Byte까지만 입력이 가능합니다.")
                        payload["resendTitle"] = resend_title
            else:
                payload["reSend"] = "N"

            headers = {
                'Content-Type': 'application/json;charset=UTF-8',
                'AUTH': self._get_kakao_auth_header(),
            }
            return self._post_json(self.kakao_api_url, headers=headers, json_payload=payload, timeout=(5, 25))

        except SMSValidationError as e:
            return {"code": -1, "message": str(e), "errorType": "validation", "success": 0, "fail": recipient_count}
        except (requests.exceptions.RequestException, SMSUpstreamError):
            logger.exception("iwinv Kakao API request failed")
            return {
                "code": -1,
                "message": "알림톡 발송 서버와의 통신에 실패했습니다.",
                "errorType": "upstream",
                "success": 0,
                "fail": recipient_count,
            }
        except Exception:
            logger.exception("Unexpected error during send_kakao_alimtalk")
            return {
                "code": -1,
                "message": "알림톡 발송 중 내부 오류가 발생했습니다.",
                "errorType": "internal",
                "success": 0,
                "fail": recipient_count,
            }

    @classmethod
    def get_error_message(cls, result_code: int) -> str:
        """결과 코드에 따른 에러 메시지 반환"""
        try:
            code_int = int(result_code)
        except (TypeError, ValueError):
            return f"알 수 없는 오류 (코드: {result_code})"
        return cls.SMS_ERROR_MESSAGES.get(code_int, f"알 수 없는 오류 (코드: {result_code})")

    @classmethod
    def get_kakao_error_message(cls, code: int) -> str:
        """카카오 알림톡 결과 코드에 따른 에러 메시지 반환"""
        try:
            code_int = int(code)
        except (TypeError, ValueError):
            return f"알 수 없는 오류 (코드: {code})"
        return cls.KAKAO_ERROR_MESSAGES.get(code_int, f"알 수 없는 오류 (코드: {code})")

    def get_send_history(self,
                         company_id: str,
                         start_date: str,
                         end_date: str,
                         request_no: Optional[str] = None,
                         page_num: int = 1,
                         page_size: int = 15,
                         phone: Optional[str] = None) -> Dict[str, Any]:
        """전송 내역 조회 (최근 90일 이내)"""
        try:
            if not isinstance(company_id, str) or not company_id.strip():
                raise SMSValidationError("조직 구분 ID가 필요합니다.")

            try:
                start_dt = datetime.strptime(str(start_date).strip(), "%Y-%m-%d").date()
                end_dt = datetime.strptime(str(end_date).strip(), "%Y-%m-%d").date()
            except ValueError:
                raise SMSValidationError("날짜 형식은 YYYY-MM-DD 형식이어야 합니다.")

            if start_dt > end_dt:
                raise SMSValidationError("시작일이 마감일보다 늦을 수 없습니다.")
            if (end_dt - start_dt).days > 90:
                raise SMSValidationError("조회 기간은 90일 이내만 가능합니다.")

            today_kst = timezone.localdate()
            if start_dt < today_kst - timedelta(days=90):
                raise SMSValidationError("최근 90일 이내의 전송 내역만 조회 가능합니다.")

            if page_num is not None and int(page_num) < 1:
                raise SMSValidationError("페이지 번호는 1 이상이어야 합니다.")
            if page_size is not None and (int(page_size) < 1 or int(page_size) > 1000):
                raise SMSValidationError("조회 건수는 1~1000건까지 가능합니다.")

            payload: Dict[str, Any] = {
                "version": "1.0",
                "companyid": company_id.strip(),
                "startDate": start_dt.strftime("%Y-%m-%d"),
                "endDate": end_dt.strftime("%Y-%m-%d"),
                "pageNum": str(page_num) if page_num is not None else "1",
            }
            if request_no:
                payload["requestNo"] = str(request_no)
            if phone:
                if not is_valid_korean_phone(phone, allow_representative=True):
                    raise SMSValidationError("유효하지 않은 전화번호 형식입니다.")
                payload["phone"] = normalize_korean_phone_digits(phone)

            headers = {
                'Content-Type': 'application/json;charset=UTF-8',
                'secret': self._get_secret_header(),
            }
            return self._post_json(self.history_api_url, headers=headers, json_payload=payload, timeout=(5, 25))

        except SMSValidationError as e:
            return {"resultCode": -1, "message": str(e), "errorType": "validation", "totalCount": 0, "list": []}
        except (requests.exceptions.RequestException, SMSUpstreamError):
            logger.exception("iwinv send history API request failed")
            return {
                "resultCode": -1,
                "message": "전송 내역 조회 서버와의 통신에 실패했습니다.",
                "errorType": "upstream",
                "totalCount": 0,
                "list": [],
            }
        except Exception:
            logger.exception("Unexpected error during get_send_history")
            return {
                "resultCode": -1,
                "message": "전송 내역 조회 중 내부 오류가 발생했습니다.",
                "errorType": "internal",
                "totalCount": 0,
                "list": [],
            }

    @classmethod
    def get_send_status_message(cls, msg_type: str, status_code: str) -> str:
        """전송 결과 코드에 따른 상태 메시지 반환"""
        normalized_type = (msg_type or '').strip().upper()
        code_key = str(status_code) if status_code is not None else ''
        if normalized_type == "SMS":
            return cls.SMS_STATUS_MESSAGES.get(code_key, f"알 수 없는 상태 코드: {status_code}")
        if normalized_type in ("LMS", "MMS"):
            return cls.LMS_MMS_STATUS_MESSAGES.get(code_key, f"알 수 없는 상태 코드: {status_code}")
        return f"알 수 없는 메시지 타입: {msg_type}"

    def get_balance(self) -> Dict[str, Any]:
        """잔액 조회"""
        try:
            payload = {"version": "1.0"}
            headers = {
                'Content-Type': 'application/json;charset=UTF-8',
                'secret': self._get_secret_header(),
            }
            result = self._post_json(self.balance_api_url, headers=headers, json_payload=payload, timeout=(5, 15))
            if 'resultCode' in result:
                result['code'] = result['resultCode']
            return result
        except (requests.exceptions.RequestException, SMSUpstreamError):
            logger.exception("iwinv balance API request failed")
            return {
                "code": -1,
                "message": "잔액 조회 서버와의 통신에 실패했습니다.",
                "errorType": "upstream",
                "charge": 0.0,
            }
        except Exception:
            logger.exception("Unexpected error during get_balance")
            return {
                "code": -1,
                "message": "잔액 조회 중 내부 오류가 발생했습니다.",
                "errorType": "internal",
                "charge": 0.0,
            }
