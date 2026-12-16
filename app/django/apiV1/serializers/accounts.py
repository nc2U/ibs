import logging
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from rest_framework import serializers

logger = logging.getLogger(__name__)


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 'yes', 'on')
    return bool(value)

from accounts.models import User, Profile, Todo, DocScrape, PostScrape, FCMDevice, Notification
from forum.models import Post
from docs.models import Document
from work.models.issue import Issue
from work.models.project import IssueProject


# Accounts --------------------------------------------------------------------------
class SimpleUserSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField(read_only=True)
    email = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = User
        fields = ('pk', 'username', 'name', 'email')

    def get_name(self, obj) -> str:
        if isinstance(obj, dict):
            return obj.get('name', '')
        return getattr(getattr(obj, 'profile', None), 'name', '') or ''

    def get_email(self, obj) -> str:
        if isinstance(obj, dict):
            return obj.get('email', '')
        return getattr(obj, 'email', '') or ''


class ProfileInUserSerializer(serializers.ModelSerializer):
    image = serializers.ImageField(use_url=True, allow_empty_file=False, required=False)
    sign_image = serializers.ImageField(use_url=True, allow_empty_file=False, required=False)

    class Meta:
        model = Profile
        fields = ('pk', 'name', 'birth_date', 'cell_phone', 'image', 'sign_image', 'sign_type',
                  'auto_watch_created', 'auto_watch_assigned',
                  'meeting_created_notification', 'meeting_confirmed_notification')


class IssueProjectInUserSerializer(serializers.ModelSerializer):
    class Meta:
        model = IssueProject
        fields = ('pk', 'slug', 'name')


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        help_text='변경할 필요가 없으면 비워 두십시오.',
        style={'input_type': 'password', 'placeholder': '비밀번호'}
    )
    profile = ProfileInUserSerializer(read_only=True)
    is_hq_staff = serializers.SerializerMethodField(read_only=True)
    has_staff = serializers.SerializerMethodField(read_only=True)
    staff_name = serializers.SerializerMethodField(read_only=True)
    staff_duty = serializers.SerializerMethodField(read_only=True)
    staff_phone = serializers.SerializerMethodField(read_only=True)
    staff_fax = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = User
        fields = ('pk', 'email', 'username', 'is_active', 'is_superuser', 'is_staff',
                  'work_manager', 'date_joined', 'password', 'profile', 'last_login',
                  'is_hq_staff', 'has_staff', 'staff_name', 'staff_duty',
                  'staff_phone', 'staff_fax')
        read_only_fields = ('date_joined', 'last_login')

    @staticmethod
    def get_staff_name(obj):
        staff = getattr(obj, 'staff', None)
        return staff.name if staff else ''

    @staticmethod
    def get_staff_phone(obj):
        staff = getattr(obj, 'staff', None)
        return staff.direct_phone if (staff and staff.direct_phone) else ''

    @staticmethod
    def get_staff_fax(obj):
        staff = getattr(obj, 'staff', None)
        return staff.direct_fax if (staff and staff.direct_fax) else ''

    @staticmethod
    def get_staff_duty(obj):
        staff = getattr(obj, 'staff', None)
        if not staff:
            return ''
        if hasattr(staff, 'executive') and staff.executive and staff.executive.rank:
            return staff.executive.rank.name
        if staff.duty:
            return staff.duty.name
        return ''

    @staticmethod
    def get_is_hq_staff(obj):
        if obj.is_superuser:
            return True
        return any(m.project and m.project.type == '1' for m in obj.member_set.all())

    @staticmethod
    def get_has_staff(obj):
        if obj.is_superuser:
            return True
        return hasattr(obj, 'staff') and obj.staff is not None

    def create(self, validated_data):
        password = validated_data.get('password')
        if not password:
            raise serializers.ValidationError({'password': ['비밀번호를 입력해 주세요.']})

        user = User(email=validated_data['email'],
                    username=validated_data['username'])
        user.set_password(password)
        user.save()

        try:
            # 회원가입 환영 메일 보내기
            subject = f'[IBS] 워크스페이스 {user.username}님, 회원가입을 환영합니다.'
            message = (
                f'안녕하세요, {user.username}님.\n\n'
                'IBS 워크스페이스 회원가입을 환영합니다.\n\n'
                '회원가입은 정상적으로 완료되었으며, '
                '업무용 시스템 이용을 위해서는 관리자의 승인이 필요합니다.\n'
                '관리자의 승인 후 서비스를 이용하실 수 있습니다.\n\n'
                f'승인이 지연되는 경우 관리자({settings.DEFAULT_FROM_EMAIL})에게 문의해 주시기 바랍니다.'
            )
            send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [user.email])

            # 관리자에게 회원가입 메일 보내기
            subject = f'[IBS] 워크스페이스 신규 회원가입 알림 ({user.username})'
            message = (
                'IBS 워크스페이스에 신규 회원가입이 접수되었습니다.\n\n'
                f'사용자명 : {user.username}\n'
                f'이메일 : {user.email}\n\n'
                f'승인 페이지: {settings.DOMAIN_HOST}/#/settings/authorization\n'
                '관리자 페이지에서 가입 승인 여부를 확인해 주세요.'
            )
            send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [settings.DEFAULT_FROM_EMAIL])
        except Exception as e:
            logger.error(f"회원가입 환영/알림 메일 발송 실패: {e}")

        return user

    def update(self, instance, validated_data):
        request = self.context.get('request')
        is_superuser = bool(request and request.user.is_authenticated and request.user.is_superuser)
        is_admin = bool(
            request and request.user.is_authenticated and (
                request.user.is_superuser or getattr(request.user, 'work_manager', False)
            )
        )
        if not is_superuser:
            for super_restricted in ('is_superuser', 'is_staff', 'is_system'):
                validated_data.pop(super_restricted, None)
        if not is_admin:
            for admin_restricted in ('work_manager', 'is_active'):
                validated_data.pop(admin_restricted, None)

        password = validated_data.pop('password', None)

        for attr, value in validated_data.items():  # 나머지 필드 업데이트
            setattr(instance, attr, value)

        if password:  # 비밀번호가 제공된 경우에만 암호화해서 저장
            instance.set_password(password)
        instance.save()
        return instance


class ProfileSerializer(serializers.ModelSerializer):
    image = serializers.ImageField(use_url=True, allow_empty_file=False, required=False, allow_null=True)
    sign_image = serializers.ImageField(use_url=True, allow_empty_file=False, required=False, allow_null=True)

    class Meta:
        model = Profile
        fields = ('pk', 'user', 'name', 'birth_date', 'cell_phone', 'image', 'sign_image', 'sign_type',
                  'auto_watch_created', 'auto_watch_assigned',
                  'meeting_created_notification', 'meeting_confirmed_notification',
                  'like_posts', 'like_comments', 'blame_posts', 'blame_comments')
        read_only_fields = ('user', 'like_posts', 'like_comments', 'blame_posts', 'blame_comments')

    @transaction.atomic
    def create(self, validated_data):
        instance = super().create(validated_data)

        user = instance.user
        new_email = self.initial_data.get('email')
        if new_email and user.email != new_email:
            try:
                validate_email(new_email)
            except DjangoValidationError:
                raise serializers.ValidationError({'email': '유효한 이메일 주소를 입력해 주세요.'})
            if User.objects.filter(email=new_email).exists():
                raise serializers.ValidationError({'email': '이미 등록된 이메일입니다.'})
            user.email = new_email
            user.save()
        return instance

    @transaction.atomic
    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)

        user = instance.user
        new_email = self.initial_data.get('email')
        if new_email and user.email != new_email:
            try:
                validate_email(new_email)
            except DjangoValidationError:
                raise serializers.ValidationError({'email': '유효한 이메일 주소를 입력해 주세요.'})
            if User.objects.filter(email=new_email).exists():
                raise serializers.ValidationError({'email': '이미 등록된 이메일입니다.'})
            user.email = new_email

        is_active = self.initial_data.get('is_active')
        if is_active is not None:
            request = self.context.get('request')
            is_admin = request and (request.user.is_superuser or getattr(request.user, 'work_manager', False))
            if is_admin:
                user.is_active = _parse_bool(is_active)
        user.save()
        return instance


class DocsInScrapeSerializer(serializers.ModelSerializer):
    type_name = serializers.SerializerMethodField(read_only=True)
    proj_sort = serializers.SerializerMethodField(read_only=True)
    project_slug = serializers.CharField(source='issue_project.slug', read_only=True)
    project_name = serializers.CharField(source='issue_project.name', read_only=True)

    class Meta:
        model = Document
        fields = ('pk', 'doc_type', 'type_name', 'issue_project', 'project_slug', 'project_name', 'proj_sort', 'title')

    @staticmethod
    def get_type_name(obj):
        if hasattr(obj, 'get_doc_type_display'):
            return obj.get_doc_type_display()
        return getattr(obj.doc_type, 'get_type_display', lambda: '')()

    @staticmethod
    def get_proj_sort(obj):
        return obj.issue_project.type if obj.issue_project else None


class DocScrapeSerializer(serializers.ModelSerializer):
    docs = DocsInScrapeSerializer(read_only=True)

    class Meta:
        model = DocScrape
        fields = ('pk', 'user', 'docs', 'title', 'created')
        read_only_fields = ('user',)

    def create(self, validated_data):
        raw_docs_id = self.initial_data.get('docs')
        try:
            docs_id = int(raw_docs_id)
        except (TypeError, ValueError):
            docs_id = None
        doc = (
            Document.objects.select_related('issue_project')
            .filter(pk=docs_id)
            .exclude(issue_project__status='9')
            .first()
            if docs_id else None
        )
        if not doc:
            raise serializers.ValidationError({'docs': ['유효하지 않은 문서입니다.']})
        request = self.context.get('request')
        if request and request.user and request.user.is_authenticated and not doc.is_visible_to(request.user):
            raise serializers.ValidationError({'docs': ['해당 문서에 접근 권한이 없습니다.']})
        user = validated_data.get('user')
        title = validated_data.get('title', '')
        scrape = DocScrape(docs=doc, user=user, title=title)
        scrape.save()
        return scrape


class PostInScrapeSerializer(serializers.ModelSerializer):
    forum_name = serializers.SlugField(source='forum', read_only=True)
    project_slug = serializers.CharField(source='forum.project.slug', read_only=True)
    project_name = serializers.CharField(source='forum.project.name', read_only=True)

    class Meta:
        model = Post
        fields = ('pk', 'forum', 'forum_name', 'project_slug', 'project_name', 'title')

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        if not instance.can_view_content(user, include_deleted=False):
            data['title'] = '블라인드 처리된 게시물입니다.' if instance.is_blind else '비밀글입니다.'
        return data


class PostScrapeSerializer(serializers.ModelSerializer):
    post = PostInScrapeSerializer(read_only=True)

    class Meta:
        model = PostScrape
        fields = ('pk', 'user', 'post', 'title', 'created')
        read_only_fields = ('user',)

    def create(self, validated_data):
        raw_post_id = self.initial_data.get('post')
        try:
            post_id = int(raw_post_id)
        except (TypeError, ValueError):
            raise serializers.ValidationError({'post': ['유효하지 않은 게시글입니다.']})

        user = validated_data.get('user') or (self.context.get('request').user if self.context.get('request') else None)
        from apiV1.permissions._utils import build_accessible_post_queryset
        if not build_accessible_post_queryset(user).filter(pk=post_id).exists():
            raise serializers.ValidationError({'post': ['스크랩할 수 없는 게시글입니다.']})

        title = validated_data.get('title', '')
        scrape, created = PostScrape.objects.get_or_create(
            post_id=post_id,
            user=user,
            defaults={'title': title},
        )
        if not created and title and scrape.title != title:
            scrape.title = title
            scrape.save(update_fields=['title'])
        return scrape


class TodoIssueInfoSerializer(serializers.ModelSerializer):
    project_id = serializers.IntegerField(source='project.pk', read_only=True)
    project_slug = serializers.CharField(source='project.slug', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = Issue
        fields = ('pk', 'project_id', 'project_slug', 'project_name', 'subject')


class TodoSerializer(serializers.ModelSerializer):
    issue_info = TodoIssueInfoSerializer(source='issue', read_only=True)

    class Meta:
        model = Todo
        fields = ('pk', 'user', 'title', 'completed', 'soft_deleted', 'issue', 'issue_info')


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(max_length=128, write_only=True, required=True)
    new_password = serializers.CharField(max_length=128, write_only=True, required=True)


class PasswordResetSerializer(serializers.Serializer):
    email = serializers.EmailField(required=True)


class AdminCreateUserSerializer(serializers.Serializer):
    email = serializers.EmailField(required=True)
    username = serializers.CharField(
        required=True,
        max_length=150,
        validators=[UnicodeUsernameValidator()],
    )
    password = serializers.CharField(required=True, write_only=True)
    mail_sending = serializers.BooleanField(default=True)
    send_option = serializers.ChoiceField(choices=('1', '2'), default='1')
    expired = serializers.IntegerField(min_value=1, max_value=168, default=24)

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError('이미 등록된 이메일입니다.')
        return value

    def validate_username(self, value):
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError('이미 사용 중인 아이디입니다.')
        return value

    def validate(self, attrs):
        temp_user = User(username=attrs.get('username', ''), email=attrs.get('email', ''))
        try:
            validate_password(attrs.get('password', ''), user=temp_user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'password': list(exc.messages)})
        return attrs


class FCMDeviceSerializer(serializers.ModelSerializer):
    class Meta:
        model = FCMDevice
        fields = ('pk', 'registration_id', 'device_id', 'platform', 'is_active', 'created_at', 'updated_at')
        read_only_fields = ('created_at', 'updated_at')


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ('pk', 'user', 'title', 'body', 'category', 'target_type', 'target_id', 'data', 'is_read',
                  'created_at')
        read_only_fields = ('pk', 'user', 'title', 'body', 'category', 'target_type', 'target_id', 'data', 'created_at')
