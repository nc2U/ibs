import json

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from ibs.models import (
    AccountSort, AccountSubD1, AccountSubD2, AccountSubD3,
    ProjectAccountD2, ProjectAccountD3, UserWidgetConfig,
    CalendarSchedule, WiseSaying, CompanyPhilosophy,
    validate_company_philosophy_core_values,
)

User = get_user_model()


# Ibs --------------------------------------------------------------------------
class AccountSortSerializer(serializers.ModelSerializer):
    class Meta:
        model = AccountSort
        fields = ('pk', 'name')


class AccountSubD1Serializer(serializers.ModelSerializer):
    class Meta:
        model = AccountSubD1
        fields = ('pk', 'sorts', 'code', 'name', 'description')


class AccountSubD2Serializer(serializers.ModelSerializer):
    class Meta:
        model = AccountSubD2
        fields = ('pk', 'd1', 'code', 'name', 'description')


class AccountSubD3Serializer(serializers.ModelSerializer):
    class Meta:
        model = AccountSubD3
        fields = ('pk', 'sort', 'd2', 'code', 'name', 'description', 'is_hide', 'is_special')
        read_only_fields = ('sort', 'd2', 'code', 'name', 'description', 'is_special')


class ProjectAccountD2Serializer(serializers.ModelSerializer):
    d1 = serializers.SlugRelatedField(read_only=True, slug_field='name')

    class Meta:
        model = ProjectAccountD2
        fields = ('pk', 'd1', 'code', 'name', 'description')


class ProjectAccountD3Serializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectAccountD3
        fields = ('pk', 'sort', 'd2', 'code', 'is_payment', 'is_related_contract', 'name', 'description')


class UserWidgetConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserWidgetConfig
        fields = ('pk', 'layouts', 'visible_widgets', 'version')

    @staticmethod
    def validate_layouts(value):
        if not isinstance(value, dict):
            raise serializers.ValidationError('레이아웃 설정(layouts)은 객체(dict) 형식이어야 합니다.')
        try:
            serialized_size = len(json.dumps(value, ensure_ascii=False).encode('utf-8'))
        except (TypeError, ValueError):
            raise serializers.ValidationError('레이아웃 설정(layouts)을 JSON으로 직렬화할 수 없습니다.')
        if serialized_size > 65536:
            raise serializers.ValidationError('레이아웃 설정(layouts)의 크기는 64KB를 초과할 수 없습니다.')
        return value

    @staticmethod
    def validate_visible_widgets(value):
        if not isinstance(value, list):
            raise serializers.ValidationError('표시 위젯 목록(visible_widgets)은 배열(list) 형식이어야 합니다.')
        if len(value) > 100:
            raise serializers.ValidationError('표시 위젯 목록(visible_widgets)은 최대 100개까지 설정할 수 있습니다.')
        cleaned = []
        seen = set()
        for idx, item in enumerate(value, start=1):
            if not isinstance(item, str):
                raise serializers.ValidationError(f'{idx}번째 위젯 ID는 문자열이어야 합니다.')
            stripped = item.strip()
            if not stripped or len(stripped) > 100:
                raise serializers.ValidationError(f'{idx}번째 위젯 ID는 1자 이상 100자 이하여야 합니다.')
            if stripped not in seen:
                seen.add(stripped)
                cleaned.append(stripped)
        return cleaned


class ScheduleCreatorSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = User
        fields = ('pk', 'username', 'name')

    @staticmethod
    def get_name(obj) -> str:
        if isinstance(obj, dict):
            return obj.get('name', '')
        return getattr(getattr(obj, 'profile', None), 'name', '') or ''


class CalendarScheduleSerializer(serializers.ModelSerializer):
    creator = ScheduleCreatorSerializer(read_only=True)

    class Meta:
        model = CalendarSchedule
        fields = ('pk', 'title', 'all_day', 'start_date', 'end_date', 'start_time',
                  'end_time', 'creator', 'created', 'updated')

    def validate(self, attrs):
        all_day = attrs.get('all_day', getattr(self.instance, 'all_day', True))
        start_date = attrs.get('start_date', getattr(self.instance, 'start_date', None))
        end_date = attrs.get('end_date', getattr(self.instance, 'end_date', None))
        start_time = attrs.get('start_time', getattr(self.instance, 'start_time', None))
        end_time = attrs.get('end_time', getattr(self.instance, 'end_time', None))

        if not all_day:
            if start_time is not None and ('start_time' in attrs or start_date is None):
                extracted_start = CalendarSchedule._extract_local_date(start_time)
                if extracted_start is not None:
                    start_date = extracted_start
                    attrs['start_date'] = extracted_start
            if end_time is not None and ('end_time' in attrs or end_date is None):
                extracted_end = CalendarSchedule._extract_local_date(end_time)
                if extracted_end is not None:
                    end_date = extracted_end
                    attrs['end_date'] = extracted_end
        else:
            if not start_date and start_time:
                extracted_start = CalendarSchedule._extract_local_date(start_time)
                if extracted_start is not None:
                    start_date = extracted_start
                    attrs['start_date'] = extracted_start
            if not end_date and end_time:
                extracted_end = CalendarSchedule._extract_local_date(end_time)
                if extracted_end is not None:
                    end_date = extracted_end
                    attrs['end_date'] = extracted_end

        if not start_date and not start_time:
            raise serializers.ValidationError({'start_date': '시작 일자 또는 시작 시간 중 하나는 필수입니다.'})

        if start_date and end_date and start_date > end_date:
            raise serializers.ValidationError({'end_date': '종료 일자는 시작 일자 이후여야 합니다.'})

        if not all_day and start_time and end_time and start_time > end_time:
            raise serializers.ValidationError({'end_time': '종료 시간은 시작 시간 이후여야 합니다.'})

        return attrs


class WiseSaySerializer(serializers.ModelSerializer):
    class Meta:
        model = WiseSaying
        fields = ('pk', 'saying_ko', 'saying_en', 'spoked_by')


class CompanyPhilosophySerializer(serializers.ModelSerializer):
    class Meta:
        model = CompanyPhilosophy
        fields = (
            'pk', 'purpose_label', 'purpose_title', 'purpose_lead', 'purpose_headline',
            'mission_label', 'mission_title', 'mission_badge', 'mission_headline',
            'values_label', 'values_title', 'core_values',
            'highlighted_value_no', 'is_active', 'updated_at',
        )

    @staticmethod
    def validate_core_values(value):
        try:
            return validate_company_philosophy_core_values(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)

    def validate(self, attrs):
        pinned_no = (attrs.get('highlighted_value_no', getattr(self.instance, 'highlighted_value_no', '')) or '').strip()
        if pinned_no:
            core_values = attrs.get('core_values', getattr(self.instance, 'core_values', []))
            valid_nos = {str(item.get('no', '')).strip() for item in (core_values or []) if isinstance(item, dict)}
            if pinned_no not in valid_nos:
                raise serializers.ValidationError({
                    'highlighted_value_no': f'강조 가치관 번호({pinned_no})가 core_values 목록에 존재하지 않습니다.'
                })
        return attrs
