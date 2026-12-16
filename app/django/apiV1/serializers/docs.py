import json
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import serializers

from _utils.file_service import FileService
from apiV1.permissions._utils import get_issue_project_ids_with_permission
from apiV1.serializers.accounts import SimpleUserSerializer
from apiV1.serializers.work import SimpleIssueProjectSerializer
from docs.models import (Category, LawsuitCase, Document, Link, File, Image,
                         OfficialLetter, OfficialLetterAttachment,
                         InboundLetter, InboundLetterAttachment)
from docs.utils import (validate_docs_uploaded_file, SCAN_ALLOWED_EXTENSIONS,
                        IMAGE_ALLOWED_EXTENSIONS)
from work.models import IssueProject

User = get_user_model()


# DocsItem --------------------------------------------------------------------------
class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ('pk', 'doc_type', 'color', 'name', 'parent', 'order', 'active', 'default')

    def validate(self, attrs):
        parent = attrs.get('parent', self.instance.parent if self.instance else None)
        doc_type = attrs.get('doc_type', self.instance.doc_type if self.instance else None)
        if self.instance and parent and parent.pk == self.instance.pk:
            raise serializers.ValidationError({'parent': '자기 자신을 상위 카테고리로 지정할 수 없습니다.'})
        if parent and doc_type and parent.doc_type != doc_type:
            raise serializers.ValidationError({'parent': '상위 카테고리의 문서 유형(doc_type)이 일치하지 않습니다.'})
        return attrs


class FilesInLawSuitCaseSerializer(serializers.ModelSerializer):
    class Meta:
        model = File
        fields = ('file',)


class LawSuitCaseSerializer(serializers.ModelSerializer):
    proj_name = serializers.SlugField(source='issue_project', read_only=True)
    proj_sort = serializers.SerializerMethodField(read_only=True)
    sort_desc = serializers.CharField(source='get_sort_display', read_only=True)
    level_desc = serializers.CharField(source='get_level_display', read_only=True)
    related_case_name = serializers.SlugField(source='related_case', read_only=True)
    court_desc = serializers.CharField(source='get_court_display', read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    updator = SimpleUserSerializer(read_only=True)
    links = serializers.SerializerMethodField(read_only=True)
    files = serializers.SerializerMethodField(read_only=True)
    prev_pk = serializers.SerializerMethodField(read_only=True)
    next_pk = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = LawsuitCase
        fields = ('pk', 'issue_project', 'proj_name', 'proj_sort', 'sort', 'sort_desc', 'level', 'level_desc',
                  'related_case', 'related_case_name', 'court', 'court_desc', 'other_agency', 'case_number',
                  'case_name', '__str__', 'plaintiff', 'plaintiff_attorney', 'plaintiff_case_price',
                  'defendant', 'defendant_attorney', 'defendant_case_price', 'related_debtor', 'case_start_date',
                  'case_end_date', 'summary', 'creator', 'updator', 'links', 'files', 'created', 'prev_pk', 'next_pk')
        read_only_fields = ('__str__',)

    def validate(self, attrs):
        issue_project = attrs.get('issue_project', self.instance.issue_project if self.instance else None)
        related_case = attrs.get('related_case', self.instance.related_case if self.instance else None)
        case_start_date = attrs.get('case_start_date', self.instance.case_start_date if self.instance else None)
        case_end_date = attrs.get('case_end_date', self.instance.case_end_date if self.instance else None)

        if self.instance and related_case and related_case.pk == self.instance.pk:
            raise serializers.ValidationError({'related_case': '자기 자신을 관련 사건으로 지정할 수 없습니다.'})
        if related_case and issue_project and related_case.issue_project_id != issue_project.pk:
            raise serializers.ValidationError({'related_case': '동일 프로젝트의 사건만 관련 사건으로 연결할 수 있습니다.'})
        if case_start_date and case_end_date and case_end_date < case_start_date:
            raise serializers.ValidationError({'case_end_date': '종료일은 시작일보다 빠를 수 없습니다.'})

        request = self.context.get('request')
        if issue_project:
            is_changing_project = not self.instance or ('issue_project' in attrs and attrs['issue_project'].pk != self.instance.issue_project_id)
            if is_changing_project:
                if issue_project.status != '1':
                    raise serializers.ValidationError({'issue_project': '닫힘 또는 잠금 상태의 프로젝트에는 소송 사건을 등록/이동할 수 없습니다.'})
                user = getattr(request, 'user', None)
                if user and user.is_authenticated and not user.is_superuser:
                    req_perm = 'docs.update' if self.instance else 'docs.create'
                    if issue_project.pk not in get_issue_project_ids_with_permission(user, req_perm):
                        raise serializers.ValidationError({'issue_project': '해당 프로젝트에 대한 소송 관리 권한이 없습니다.'})
        return attrs

    @staticmethod
    def get_proj_sort(obj):
        return obj.issue_project.type if obj.issue_project else None

    def get_links(self, obj):
        """뷰셋의 prefetch_related 캐시를 재사용 (중복 쿼리 및 비공개/삭제 문서 노출 방지)"""
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        links = []
        for doc in sorted(obj.document_set.all(), key=lambda d: d.id):
            if doc.deleted is not None or not doc.is_visible_to(user):
                continue
            category_data = {
                'color': doc.category.color if doc.category else '',
                'name': doc.category.name if doc.category else ''
            }
            for link in doc.links.all():
                links.append({
                    'pk': link.id,
                    'category': {'name': category_data.get('name'),
                                 'color': category_data.get('color')},
                    'link': link.link})
        return links

    def get_files(self, obj):
        """뷰셋의 prefetch_related 캐시를 재사용 (중복 쿼리 및 비공개/삭제 문서 노출 방지)"""
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        files = []
        for doc in sorted(obj.document_set.all(), key=lambda d: d.id):
            if doc.deleted is not None or not doc.is_visible_to(user):
                continue
            category_data = {
                'color': doc.category.color if doc.category else '',
                'name': doc.category.name if doc.category else ''
            }
            for file in doc.files.all():
                files.append({
                    'pk': file.id,
                    'category': {'name': category_data.get('name'),
                                 'color': category_data.get('color')},
                    'file': file.file.url if file.file else '',
                    'file_name': file.file_name or (file.file.name.split('/')[-1] if file.file else '')})
        return files

    def get_prev_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        queryset = view.filter_queryset(view.get_queryset())
        prev_obj = queryset.filter(pk__lt=obj.pk).order_by('-case_start_date', '-pk').first()
        return prev_obj.pk if prev_obj else None

    def get_next_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        queryset = view.filter_queryset(view.get_queryset())
        next_obj = queryset.filter(pk__gt=obj.pk).order_by('case_start_date', 'pk').first()
        return next_obj.pk if next_obj else None


class SimpleLawSuitCaseSerializer(serializers.ModelSerializer):
    class Meta:
        model = LawsuitCase
        fields = ('pk', '__str__', 'case_number', 'case_name', 'issue_project')


class LinksInDocumentSerializer(serializers.ModelSerializer):
    creator = serializers.SlugRelatedField(slug_field='username', read_only=True)

    class Meta:
        model = Link
        fields = ('pk', 'docs', 'link', 'description', 'creator', 'hit', 'created')


class FilesInDocumentSerializer(serializers.ModelSerializer):
    creator = serializers.SlugRelatedField(slug_field='username', read_only=True)

    class Meta:
        model = File
        fields = ('pk', 'docs', 'file_name', 'file', 'file_type',
                  'file_size', 'description', 'creator', 'hit', 'created')


def validate_link(value):
    url = str(value).strip()
    if not url:
        return ''
    parsed_url = urlparse(url)
    # 스키마(http, https)가 없으면 자동으로 'https://' 추가 (javascript: 등 위험 스킴 차단)
    if not parsed_url.scheme:
        if ':' in url.split('/')[0]:
            raise serializers.ValidationError('허용되지 않는 URL 스킴입니다. http:// 또는 https:// 링크만 등록할 수 있습니다.')
        url = f"https://{url}"
        parsed_url = urlparse(url)
    if parsed_url.scheme.lower() not in ('http', 'https') or not parsed_url.netloc:
        raise serializers.ValidationError('허용되지 않는 URL 스킴입니다. http:// 또는 https:// 링크만 등록할 수 있습니다.')
    if len(url) > 500:
        raise serializers.ValidationError('링크 URL은 500자를 초과할 수 없습니다.')
    return url


class DocumentSerializer(serializers.ModelSerializer):
    project = SimpleIssueProjectSerializer(source='issue_project', read_only=True)
    proj_type = serializers.SerializerMethodField(read_only=True)
    type_name = serializers.SerializerMethodField()
    cate_name = serializers.SlugField(source='category', read_only=True)
    cate_color = serializers.SerializerMethodField(read_only=True)
    lawsuit_name = serializers.SlugField(source='lawsuit', read_only=True)
    title = serializers.CharField()
    description = serializers.CharField(allow_blank=True, default='')
    links = serializers.SerializerMethodField(read_only=True)
    files = serializers.SerializerMethodField(read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    updator = SimpleUserSerializer(read_only=True)
    scrape = serializers.SerializerMethodField(read_only=True)
    my_scrape = serializers.SerializerMethodField(read_only=True)
    security_level_desc = serializers.CharField(source='get_security_level_display', read_only=True)
    creator_dept_name = serializers.SerializerMethodField(read_only=True)
    allowed_users = serializers.PrimaryKeyRelatedField(
        many=True, read_only=False,
        queryset=User.objects.all(),
        required=False,
    )
    prev_pk = serializers.SerializerMethodField(read_only=True)
    next_pk = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Document
        fields = ('pk', 'project', 'proj_type', 'doc_type', 'type_name',
                  'category', 'cate_name', 'cate_color', 'lawsuit', 'lawsuit_name', 'title',
                  'execution_date', 'description', 'hit', 'scrape', 'my_scrape', 'ip', 'device',
                  'is_pinned', 'security_level', 'security_level_desc', 'creator_dept_name', 'allowed_users',
                  'is_blind', 'deleted', 'links', 'files',
                  'creator', 'updator', 'created', 'updated', 'is_new', 'prev_pk', 'next_pk')
        read_only_fields = ('ip', 'hit', 'deleted')

    def _is_visible_to_user(self, obj) -> bool:
        """
        문서 열람 권한 판정 (메모리 캐싱 및 list 액션 최적화)
        """
        if hasattr(obj, '_is_visible_cached'):
            return obj._is_visible_cached

        request = self.context.get('request')
        if not request:
            obj._is_visible_cached = False
            return False

        user = request.user
        if not user or not user.is_authenticated:
            obj._is_visible_cached = False
            return False

        if user.is_superuser:
            obj._is_visible_cached = True
            return True

        if obj.deleted is not None or obj.is_blind:
            obj._is_visible_cached = False
            return False

        view = self.context.get('view')
        # list 액션은 get_queryset()에서 이미 접근 권한(security_level/allowed_users 등) 필터링을 거쳤으므로 True
        if view and view.action == 'list':
            obj._is_visible_cached = True
            return True

        obj._is_visible_cached = obj.is_visible_to(user)
        return obj._is_visible_cached

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # 블라인드/비공개 문서의 경우 제목과 본문을 마스킹
        if not self._is_visible_to_user(instance):
            if instance.is_blind:
                data['title'] = '[HIDDEN DOCUMENT]'
                data['description'] = '이 문서는 관리자에 의해 숨김처리 되었습니다.'
            else:
                data['description'] = '열람 권한이 없는 문서입니다.'
        return data

    @staticmethod
    def get_proj_type(obj):
        return obj.issue_project.type if obj.issue_project else None

    @staticmethod
    def get_type_name(obj):
        return obj.get_doc_type_display()

    @staticmethod
    def get_cate_color(obj):
        return obj.category.color if obj.category else None

    @staticmethod
    def get_creator_dept_name(obj):
        """작성자의 소속 부서명(주 부서 우선) 추출"""
        if not obj.creator_id:
            return None
        try:
            staff = getattr(obj.creator, 'staff', None)
            if staff:
                assignments = staff.assignments.all()
                primary = next((a for a in assignments if a.is_primary), None) or (assignments[0] if assignments else None)
                if primary and primary.department:
                    return primary.department.name
        except Exception:
            pass
        return None

    @staticmethod
    def get_scrape(obj):
        """prefetch_related 캐시를 사용하여 DB 쿼리 없이 개수 산출"""
        if hasattr(obj, '_prefetched_objects_cache') and 'docscrape_set' in obj._prefetched_objects_cache:
            return len(obj.docscrape_set.all())
        return obj.docscrape_set.count()

    def get_my_scrape(self, obj):
        """prefetch_related 캐시를 사용하여 DB 쿼리 없이 내 스크랩 여부 산출"""
        user = self.context.get('request') and self.context['request'].user
        if not user or not user.is_authenticated:
            return False
        if hasattr(obj, '_prefetched_objects_cache') and 'docscrape_set' in obj._prefetched_objects_cache:
            return any(s.user_id == user.pk for s in obj.docscrape_set.all())
        return obj.docscrape_set.filter(user=user).exists()

    def get_links(self, obj):
        if not self._is_visible_to_user(obj):
            return []
        return LinksInDocumentSerializer(obj.links.all(), many=True).data

    def get_files(self, obj):
        if not self._is_visible_to_user(obj):
            return []
        return FilesInDocumentSerializer(obj.files.all(), many=True).data

    def get_prev_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        queryset = view.filter_queryset(view.get_queryset())
        prev_obj = queryset.filter(pk__lt=obj.pk).order_by('-pk').first()
        return prev_obj.pk if prev_obj else None

    def get_next_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        queryset = view.filter_queryset(view.get_queryset())
        next_obj = queryset.filter(pk__gt=obj.pk).order_by('pk').first()
        return next_obj.pk if next_obj else None

    def validate(self, attrs):
        raw_proj = self.initial_data.get('issue_project')
        if raw_proj is not None and str(raw_proj).strip() != '':
            raw_str = str(raw_proj).strip()
            if raw_str.isdigit():
                proj = IssueProject.objects.filter(pk=int(raw_str)).first()
            else:
                proj = IssueProject.objects.filter(slug=raw_str).first()
            if not proj:
                raise serializers.ValidationError({'issue_project': '유효하지 않은 프로젝트입니다.'})
            attrs['issue_project'] = proj
        elif not self.instance and 'issue_project' not in attrs:
            raise serializers.ValidationError({'issue_project': 'issue_project는 필수입니다.'})

        target_proj = attrs.get('issue_project', self.instance.issue_project if self.instance else None)
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None

        if target_proj:
            if target_proj.status != '1':
                raise serializers.ValidationError({'issue_project': '닫힘 또는 잠금 상태의 프로젝트에는 문서를 등록/수정할 수 없습니다.'})
            if (
                self.instance
                and 'issue_project' in attrs
                and target_proj.pk != self.instance.issue_project_id
                and user
                and user.is_authenticated
                and not user.is_superuser
            ):
                if target_proj.pk not in get_issue_project_ids_with_permission(user, 'docs.update'):
                    raise serializers.ValidationError({'issue_project': '대상 프로젝트로 문서를 이동할 권한이 없습니다.'})

        doc_type = attrs.get('doc_type', self.instance.doc_type if self.instance else None)
        category = attrs.get('category', self.instance.category if self.instance else None)
        if category:
            if not self.instance and not category.active:
                raise serializers.ValidationError({'category': '비활성화된 카테고리입니다.'})
            if doc_type and category.doc_type and category.doc_type != doc_type:
                raise serializers.ValidationError({'category': '문서 유형(doc_type)과 일치하지 않는 카테고리입니다.'})

        lawsuit = attrs.get('lawsuit', self.instance.lawsuit if self.instance else None)
        if lawsuit and target_proj and lawsuit.issue_project_id != target_proj.pk:
            raise serializers.ValidationError({'lawsuit': '소송 사건은 동일 프로젝트의 문서에만 연결할 수 있습니다.'})

        if 'is_blind' in attrs and not (user and user.is_authenticated and user.is_superuser):
            attrs.pop('is_blind', None)

        return attrs

    @transaction.atomic
    def create(self, validated_data):
        request = self.context.get('request')
        user = request.user

        validated_data['ip'] = request.META.get('REMOTE_ADDR') or ''
        validated_data['device'] = (request.META.get('HTTP_USER_AGENT') or '')[:255]

        if user and user.is_authenticated:
            validated_data['creator'] = user

        docs = super().create(validated_data)

        # multipart/form-data 또는 JSON 요청 링크 처리
        new_links = []
        if hasattr(self.initial_data, 'getlist'):
            new_links = self.initial_data.getlist('newLinks', [])
        elif isinstance(self.initial_data, dict):
            raw_links = self.initial_data.get('newLinks', [])
            new_links = raw_links if isinstance(raw_links, list) else ([raw_links] if raw_links else [])

        for link in new_links:
            if link:
                Link.objects.create(
                    docs=docs,
                    link=validate_link(link),
                    creator=user if (user and user.is_authenticated) else None
                )

        request_data = getattr(request, 'data', {})
        if request_data:
            FileService.manage_files(docs, request_data, user, File, related_name='docs')
        return docs

    @transaction.atomic
    def update(self, instance, validated_data):
        request = self.context.get('request')
        user = request.user

        validated_data['ip'] = request.META.get('REMOTE_ADDR') or None
        validated_data['device'] = (request.META.get('HTTP_USER_AGENT') or '')[:255]

        if hasattr(request, 'user') and request.user:
            instance.updator = request.user

        # multipart/form-data 요청에서 allowed_users 키가 누락된 경우 기존 권한자 목록이 초기화되지 않도록 방어
        if 'allowed_users' not in self.initial_data:
            validated_data.pop('allowed_users', None)

        instance = super().update(instance, validated_data)

        # multipart/form-data 또는 JSON 요청 링크/파일 처리
        old_links = []
        new_links = []
        if hasattr(self.initial_data, 'getlist'):
            old_links = self.initial_data.getlist('links', [])
            new_links = self.initial_data.getlist('newLinks', [])
        elif isinstance(self.initial_data, dict):
            raw_old = self.initial_data.get('links', [])
            old_links = raw_old if isinstance(raw_old, list) else ([raw_old] if raw_old else [])
            raw_new = self.initial_data.get('newLinks', [])
            new_links = raw_new if isinstance(raw_new, list) else ([raw_new] if raw_new else [])

        # --- Links 처리 ---
        for json_link in old_links:
            try:
                link = json.loads(json_link) if isinstance(json_link, str) else json_link
                if isinstance(link, dict):
                    link_pk = link.get('pk')
                    if not link_pk or not str(link_pk).isdigit():
                        continue
                    link_object = Link.objects.get(pk=int(link_pk), docs=instance)
                    if link.get('del'):
                        link_object.delete()
                    elif link.get('link'):
                        link_object.link = validate_link(link.get('link'))
                        link_object.save()
            except (json.JSONDecodeError, Link.DoesNotExist, ValueError, TypeError):
                continue

        for link in new_links:
            if link:
                Link.objects.create(
                    docs=instance,
                    link=validate_link(link),
                    creator=user if (user and user.is_authenticated) else None
                )

        request_data = getattr(request, 'data', {})
        if request_data:
            FileService.manage_files(instance, request_data, user, File, related_name='docs')

        return instance


class LinkSerializer(serializers.ModelSerializer):
    creator = serializers.SlugField(read_only=True)

    class Meta:
        model = Link
        fields = ('pk', 'docs', 'link', 'description', 'hit', 'creator', 'created')
        read_only_fields = ('hit', 'created')

    def validate_link(self, value):
        return validate_link(value)

    def validate(self, attrs):
        if self.instance and 'docs' in attrs and attrs['docs'] != self.instance.docs:
            raise serializers.ValidationError({'docs': '링크의 소속 문서는 변경할 수 없습니다.'})
        return attrs


class FileSerializer(serializers.ModelSerializer):
    creator = serializers.SlugField(read_only=True)

    class Meta:
        model = File
        fields = ('pk', 'docs', 'file', 'file_name', 'file_type',
                  'file_size', 'description', 'hit', 'creator', 'created')
        read_only_fields = ('file_name', 'file_type', 'file_size', 'hit', 'created')

    def validate_file(self, value):
        if value:
            validate_docs_uploaded_file(value)
        return value

    def validate(self, attrs):
        if self.instance and 'docs' in attrs and attrs['docs'] != self.instance.docs:
            raise serializers.ValidationError({'docs': '파일의 소속 문서는 변경할 수 없습니다.'})
        return attrs


class ImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = Image
        fields = ('pk', 'docs', 'image', 'image_name', 'image_type', 'image_size', 'created')
        read_only_fields = ('image_name', 'image_type', 'image_size', 'created')

    def validate_image(self, value):
        if value:
            validate_docs_uploaded_file(value, allowed_extensions=IMAGE_ALLOWED_EXTENSIONS)
        return value

    def validate(self, attrs):
        if self.instance and 'docs' in attrs and attrs['docs'] != self.instance.docs:
            raise serializers.ValidationError({'docs': '이미지의 소속 문서는 변경할 수 없습니다.'})
        return attrs


class DocumentInTrashSerializer(serializers.ModelSerializer):
    type_name = serializers.SerializerMethodField()
    cate_name = serializers.SlugField(source='category', read_only=True)
    project_name = serializers.CharField(source='issue_project.name', read_only=True)
    project_slug = serializers.CharField(source='issue_project.slug', read_only=True)
    creator = serializers.SlugField(read_only=True)

    class Meta:
        model = Document
        fields = ('pk', 'doc_type', 'type_name', 'cate_name', 'project_name', 'project_slug',
                  'title', 'description', 'creator', 'created', 'deleted')

    @staticmethod
    def get_type_name(obj):
        return obj.get_doc_type_display()

    def update(self, instance, validated_data):
        instance.restore()
        return instance


class OfficialLetterAttachmentSerializer(serializers.ModelSerializer):
    """공문 첨부파일 시리얼라이저"""
    file_name = serializers.SerializerMethodField(read_only=True)
    file_size = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = OfficialLetterAttachment
        fields = ('pk', 'letter', 'file', 'name', 'file_name', 'file_size', 'quantity', 'ordering', 'created')
        read_only_fields = ('created',)

    def validate_file(self, value):
        if value:
            validate_docs_uploaded_file(value)
        return value

    def validate(self, attrs):
        if self.instance and 'letter' in attrs and attrs['letter'] != self.instance.letter:
            raise serializers.ValidationError({'letter': '첨부파일의 소속 공문은 변경할 수 없습니다.'})
        return attrs

    def get_file_name(self, obj):
        return obj.file.name.split('/')[-1] if obj.file else ''

    def get_file_size(self, obj):
        if getattr(obj, 'file_size', None) is not None:
            return obj.file_size
        try:
            return obj.file.size if obj.file else 0
        except Exception:
            return 0


class OfficialLetterSerializer(serializers.ModelSerializer):
    company_name = serializers.SlugField(source='company', read_only=True)
    company_logo = serializers.SerializerMethodField(read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    updator = SimpleUserSerializer(read_only=True)
    seal_detail = serializers.SerializerMethodField(read_only=True)
    co_seal_detail = serializers.SerializerMethodField(read_only=True)
    sender_display_type_desc = serializers.CharField(source='get_sender_display_type_display', read_only=True)
    sender_contact = serializers.SerializerMethodField(read_only=True)
    approval_mode_desc = serializers.CharField(source='get_approval_mode_display', read_only=True)
    approval_document_detail = serializers.SerializerMethodField(read_only=True)
    approval_status_desc = serializers.CharField(source='get_approval_status_display', read_only=True)
    dispatch_method_desc = serializers.CharField(source='get_dispatch_method_display', read_only=True)
    disclosure_type_desc = serializers.CharField(source='get_disclosure_type_display', read_only=True)
    attachments = OfficialLetterAttachmentSerializer(many=True, read_only=True)
    prev_pk = serializers.SerializerMethodField(read_only=True)
    next_pk = serializers.SerializerMethodField(read_only=True)

    effective_issue_date = serializers.DateField(read_only=True)
    dispatched_at = serializers.DateTimeField(required=False, allow_null=True)
    parent_inbound_letter_detail = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = OfficialLetter
        fields = ('pk', 'company', 'company_name', 'company_logo', 'document_number', 'title',
                  'recipient_name', 'recipient_address', 'recipient_contact',
                  'via', 'recipient_reference',
                  'drafter_name', 'drafter_position', 'is_solo_approval',
                  'sender_zipcode', 'sender_address',
                  'content', 'attachment_text', 'attachments',
                  'issue_date', 'effective_issue_date',
                  'seal', 'seal_detail', 'co_seal', 'co_seal_detail',
                  'sender_display_type', 'sender_display_type_desc',
                  'sender_duty_title', 'sender_name', 'sender_contact',
                  'pdf_file',
                  'disclosure_type', 'disclosure_type_desc',
                  'dispatch_method', 'dispatch_method_desc', 'tracking_number', 'dispatched_at',
                  'approval_mode', 'approval_mode_desc',
                  'approval_document', 'approval_document_detail', 'approval_status', 'approval_status_desc',
                  'parent_inbound_letter', 'parent_inbound_letter_detail',
                  'creator', 'updator', 'created', 'updated', 'prev_pk', 'next_pk')
        read_only_fields = (
            'document_number', 'pdf_file', 'effective_issue_date',
            'approval_status', 'approval_document',
        )

    def validate(self, attrs):
        if self.instance and 'company' in attrs and attrs['company'] != self.instance.company:
            raise serializers.ValidationError({'company': '공문의 발행 회사는 변경할 수 없습니다.'})
        company = attrs.get('company', self.instance.company if self.instance else None)
        seal = attrs.get('seal', self.instance.seal if self.instance else None)
        co_seal = attrs.get('co_seal', self.instance.co_seal if self.instance else None)
        parent_inbound = attrs.get(
            'parent_inbound_letter',
            self.instance.parent_inbound_letter if self.instance else None,
        )
        if company:
            if seal and seal.company_id != company.pk:
                raise serializers.ValidationError({'seal': '해당 회사의 인장만 선택할 수 있습니다.'})
            if co_seal and co_seal.company_id != company.pk:
                raise serializers.ValidationError({'co_seal': '해당 회사의 공동 인장만 선택할 수 있습니다.'})
            if parent_inbound and parent_inbound.company_id != company.pk:
                raise serializers.ValidationError({'parent_inbound_letter': '동일 회사의 수신 공문에 대해서만 회신 공문으로 연결할 수 있습니다.'})
        return attrs

    def get_parent_inbound_letter_detail(self, obj):
        if obj.parent_inbound_letter:
            return {
                'pk': obj.parent_inbound_letter.pk,
                'receipt_number': obj.parent_inbound_letter.receipt_number,
                'document_number': obj.parent_inbound_letter.document_number,
                'title': obj.parent_inbound_letter.title,
                'sender_name': obj.parent_inbound_letter.sender_name,
            }
        return None

    @staticmethod
    def _serialize_seal_detail(seal):
        if not seal:
            return None
        mgr = getattr(seal, 'internal_manager', None)
        mgr_duty = ''
        if mgr:
            if getattr(mgr, 'duty', None):
                mgr_duty = mgr.duty.name
            elif getattr(mgr, 'position', None):
                mgr_duty = mgr.position.name
        final_duty = getattr(seal, 'final_approval_duty', None)
        return {
            'pk': seal.pk,
            'name': seal.name,
            'seal_type': seal.seal_type,
            'seal_type_desc': seal.get_seal_type_display(),
            'purpose': getattr(seal, 'purpose', '') or '',
            'internal_manager_name': mgr.name if mgr else None,
            'internal_manager_duty': mgr_duty,
            'final_approval_duty_name': final_duty.name if final_duty else None,
            'seal_image': seal.seal_image.url if seal.seal_image else None,
        }

    def get_seal_detail(self, obj):
        return self._serialize_seal_detail(obj.seal)

    def get_co_seal_detail(self, obj):
        return self._serialize_seal_detail(obj.co_seal)

    def get_company_logo(self, obj):
        company = getattr(obj, 'company', None)
        logo = getattr(company, 'logo', None) if company else None
        if logo and getattr(logo, 'generic_logo', None):
            try:
                return logo.generic_logo.url
            except Exception:
                return None
        return None

    def get_sender_contact(self, obj):
        drafter_user = obj.approval_document.drafter if obj.approval_document else obj.creator
        drafter_staff = getattr(drafter_user, 'staff', None) if drafter_user else None
        company = getattr(obj, 'company', None)
        return {
            'phone': (drafter_staff.direct_phone if drafter_staff and drafter_staff.direct_phone else getattr(company, 'phone', '')) or '',
            'fax': (drafter_staff.direct_fax if drafter_staff and drafter_staff.direct_fax else getattr(company, 'fax', '')) or '',
            'email': (drafter_staff.email if drafter_staff and drafter_staff.email else getattr(company, 'email', '')) or '',
        }

    def get_approval_document_detail(self, obj):
        if obj.approval_document:
            return {
                'pk': obj.approval_document.pk,
                'doc_number': obj.approval_document.doc_number,
                'title': obj.approval_document.title,
                'status': obj.approval_document.status,
                'status_desc': obj.approval_document.get_status_display(),
            }
        return None

    def get_prev_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        queryset = view.filter_queryset(view.get_queryset())
        # 개선: pk 비교 기준 정렬을 pk 기준으로 통일 (순서 논리 오류 방지)
        prev_obj = queryset.filter(pk__lt=obj.pk).order_by('-pk').first()
        return prev_obj.pk if prev_obj else None

    def get_next_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        queryset = view.filter_queryset(view.get_queryset())
        # 개선: pk 비교 기준 정렬을 pk 기준으로 통일 (순서 논리 오류 방지)
        next_obj = queryset.filter(pk__gt=obj.pk).order_by('pk').first()
        return next_obj.pk if next_obj else None


class SimpleOfficialLetterSerializer(serializers.ModelSerializer):
    """목록 조회용 간략 시리얼라이저"""
    creator = SimpleUserSerializer(read_only=True)
    approval_status_desc = serializers.CharField(source='get_approval_status_display', read_only=True)
    dispatch_method_desc = serializers.CharField(source='get_dispatch_method_display', read_only=True)
    disclosure_type_desc = serializers.CharField(source='get_disclosure_type_display', read_only=True)
    has_attachments = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = OfficialLetter
        fields = ('pk', 'document_number', 'title', 'recipient_name',
                  'issue_date', 'pdf_file', 'disclosure_type', 'disclosure_type_desc',
                  'dispatch_method', 'dispatch_method_desc',
                  'tracking_number', 'dispatched_at', 'has_attachments',
                  'approval_document', 'approval_status',
                  'approval_status_desc', 'parent_inbound_letter', 'creator', 'created')

    def get_has_attachments(self, obj):
        if obj.attachment_text:
            return True
        if hasattr(obj, '_prefetched_objects_cache') and 'attachments' in obj._prefetched_objects_cache:
            return len(obj.attachments.all()) > 0
        return obj.attachments.exists()


# Inbound Official Letter (수신 공문) ----------------------------------------------------

class InboundLetterAttachmentSerializer(serializers.ModelSerializer):
    """수신 공문 첨부파일 시리얼라이저"""
    file_name = serializers.SerializerMethodField(read_only=True)
    file_size = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = InboundLetterAttachment
        fields = ('pk', 'letter', 'file', 'name', 'file_name', 'file_size', 'quantity', 'ordering', 'created')
        read_only_fields = ('created',)

    def validate_file(self, value):
        if value:
            validate_docs_uploaded_file(value)
        return value

    def validate(self, attrs):
        if self.instance and 'letter' in attrs and attrs['letter'] != self.instance.letter:
            raise serializers.ValidationError({'letter': '첨부파일의 소속 수신 공문은 변경할 수 없습니다.'})
        return attrs

    def get_file_name(self, obj):
        return obj.file.name.split('/')[-1] if obj.file else ''

    def get_file_size(self, obj):
        if getattr(obj, 'file_size', None) is not None:
            return obj.file_size
        try:
            return obj.file.size if obj.file else 0
        except Exception:
            return 0


class InboundLetterSerializer(serializers.ModelSerializer):
    """수신 공문 상세 및 등록/수정 시리얼라이저"""
    company_name = serializers.SlugField(source='company', read_only=True)
    recipient_dept_name = serializers.SlugField(source='recipient_dept', read_only=True)
    recipient_manager_name = serializers.SlugField(source='recipient_manager', read_only=True)
    status_desc = serializers.CharField(source='get_status_display', read_only=True)
    d_day = serializers.IntegerField(read_only=True)
    attachments = InboundLetterAttachmentSerializer(many=True, read_only=True)
    reply_letters = serializers.SerializerMethodField(read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    updator = SimpleUserSerializer(read_only=True)
    approval_document_detail = serializers.SerializerMethodField(read_only=True)
    prev_pk = serializers.SerializerMethodField(read_only=True)
    next_pk = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = InboundLetter
        fields = (
            'pk', 'company', 'company_name', 'receipt_number', 'document_number',
            'sender_name', 'sender_contact', 'received_date', 'reply_due_date', 'd_day',
            'title', 'content', 'scan_file',
            'recipient_dept', 'recipient_dept_name',
            'recipient_manager', 'recipient_manager_name',
            'status', 'status_desc',
            'approval_document', 'approval_document_detail',
            'attachments', 'reply_letters',
            'creator', 'updator', 'created', 'updated',
            'prev_pk', 'next_pk',
        )
        read_only_fields = ('receipt_number', 'approval_document')

    def validate_scan_file(self, value):
        if value:
            validate_docs_uploaded_file(value, allowed_extensions=SCAN_ALLOWED_EXTENSIONS)
        return value

    def validate(self, attrs):
        if self.instance and 'company' in attrs and attrs['company'] != self.instance.company:
            raise serializers.ValidationError({'company': '수신 공문의 소속 회사는 변경할 수 없습니다.'})
        company = attrs.get('company', self.instance.company if self.instance else None)
        received_date = attrs.get('received_date', self.instance.received_date if self.instance else None)
        reply_due_date = attrs.get('reply_due_date', self.instance.reply_due_date if self.instance else None)
        if received_date and reply_due_date and reply_due_date < received_date:
            raise serializers.ValidationError({'reply_due_date': '회신 기한은 접수일보다 빠를 수 없습니다.'})

        recipient_dept = attrs.get('recipient_dept', self.instance.recipient_dept if self.instance else None)
        recipient_manager = attrs.get('recipient_manager', self.instance.recipient_manager if self.instance else None)
        if company:
            if recipient_dept and recipient_dept.company_id != company.pk:
                raise serializers.ValidationError({'recipient_dept': '해당 회사의 부서만 지정할 수 있습니다.'})
            if recipient_manager and recipient_manager.company_id != company.pk:
                raise serializers.ValidationError({'recipient_manager': '해당 회사의 담당자만 지정할 수 있습니다.'})
        return attrs

    def get_reply_letters(self, obj):
        return [
            {
                'pk': letter.pk,
                'document_number': letter.document_number,
                'title': letter.title,
                'dispatched_at': letter.dispatched_at,
                'approval_status': letter.approval_status,
                'approval_status_desc': letter.get_approval_status_display(),
            }
            for letter in obj.reply_letters.all()
        ]

    def get_approval_document_detail(self, obj):
        if obj.approval_document:
            return {
                'pk': obj.approval_document.pk,
                'doc_number': obj.approval_document.doc_number,
                'title': obj.approval_document.title,
                'status': obj.approval_document.status,
                'status_desc': obj.approval_document.get_status_display(),
            }
        return None

    def get_prev_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        queryset = view.filter_queryset(view.get_queryset())
        prev_obj = queryset.filter(pk__lt=obj.pk).order_by('-pk').first()
        return prev_obj.pk if prev_obj else None

    def get_next_pk(self, obj):
        view = self.context.get('view')
        if not view or getattr(view, 'action', None) != 'retrieve':
            return None
        queryset = view.filter_queryset(view.get_queryset())
        next_obj = queryset.filter(pk__gt=obj.pk).order_by('pk').first()
        return next_obj.pk if next_obj else None


class SimpleInboundLetterSerializer(serializers.ModelSerializer):
    """수신 공문 목록용 경량 시리얼라이저"""
    recipient_dept_name = serializers.SlugField(source='recipient_dept', read_only=True)
    recipient_manager_name = serializers.SlugField(source='recipient_manager', read_only=True)
    status_desc = serializers.CharField(source='get_status_display', read_only=True)
    d_day = serializers.IntegerField(read_only=True)
    has_scan = serializers.SerializerMethodField(read_only=True)
    has_attachments = serializers.SerializerMethodField(read_only=True)
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = InboundLetter
        fields = (
            'pk', 'receipt_number', 'document_number', 'sender_name',
            'received_date', 'reply_due_date', 'd_day', 'title',
            'recipient_dept', 'recipient_dept_name',
            'recipient_manager', 'recipient_manager_name',
            'status', 'status_desc',
            'scan_file', 'has_scan', 'has_attachments',
            'approval_document', 'creator', 'created',
        )

    def get_has_scan(self, obj):
        return bool(obj.scan_file)

    def get_has_attachments(self, obj):
        if hasattr(obj, '_prefetched_objects_cache') and 'attachments' in obj._prefetched_objects_cache:
            return len(obj.attachments.all()) > 0
        return obj.attachments.exists()

