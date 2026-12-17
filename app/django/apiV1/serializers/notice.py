from datetime import datetime, timedelta
from io import BytesIO

from django.utils import timezone
from PIL import Image, UnidentifiedImageError
from rest_framework import serializers

from apiV1.serializers.accounts import SimpleUserSerializer
from notice.models import (
    SalesBillIssue, RegisteredSenderNumber, MessageTemplate, MessageSendHistory,
    EmailNotice, EmailSendLog,
    format_korean_phone_canonical, is_valid_korean_phone, normalize_korean_phone_digits,
)
from notice.utils import get_euckr_byte_length


def _validate_active_sender_number(value: str) -> str:
    if not isinstance(value, str) or not is_valid_korean_phone(value, allow_representative=True):
        raise serializers.ValidationError("올바른 국내 발신번호 형식이 아닙니다.")
    target_digits = normalize_korean_phone_digits(value)
    active_numbers = RegisteredSenderNumber.objects.filter(is_active=True).values_list('phone_number', flat=True)
    if not any(normalize_korean_phone_digits(num) == target_digits for num in active_numbers):
        raise serializers.ValidationError("사전 등록되고 활성화된 발신번호가 아닙니다.")
    return value.strip()


def _validate_schedule_window(scheduled_send, schedule_date, schedule_time, *, max_days: int = 31):
    if not scheduled_send:
        return None, None
    if not schedule_date or not schedule_time:
        raise serializers.ValidationError("예약 발송 시 발송 날짜와 시간을 모두 입력해야 합니다.")
    tz = timezone.get_current_timezone()
    aware_dt = timezone.make_aware(datetime.combine(schedule_date, schedule_time), tz)
    now_kst = timezone.localtime(timezone.now(), tz)
    if aware_dt < now_kst + timedelta(minutes=15):
        raise serializers.ValidationError("예약 발송은 현재 시간 기준 15분 이후부터 가능합니다.")
    if aware_dt > now_kst + timedelta(days=max_days):
        raise serializers.ValidationError(f"예약 발송은 최대 {max_days}일 이내까지만 가능합니다.")
    return schedule_date, schedule_time


def _validate_no_crlf(value: str, field_label: str) -> str:
    if value and ('\r' in value or '\n' in value):
        raise serializers.ValidationError(f"{field_label}에 줄바꿈 문자를 포함할 수 없습니다.")
    return value


# Notice --------------------------------------------------------------------------
class SalesBillIssueSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = SalesBillIssue
        fields = ('pk', 'project', 'now_payment_order', 'host_name', 'host_tel',
                  'agency', 'agency_tel', 'bank_account1', 'bank_number1', 'bank_host1',
                  'bank_account2', 'bank_number2', 'bank_host2', 'zipcode', 'address1',
                  'address2', 'address3', 'title', 'content', 'creator', 'updated')

    def validate(self, attrs):
        if self.instance is not None and 'project' in attrs and attrs['project'] != self.instance.project:
            raise serializers.ValidationError({'project': '기존 고지서의 프로젝트는 변경할 수 없습니다.'})
        order = attrs.get('now_payment_order', getattr(self.instance, 'now_payment_order', None))
        project = attrs.get('project', getattr(self.instance, 'project', None))
        if order and project:
            if order.project_id != project.id:
                raise serializers.ValidationError({'now_payment_order': '현재 발행회차(now_payment_order)는 해당 프로젝트에 속해야 합니다.'})
        return attrs


# Backward compatibility alias
SallesBillIssueSerializer = SalesBillIssueSerializer


# Registered Sender Number --------------------------------------------------------
class RegisteredSenderNumberSerializer(serializers.ModelSerializer):
    """등록된 발신번호 시리얼라이저"""

    class Meta:
        model = RegisteredSenderNumber
        fields = ('id', 'phone_number', 'label', 'is_active', 'created_at', 'updated_at')
        read_only_fields = ('is_active', 'created_at', 'updated_at')

    @staticmethod
    def validate_phone_number(value):
        """국내 발신번호 유효성 검사 (9~11자리 및 8자리 대표번호)"""
        if not is_valid_korean_phone(value, allow_representative=True):
            raise serializers.ValidationError("올바른 국내 발신번호 형식이 아닙니다.")
        return format_korean_phone_canonical(value, allow_representative=True)

    def validate(self, attrs):
        if 'phone_number' in attrs:
            target_digits = normalize_korean_phone_digits(attrs['phone_number'])
            qs = RegisteredSenderNumber.objects.filter(is_active=True)
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            for num in qs.values_list('phone_number', flat=True):
                if normalize_korean_phone_digits(num) == target_digits:
                    raise serializers.ValidationError({'phone_number': '이미 등록된 활성 발신번호입니다.'})
        return attrs


# Message Template ----------------------------------------------------------------
class MessageTemplateSerializer(serializers.ModelSerializer):
    """메시지 템플릿 시리얼라이저"""
    content = serializers.CharField(max_length=4000)

    class Meta:
        model = MessageTemplate
        fields = ('id', 'template_code', 'title', 'message_type', 'content', 'variables', 'is_active',
                  'created_by', 'created_at', 'updated_at')
        read_only_fields = ('is_active', 'created_by', 'created_at', 'updated_at')

    @staticmethod
    def validate_message_type(value):
        """메시지 타입 유효성 검사"""
        valid_types = ['SMS', 'LMS', 'MMS', 'KAKAO']
        if value not in valid_types:
            raise serializers.ValidationError(f"메시지 타입은 {', '.join(valid_types)} 중 하나여야 합니다.")
        return value

    @staticmethod
    def validate_variables(value):
        if value is not None:
            if not isinstance(value, list) or len(value) > 50 or not all(
                isinstance(v, str) and len(v) <= 50 for v in value
            ):
                raise serializers.ValidationError(
                    '변수 목록(variables)은 50자 이하 문자열 배열(최대 50개)이어야 합니다.'
                )
        return value

    def validate(self, data):
        """카카오 알림톡 템플릿의 경우 template_code 필수 검사 (PATCH 부분 수정 포함)"""
        message_type = data.get('message_type', getattr(self.instance, 'message_type', 'SMS'))
        template_code = data.get('template_code', getattr(self.instance, 'template_code', ''))
        if message_type == 'KAKAO' and not (template_code and str(template_code).strip()):
            raise serializers.ValidationError({'template_code': '카카오 알림톡 템플릿은 승인된 템플릿 코드가 필수입니다.'})
        return data


# SMS/MMS Message Serializers -------------------------------------------------------
class SMSMessageSerializer(serializers.Serializer):
    """SMS/LMS 메시지 발송 시리얼라이저"""
    message_type = serializers.ChoiceField(
        choices=[('SMS', 'SMS (90자 이내)'), ('LMS', 'LMS (장문메시지)'), ('AUTO', '자동 판별')],
        default='AUTO',
        help_text="메시지 타입"
    )
    message = serializers.CharField(
        max_length=2000,
        required=False,
        allow_blank=True,
        help_text="메시지 내용 (SMS: 90byte, LMS: 2000byte)"
    )
    title = serializers.CharField(
        max_length=40,
        required=False,
        allow_blank=True,
        help_text="제목 (LMS용, 최대 40byte)"
    )
    sender_number = serializers.CharField(
        max_length=20,
        help_text="발신번호"
    )
    recipients = serializers.ListField(
        child=serializers.CharField(max_length=20),
        required=False,
        allow_empty=True,
        max_length=1000,
        help_text="수신자 번호 리스트 (최대 1000명)"
    )
    is_personalized = serializers.BooleanField(
        default=False,
        required=False,
        help_text="수신자별 개별(변수 치환) 메시지 여부"
    )
    personalized_recipients = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        allow_empty=True,
        max_length=1000,
        help_text="개별 메시지 수신자 리스트 [{'phone': '01012345678', 'message': '내용'}]"
    )
    scheduled_send = serializers.BooleanField(
        default=False,
        help_text="예약 발송 여부"
    )
    schedule_date = serializers.DateField(
        required=False,
        allow_null=True,
        help_text="예약 발송 날짜 (YYYY-MM-DD)"
    )
    schedule_time = serializers.TimeField(
        required=False,
        allow_null=True,
        help_text="예약 발송 시간 (HH:mm)"
    )
    use_v2_api = serializers.BooleanField(
        default=True,
        help_text="v2 API 사용 여부"
    )
    company_id = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
        help_text="조직 구분 ID (히스토리 저장용)"
    )
    project = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text="프로젝트 ID (히스토리 저장용)"
    )

    @staticmethod
    def validate_sender_number(value):
        return _validate_active_sender_number(value)

    @staticmethod
    def _validate_phone_value(phone: str) -> None:
        if not is_valid_korean_phone(phone, allow_representative=False):
            raise serializers.ValidationError(f"잘못된 전화번호 형식: {phone}")

    def validate(self, data):
        """전체 유효성 검사"""
        is_personalized = data.get('is_personalized', False)
        personalized_recipients = data.get('personalized_recipients') or []
        recipients = data.get('recipients') or []
        message = data.get('message') or ''

        if is_personalized:
            if not personalized_recipients:
                raise serializers.ValidationError(
                    {'personalized_recipients': "개별 발송 수신자 목록을 1건 이상 입력해야 합니다."}
                )
            seen_phones = set()
            deduped_items = []
            for idx, item in enumerate(personalized_recipients):
                if not isinstance(item, dict):
                    raise serializers.ValidationError(
                        {'personalized_recipients': f"수신자 {idx + 1}번째: 올바른 객체 형식이 아닙니다."}
                    )
                raw_phone = item.get('phone')
                phone = raw_phone.strip() if isinstance(raw_phone, str) else ''
                item_msg = item.get('message')
                item_msg = item_msg if isinstance(item_msg, str) else ''
                if not phone:
                    raise serializers.ValidationError(
                        {'personalized_recipients': f"수신자 {idx + 1}번째: 전화번호(phone)가 필요합니다."}
                    )
                self._validate_phone_value(phone)
                if not item_msg.strip():
                    raise serializers.ValidationError(
                        {'personalized_recipients': f"수신자 {idx + 1}번째: 메시지 내용(message)이 필요합니다."}
                    )
                if get_euckr_byte_length(item_msg) > 2000:
                    raise serializers.ValidationError(
                        {'personalized_recipients': f"수신자 {idx + 1}번째: 메시지는 2000 bytes까지만 입력 가능합니다."}
                    )
                digits = normalize_korean_phone_digits(phone)
                if digits in seen_phones:
                    continue
                seen_phones.add(digits)
                deduped_items.append({'phone': phone, 'message': item_msg})
            data['personalized_recipients'] = deduped_items
        else:
            if not str(message).strip():
                raise serializers.ValidationError({'message': "이 필드는 필수 항목입니다."})
            if not recipients:
                raise serializers.ValidationError({'recipients': "이 필드는 필수 항목입니다."})

        s_date, s_time = _validate_schedule_window(
            data.get('scheduled_send', False),
            data.get('schedule_date'),
            data.get('schedule_time'),
            max_days=31,
        )
        data['schedule_date'] = s_date
        data['schedule_time'] = s_time

        if data.get('message_type') == 'LMS' and not (data.get('title') or '').strip():
            raise serializers.ValidationError("LMS 발송 시 제목이 필요합니다.")

        return data

    @staticmethod
    def validate_message(value):
        """메시지 내용 유효성 검사 (EUC-KR 바이트 기준)"""
        if value and get_euckr_byte_length(value) > 2000:
            raise serializers.ValidationError("메시지는 2000 bytes까지만 입력 가능합니다.")
        return value

    @staticmethod
    def validate_title(value):
        """제목 유효성 검사 (EUC-KR 바이트 기준 및 CRLF 차단)"""
        if value:
            _validate_no_crlf(value, "제목")
            if get_euckr_byte_length(value) > 40:
                raise serializers.ValidationError("제목은 40 bytes까지만 입력 가능합니다.")
        return value

    @classmethod
    def validate_recipients(cls, value):
        """수신자 번호 유효성 검사 및 중복 제거"""
        if len(value) > 1000:
            raise serializers.ValidationError("수신자는 최대 1000명까지 가능합니다.")
        seen = set()
        deduped = []
        for phone in value:
            cls._validate_phone_value(phone)
            digits = normalize_korean_phone_digits(phone)
            if digits not in seen:
                seen.add(digits)
                deduped.append(phone.strip())
        return deduped


class MMSMessageSerializer(serializers.Serializer):
    """MMS 메시지 발송 시리얼라이저"""
    title = serializers.CharField(
        max_length=40,
        help_text="제목 (최대 40byte)"
    )
    message = serializers.CharField(
        max_length=2000,
        help_text="메시지 내용 (최대 2000byte)"
    )
    sender_number = serializers.CharField(
        max_length=20,
        help_text="발신번호"
    )
    recipients = serializers.ListField(
        child=serializers.CharField(max_length=20),
        min_length=1,
        max_length=1000,
        help_text="수신자 번호 리스트 (최대 1000명)"
    )
    image = serializers.ImageField(
        help_text="이미지 파일 (100KB 미만 JPG)"
    )
    scheduled_send = serializers.BooleanField(default=False, help_text="예약 발송 여부")
    schedule_date = serializers.DateField(required=False, allow_null=True, help_text="예약 발송 날짜 (YYYY-MM-DD)")
    schedule_time = serializers.TimeField(required=False, allow_null=True, help_text="예약 발송 시간 (HH:mm)")
    use_v2_api = serializers.BooleanField(default=True, help_text="v2 API 사용 여부")
    company_id = serializers.CharField(max_length=100, required=False, allow_blank=True)
    project = serializers.IntegerField(required=False, allow_null=True)

    @staticmethod
    def validate_sender_number(value):
        return _validate_active_sender_number(value)

    @staticmethod
    def validate_title(value):
        if not value or not value.strip():
            raise serializers.ValidationError("포토 문자 제목을 입력해주세요.")
        _validate_no_crlf(value, "제목")
        if get_euckr_byte_length(value) > 40:
            raise serializers.ValidationError("제목은 40 bytes까지만 입력 가능합니다.")
        return value

    @staticmethod
    def validate_message(value):
        if not value or not value.strip():
            raise serializers.ValidationError("메시지 내용을 입력해주세요.")
        if get_euckr_byte_length(value) > 2000:
            raise serializers.ValidationError("메시지는 2000 bytes까지만 입력 가능합니다.")
        return value

    @staticmethod
    def validate_recipients(value):
        if len(value) > 1000:
            raise serializers.ValidationError("수신자는 최대 1000명까지 가능합니다.")
        seen = set()
        deduped = []
        for phone in value:
            if not is_valid_korean_phone(phone, allow_representative=False):
                raise serializers.ValidationError(f"잘못된 전화번호 형식: {phone}")
            digits = normalize_korean_phone_digits(phone)
            if digits not in seen:
                seen.add(digits)
                deduped.append(phone.strip())
        return deduped

    @staticmethod
    def validate_image(value):
        """실제 JPEG 바이너리 및 100KB 미만 크기 검증"""
        if hasattr(value, 'seek'):
            value.seek(0)
        raw = value.read(100 * 1024)
        if hasattr(value, 'seek'):
            value.seek(0)

        if not raw:
            raise serializers.ValidationError("빈 이미지 파일은 업로드할 수 없습니다.")
        if len(raw) >= 100 * 1024:
            raise serializers.ValidationError("이미지는 100KB 미만이어야 합니다.")
        if raw[:3] != b'\xff\xd8\xff':
            raise serializers.ValidationError("실제 JPG(JPEG) 이미지 파일만 업로드 가능합니다.")
        try:
            with Image.open(BytesIO(raw)) as img:
                img.verify()
                if img.format != 'JPEG':
                    raise serializers.ValidationError("실제 JPG(JPEG) 이미지 파일만 업로드 가능합니다.")
        except (UnidentifiedImageError, OSError):
            raise serializers.ValidationError("유효하지 않거나 손상된 JPG 이미지 파일입니다.")
        return value

    def validate(self, data):
        s_date, s_time = _validate_schedule_window(
            data.get('scheduled_send', False),
            data.get('schedule_date'),
            data.get('schedule_time'),
            max_days=31,
        )
        data['schedule_date'] = s_date
        data['schedule_time'] = s_time
        return data


class KakaoMessageSerializer(serializers.Serializer):
    """카카오 알림톡 메시지 발송 시리얼라이저"""
    template_code = serializers.CharField(
        max_length=50,
        help_text="승인된 템플릿 코드"
    )
    recipients = serializers.ListField(
        child=serializers.DictField(),
        min_length=1,
        max_length=10000,
        help_text="수신자 정보 리스트 [{'phone': '01012345678', 'template_param': ['값1', '값2']}]"
    )
    sender_number = serializers.CharField(
        max_length=20,
        help_text="발신번호 (사전 등록된 번호)"
    )
    scheduled_send = serializers.BooleanField(
        default=False,
        help_text="예약 발송 여부"
    )
    schedule_date = serializers.DateField(
        required=False,
        allow_null=True,
        help_text="예약 발송 날짜 (YYYY-MM-DD)"
    )
    schedule_time = serializers.TimeField(
        required=False,
        allow_null=True,
        help_text="예약 발송 시간 (HH:mm)"
    )
    re_send = serializers.BooleanField(
        default=False,
        help_text="실패 시 대체 문자 발송 여부"
    )
    resend_type = serializers.ChoiceField(
        choices=[('Y', '알림톡 내용'), ('N', '직접 입력')],
        default='Y',
        help_text="대체 발송 내용 타입"
    )
    resend_title = serializers.CharField(
        max_length=40,
        required=False,
        allow_blank=True,
        help_text="대체 문자 제목 (LMS용)"
    )
    resend_content = serializers.CharField(
        max_length=1000,
        required=False,
        allow_blank=True,
        help_text="대체 문자 내용"
    )
    company_id = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
        help_text="조직 구분 ID (히스토리 저장용)"
    )
    project = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text="프로젝트 ID (히스토리 저장용)"
    )

    @staticmethod
    def validate_sender_number(value):
        return _validate_active_sender_number(value)

    @staticmethod
    def validate_resend_title(value):
        if value:
            _validate_no_crlf(value, "대체 발송 제목")
            if get_euckr_byte_length(value) > 40:
                raise serializers.ValidationError("대체 발송 제목은 40 bytes까지만 입력 가능합니다.")
        return value

    @staticmethod
    def validate_recipients(value):
        """수신자 정보 유효성 검사 및 중복 제거"""
        if len(value) > 10000:
            raise serializers.ValidationError("수신자는 최대 10,000명까지 가능합니다.")

        seen = set()
        deduped = []
        for i, recipient in enumerate(value):
            if not isinstance(recipient, dict) or 'phone' not in recipient:
                raise serializers.ValidationError(f"수신자 {i + 1}번째: 전화번호(phone)가 필요합니다.")
            raw_phone = recipient.get('phone')
            if not isinstance(raw_phone, str) or not is_valid_korean_phone(raw_phone, allow_representative=False):
                raise serializers.ValidationError(f"수신자 {i + 1}번째: 잘못된 전화번호 형식 - {raw_phone}")

            params = recipient.get('template_param', [])
            if params is None:
                params = []
            if not isinstance(params, list) or len(params) > 50 or not all(
                isinstance(p, str) and len(p) <= 500 for p in params
            ):
                raise serializers.ValidationError(
                    f"수신자 {i + 1}번째: template_param은 문자열 리스트(최대 50개)여야 합니다."
                )

            digits = normalize_korean_phone_digits(raw_phone)
            if digits in seen:
                continue
            seen.add(digits)
            deduped.append({'phone': raw_phone.strip(), 'template_param': params})

        return deduped

    def validate(self, data):
        """전체 유효성 검사"""
        s_date, s_time = _validate_schedule_window(
            data.get('scheduled_send', False),
            data.get('schedule_date'),
            data.get('schedule_time'),
            max_days=2,
        )
        data['schedule_date'] = s_date
        data['schedule_time'] = s_time

        if data.get('re_send', False):
            if data.get('resend_type') == 'N' and not (data.get('resend_content') or '').strip():
                raise serializers.ValidationError(
                    "대체 발송 내용 타입이 '직접 입력'일 때 대체 문자 내용이 필요합니다."
                )

        return data


class SMSHistoryQuerySerializer(serializers.Serializer):
    """SMS 전송 내역 조회 시리얼라이저"""
    company_id = serializers.CharField(
        max_length=100,
        help_text="조직(업체) 발송 아이디"
    )
    start_date = serializers.DateField(
        help_text="발송 요청 시작일자 (YYYY-MM-DD)"
    )
    end_date = serializers.DateField(
        help_text="발송 요청 마감일자 (YYYY-MM-DD)"
    )
    request_no = serializers.CharField(
        max_length=50,
        required=False,
        allow_blank=True,
        help_text="메시지 발송요청 고유번호"
    )
    page_num = serializers.IntegerField(
        default=1,
        min_value=1,
        help_text="페이지 번호 (기본:1)"
    )
    page_size = serializers.IntegerField(
        default=15,
        min_value=1,
        max_value=1000,
        help_text="조회 건수 (기본:15, 최대:1000) - 주의: iwinv API 버그로 인해 실제로는 사용되지 않음"
    )
    phone = serializers.CharField(
        max_length=20,
        required=False,
        allow_blank=True,
        help_text="수신번호"
    )

    def validate(self, data):
        """전체 유효성 검사"""
        start_date = data.get('start_date')
        end_date = data.get('end_date')

        if start_date and end_date:
            if start_date > end_date:
                raise serializers.ValidationError("시작일이 마감일보다 늦을 수 없습니다.")
            if (end_date - start_date).days > 90:
                raise serializers.ValidationError("조회 기간은 90일 이내만 가능합니다.")
            if start_date < timezone.localdate() - timedelta(days=90):
                raise serializers.ValidationError("최근 90일 이내의 전송 내역만 조회 가능합니다.")

        return data

    @staticmethod
    def validate_phone(value):
        """전화번호 유효성 검사"""
        if value and not is_valid_korean_phone(value, allow_representative=True):
            raise serializers.ValidationError(f"잘못된 전화번호 형식: {value}")
        return value


# Message Send History ------------------------------------------------------------
class MessageSendHistorySerializer(serializers.ModelSerializer):
    """메시지 발송 기록 시리얼라이저"""
    sent_by = SimpleUserSerializer(read_only=True)

    class Meta:
        model = MessageSendHistory
        fields = (
            'id', 'message_type', 'sender_number', 'message_content', 'title',
            'recipients', 'recipient_count', 'sent_at', 'request_no', 'company_id',
            'project', 'scheduled_send', 'schedule_datetime', 'sent_by', 'created'
        )
        read_only_fields = ('id', 'sent_by', 'created')


class MessageSendHistoryListSerializer(serializers.ModelSerializer):
    """메시지 발송 기록 목록 시리얼라이저 (경량화)"""
    sent_by = SimpleUserSerializer(read_only=True)

    class Meta:
        model = MessageSendHistory
        fields = ('id', 'message_type', 'sender_number', 'title', 'message_content', 'recipient_count',
                  'sent_at', 'request_no', 'scheduled_send', 'sent_by', 'created')
        read_only_fields = ('id', 'sent_by', 'created')


# Post Label ----------------------------------------------------------------------
class PostLabelSerializer(serializers.Serializer):
    """우편 라벨 출력용 시리얼라이저"""
    id = serializers.IntegerField(read_only=True)
    contractor_id = serializers.IntegerField(source='contractor.id', read_only=True)
    contractor_name = serializers.CharField(source='contractor.name', read_only=True)
    contract_id = serializers.IntegerField(source='contractor.contract.id', read_only=True, allow_null=True)
    contract_serial = serializers.CharField(source='contractor.contract.serial_number', read_only=True, allow_null=True)
    order_group_id = serializers.IntegerField(source='contractor.contract.order_group.id', read_only=True, allow_null=True)
    order_group_name = serializers.CharField(source='contractor.contract.order_group.name', read_only=True, allow_null=True)
    unit_type_name = serializers.CharField(source='contractor.contract.unit_type.name', read_only=True, allow_null=True)

    # 동호수
    building_name = serializers.SerializerMethodField()
    unit_name = serializers.SerializerMethodField()
    unit_info = serializers.SerializerMethodField()

    # 주민등록 주소
    id_zipcode = serializers.CharField(read_only=True)
    id_address1 = serializers.CharField(read_only=True)
    id_address2 = serializers.CharField(read_only=True)
    id_address3 = serializers.CharField(read_only=True)

    # 우편송부 주소
    dm_zipcode = serializers.CharField(read_only=True)
    dm_address1 = serializers.CharField(read_only=True)
    dm_address2 = serializers.CharField(read_only=True)
    dm_address3 = serializers.CharField(read_only=True)

    # 조합 주소 (수령지 우선)
    effective_zipcode = serializers.SerializerMethodField()
    effective_address1 = serializers.SerializerMethodField()
    effective_address2 = serializers.SerializerMethodField()
    effective_address3 = serializers.SerializerMethodField()
    has_dm_address = serializers.SerializerMethodField()

    def _get_house_unit(self, obj):
        if not hasattr(obj, '_cached_house_unit'):
            contract = getattr(obj.contractor, 'contract', None)
            if contract and contract.key_unit and hasattr(contract.key_unit, 'houseunit'):
                obj._cached_house_unit = contract.key_unit.houseunit
            else:
                obj._cached_house_unit = None
        return obj._cached_house_unit

    def get_building_name(self, obj):
        hu = self._get_house_unit(obj)
        return hu.building_unit.name if hu and hu.building_unit else ''

    def get_unit_name(self, obj):
        hu = self._get_house_unit(obj)
        return hu.name if hu else ''

    def get_unit_info(self, obj):
        hu = self._get_house_unit(obj)
        if hu:
            bldg = hu.building_unit.name if hu.building_unit else ''
            return f'{bldg} {hu.name}'
        return ''

    def get_has_dm_address(self, obj):
        if not hasattr(obj, '_cached_has_dm'):
            obj._cached_has_dm = bool(obj.dm_address1 and obj.dm_address1.strip())
        return obj._cached_has_dm

    def get_effective_zipcode(self, obj):
        return obj.dm_zipcode if self.get_has_dm_address(obj) else obj.id_zipcode

    def get_effective_address1(self, obj):
        return obj.dm_address1 if self.get_has_dm_address(obj) else obj.id_address1

    def get_effective_address2(self, obj):
        return obj.dm_address2 if self.get_has_dm_address(obj) else obj.id_address2

    def get_effective_address3(self, obj):
        return obj.dm_address3 if self.get_has_dm_address(obj) else obj.id_address3


# Email Notice --------------------------------------------------------------------
class EmailSendLogSerializer(serializers.ModelSerializer):
    """이메일 발송 로그 시리얼라이저"""
    contractor_name = serializers.CharField(source='contractor.name', read_only=True)

    class Meta:
        model = EmailSendLog
        fields = (
            'id', 'email_notice', 'contractor', 'contractor_name',
            'recipient_name', 'recipient_email', 'unit_info',
            'status', 'error_message', 'sent_at'
        )
        read_only_fields = ('id', 'sent_at')


class EmailNoticeSerializer(serializers.ModelSerializer):
    """이메일 공지 상세 및 생성 시리얼라이저"""
    sent_by = SimpleUserSerializer(read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    send_logs = EmailSendLogSerializer(many=True, read_only=True)

    class Meta:
        model = EmailNotice
        fields = (
            'id', 'project', 'title', 'content', 'sender_name', 'sender_email',
            'total_recipients', 'success_count', 'fail_count',
            'status', 'status_display', 'sent_by', 'created', 'completed_at', 'send_logs'
        )
        read_only_fields = (
            'id', 'total_recipients', 'success_count', 'fail_count',
            'status', 'sent_by', 'created', 'completed_at'
        )


class EmailNoticeListSerializer(serializers.ModelSerializer):
    """이메일 공지 목록 시리얼라이저 (경량화)"""
    sent_by = SimpleUserSerializer(read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = EmailNotice
        fields = (
            'id', 'project', 'title', 'sender_name', 'sender_email',
            'total_recipients', 'success_count', 'fail_count',
            'status', 'status_display', 'sent_by', 'created', 'completed_at'
        )
        read_only_fields = ('id', 'sent_by', 'created')


class CustomRecipientSerializer(serializers.Serializer):
    """이메일 수동 지정 수신자 항목 검증용"""
    contractor_id = serializers.IntegerField(required=False, allow_null=True)
    name = serializers.CharField(max_length=50)
    email = serializers.EmailField(max_length=254)
    unit_info = serializers.CharField(max_length=50, required=False, allow_blank=True, allow_null=True, default='')

    @staticmethod
    def validate_unit_info(value):
        return (value or '').strip()


class EmailSendRequestSerializer(serializers.Serializer):
    """이메일 발송 요청 바디 검증용"""
    project = serializers.IntegerField(required=True)
    title = serializers.CharField(max_length=150, required=True)
    content = serializers.CharField(max_length=200000, required=True)
    sender_name = serializers.CharField(max_length=50, required=False, allow_blank=True, default='')
    sender_email = serializers.EmailField(required=False, allow_blank=True, default='')
    order_group = serializers.IntegerField(required=False, allow_null=True)
    building = serializers.IntegerField(required=False, allow_null=True)
    contractor_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True, max_length=2000, default=list
    )
    custom_recipients = serializers.ListField(
        child=CustomRecipientSerializer(), required=False, allow_empty=True, max_length=2000, default=list
    )

    @staticmethod
    def validate_title(value):
        return _validate_no_crlf(value, "이메일 제목")

    @staticmethod
    def validate_sender_name(value):
        return _validate_no_crlf(value, "발신자명")
