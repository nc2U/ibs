import logging
import re
import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.db import models, transaction
from django.db.models import Sum
from django.utils.text import slugify
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

logger = logging.getLogger(__name__)

from apiV1.permissions._utils import (
    _parse_bounded_int,
    get_company_ids_with_permission,
    get_locked_hq_company_ids,
)
from apiV1.serializers.accounts import SimpleUserSerializer
from company.models import Company
from contract.models import DocumentType, RequiredDocument
from ibs.models import ProjectAccountD2, ProjectAccountD3
from ledger.models import ProjectAccount
from notice.models import SalesBillIssue
from project.models import (Project, ProjectIncBudget, ProjectOutBudget, Site, SiteInfoFile,
                            SiteOwner, SiteOwnshipRelationship, SiteContract,
                            SiteContractFile, SiteOwnerConsultationLogs, PROJECT_KIND_CHOICES,
                            validate_site_uploaded_file)
from work.models import IssueProject, Member, Module, Role, Tracker

User = get_user_model()
_SLUG_RE = re.compile(r'^[a-z0-9_-]+$')
_MAX_SITE_UPLOAD_COUNT = 20


def _validate_api_upload_file(upload_file, field_label='file'):
    if not isinstance(upload_file, UploadedFile):
        raise serializers.ValidationError({field_label: '유효한 업로드 파일이 아닙니다.'})
    try:
        validate_site_uploaded_file(upload_file)
    except DjangoValidationError as exc:
        raise serializers.ValidationError({field_label: exc.messages})


def _cleanup_storage_names(names):
    for name in names:
        if name:
            try:
                default_storage.delete(name)
            except Exception:
                logger.warning('롤백 파일 정리 실패: %s', name, exc_info=True)


# Project --------------------------------------------------------------------------
class SalesBillInProjectSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = SalesBillIssue
        fields = ('pk', 'project', 'now_payment_order', 'host_name', 'host_tel',
                  'agency', 'agency_tel', 'bank_account1', 'bank_number1', 'bank_host1',
                  'bank_account2', 'bank_number2', 'bank_host2', 'zipcode', 'address1',
                  'address2', 'address3', 'title', 'content', 'creator', 'updated')


class ProjectSerializer(serializers.ModelSerializer):
    company = serializers.SerializerMethodField(read_only=True)
    issue_project = serializers.PrimaryKeyRelatedField(
        queryset=IssueProject.objects.all(),
        required=False,
        allow_null=True
    )
    issue_project_slug = serializers.CharField(source='issue_project.slug', read_only=True)
    kind = serializers.ChoiceField(choices=PROJECT_KIND_CHOICES)
    kind_desc = serializers.CharField(source='get_kind_display', read_only=True)
    salesbillissue = serializers.SerializerMethodField(read_only=True)

    # Write-only fields for unified IssueProject creation
    sub_name = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=100)
    slug = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=100)
    desc = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=5000)
    slack_notifications_enabled = serializers.BooleanField(write_only=True, required=False, default=False)
    company_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = Project
        fields = ('pk', 'company', 'issue_project', 'issue_project_slug', 'name', 'order', 'kind', 'kind_desc',
                  'start_year',
                  'is_direct_manage', 'is_returned_area', 'is_unit_set', 'monthly_aggr_start_date',
                  'construction_start_date', 'construction_period_months', 'location', 'area_usage', 'build_size',
                  'num_unit', 'buy_land_extent', 'scheme_land_extent', 'donation_land_extent', 'on_floor_area',
                  'under_floor_area', 'total_floor_area', 'build_area', 'floor_area_ratio', 'build_to_land_ratio',
                  'num_legal_parking', 'num_planed_parking', 'salesbillissue',
                  'sub_name', 'slug', 'desc', 'slack_notifications_enabled', 'company_id')

    def validate(self, attrs):
        start_year = attrs.get('start_year')
        if start_year not in (None, ''):
            try:
                year_int = int(start_year)
            except (TypeError, ValueError):
                raise serializers.ValidationError({'start_year': '사업개시년도는 YYYY 형식의 숫자여야 합니다.'})
            if not (1900 <= year_int <= 2100):
                raise serializers.ValidationError({'start_year': '사업개시년도는 1900년 이상 2100년 이하이어야 합니다.'})

        cp_months = attrs.get('construction_period_months')
        if cp_months is not None and not (1 <= cp_months <= 600):
            raise serializers.ValidationError({'construction_period_months': '공사기간은 1개월 이상 600개월 이하이어야 합니다.'})

        for field_name in (
            'order', 'num_unit', 'buy_land_extent', 'scheme_land_extent', 'donation_land_extent',
            'on_floor_area', 'under_floor_area', 'total_floor_area', 'build_area',
            'floor_area_ratio', 'num_legal_parking', 'num_planed_parking',
        ):
            val = attrs.get(field_name)
            if val is not None and val < 0:
                raise serializers.ValidationError({field_name: '0 이상의 값만 입력할 수 있습니다.'})

        btl = attrs.get('build_to_land_ratio')
        if btl is not None and (btl < 0 or btl > 100):
            raise serializers.ValidationError({'build_to_land_ratio': '건폐율은 0 이상 100 이하이어야 합니다.'})
        return attrs

    def get_salesbillissue(self, obj):
        issue_proj = getattr(obj, 'issue_project', None)
        if issue_proj and issue_proj.status == '9':
            return None
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return None
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            readable_ids = self.context.get('readable_notice_project_ids')
            if readable_ids is not None:
                if not issue_proj or issue_proj.pk not in readable_ids:
                    return None
            elif not issue_proj or 'notice.read' not in issue_proj.get_user_permissions(user):
                return None
        bill = getattr(obj, 'salesbillissue', None)
        if bill is None:
            return None
        return SalesBillInProjectSerializer(bill, context=self.context).data

    @staticmethod
    def get_company(obj):
        return obj.issue_project.company.pk if obj.issue_project and obj.issue_project.company else None

    def _create_default_required_documents(self, project):
        """
        프로젝트에 기본 필요 서류 자동 생성

        Args:
            project: Project 인스턴스
        """
        # 기본 서류 타입들을 RequiredDocument로 자동 등록
        default_document_types = DocumentType.objects.filter(
            is_default_item=True,
            is_active=True
        ).order_by('id')

        request = self.context.get('request')
        creator = request.user if request else None

        required_docs = [
            RequiredDocument(
                project=project,
                document_type=doc_type,
                sort=doc_type.sort,
                quantity=doc_type.default_quantity,
                require_type=doc_type.require_type,
                description=doc_type.description,
                creator=creator
            )
            for doc_type in default_document_types
        ]

        if required_docs:
            RequiredDocument.objects.bulk_create(required_docs)

    def _sync_required_documents(self, project):
        """
        프로젝트의 필요 서류를 DocumentType과 동기화 (insert-only: 기존 커스텀 서류 설정 유지)
        """
        existing_doc_types = set(
            RequiredDocument.objects.filter(project=project).values_list('document_type_id', flat=True)
        )

        # 기본 서류 중 아직 없는 것들만 추가
        default_document_types = DocumentType.objects.filter(
            is_default_item=True,
            is_active=True
        ).exclude(id__in=existing_doc_types).order_by('id')

        request = self.context.get('request')
        creator = request.user if request else None

        new_docs = [
            RequiredDocument(
                project=project,
                document_type=doc_type,
                sort=doc_type.sort,
                quantity=doc_type.default_quantity,
                require_type=doc_type.require_type,
                description=doc_type.description,
                creator=creator
            )
            for doc_type in default_document_types
        ]

        if new_docs:
            RequiredDocument.objects.bulk_create(new_docs)

    @transaction.atomic
    def create(self, validated_data):
        """프로젝트 생성 시 기존 IssueProject 매칭 또는 신규 IssueProject 생성 및 기본 필요 서류 자동 등록"""
        issue_project = validated_data.pop('issue_project', None)
        sub_name = validated_data.pop('sub_name', None)
        slug = validated_data.pop('slug', None)
        desc = validated_data.pop('desc', '')
        slack_notifications_enabled = validated_data.pop('slack_notifications_enabled', False)
        company_id = validated_data.pop('company_id', None)

        request = self.context.get('request')
        user = getattr(request, 'user', None)
        is_admin = bool(user and user.is_authenticated and (user.is_superuser or getattr(user, 'work_manager', False)))

        if issue_project:
            if issue_project.status in ('2', '9'):
                raise serializers.ValidationError({'issue_project': '닫힘 또는 잠금 상태의 워크스페이스는 연결할 수 없습니다.'})
            if issue_project.type == '1':
                raise serializers.ValidationError({'issue_project': '본사 관리(HQ) 워크스페이스는 프로젝트로 연결할 수 없습니다.'})
            if user and user.is_authenticated and not is_admin:
                if 'project.create' not in set(issue_project.get_user_permissions(user)):
                    raise PermissionDenied('해당 워크스페이스에 프로젝트를 연결할 권한이 없습니다.')
            # 기존 워크스페이스와 매칭
            if Project.objects.using('default').filter(issue_project=issue_project).exists():
                raise serializers.ValidationError({"issue_project": "이미 다른 프로젝트와 연결된 워크스페이스입니다."})
            if issue_project.type != '2':
                issue_project.type = '2'
                issue_project.save(update_fields=['type'])
            # 기본 모듈(Module) 객체 연계 확인 및 생성
            Module.objects.get_or_create(project=issue_project)
        else:
            # 1. 회사 결정 (명시 전달 시 존재 및 권한 검증, 미전달 시 기본 회사 조회)
            locked_company_ids = set(get_locked_hq_company_ids())
            if company_id is not None:
                if company_id in locked_company_ids:
                    raise serializers.ValidationError({'company_id': '잠금 보관된 회사에는 프로젝트를 생성할 수 없습니다.'})
                if user and user.is_authenticated and not is_admin:
                    allowed_company_ids = set(get_company_ids_with_permission(user))
                    if company_id not in allowed_company_ids:
                        raise serializers.ValidationError({'company_id': '해당 회사에 프로젝트를 생성할 권한이 없습니다.'})
                try:
                    company = Company.objects.get(pk=company_id)
                except Company.DoesNotExist:
                    raise serializers.ValidationError({'company_id': '존재하지 않는 회사입니다.'})
            else:
                if user and user.is_authenticated and not is_admin:
                    allowed_company_ids = get_company_ids_with_permission(user)
                    company = (
                        Company.objects.filter(pk__in=allowed_company_ids, is_default=True).first()
                        or Company.objects.filter(pk__in=allowed_company_ids).order_by('id').first()
                    )
                else:
                    company = (
                        Company.objects.exclude(pk__in=locked_company_ids).filter(is_default=True).first()
                        or Company.objects.exclude(pk__in=locked_company_ids).order_by('id').first()
                    )

            if not company:
                raise serializers.ValidationError({"company_id": "설정된 메인 회사가 없거나 접근 가능한 회사가 없습니다."})

            # 2. IssueProject 생성 및 기본값 세팅
            creator = user if (user and user.is_authenticated) else None

            raw_slug = (slug or '').strip()
            if raw_slug:
                if not _SLUG_RE.match(raw_slug):
                    raise serializers.ValidationError({'slug': '식별자는 영문 소문자(a-z), 숫자, 대쉬(-), 밑줄(_)만 사용할 수 있습니다.'})
                effective_slug = raw_slug
            else:
                auto_slug = slugify(validated_data.get('name') or '', allow_unicode=False)
                effective_slug = auto_slug or f'project-{uuid.uuid4().hex[:8]}'
                if IssueProject.objects.using('default').filter(slug=effective_slug).exists():
                    raise serializers.ValidationError({"slug": "이미 존재하는 식별자(Slug)입니다."})

            if raw_slug and IssueProject.objects.using('default').filter(slug=effective_slug).exists():
                raise serializers.ValidationError({"slug": "이미 존재하는 식별자(Slug)입니다."})

            issue_project = IssueProject.objects.create(
                company=company,
                type='2',  # 부동산개발
                name=sub_name or validated_data.get('name'),
                slug=effective_slug,
                description=desc,
                is_public=True,
                slack_notifications_enabled=slack_notifications_enabled,
                creator=creator
            )
            # 부동산개발 프로젝트 기본 역할 및 트래커 동적 할당
            dev_roles = Role.objects.filter(is_for_dev_project=True)
            if not dev_roles.exists():
                dev_roles = Role.objects.filter(
                    models.Q(category='ibs_pr_manage') |
                    models.Q(category='work_space', name__startswith='[PR]')
                )
            issue_project.allowed_roles.set(dev_roles)

            # 비관리자 생성자가 생성 직후 403을 받지 않도록 멤버 및 기본 역할 자동 등록
            if creator and not is_admin:
                member, _ = Member.objects.get_or_create(project=issue_project, user=creator)
                creator_role = (
                    dev_roles.filter(permissions__code='project.create').first()
                    or dev_roles.first()
                )
                if creator_role is not None:
                    member.roles.add(creator_role)

            dev_trackers = Tracker.objects.filter(is_for_dev_project=True)
            if not dev_trackers.exists():
                dev_trackers = Tracker.objects.filter(pk__in=[4, 5, 6, 7, 8])
            issue_project.trackers.set(dev_trackers)

            # 기본 모듈(Module) 객체 연계 생성
            Module.objects.create(project=issue_project)

        # 3. Project 인스턴스 생성 및 필요서류 등록
        validated_data['issue_project'] = issue_project
        project = super().create(validated_data)
        self._create_default_required_documents(project)
        return project

    @transaction.atomic
    def update(self, instance, validated_data):
        """프로젝트 업데이트 시 연동된 IssueProject는 변경하지 않고 Project 정보 및 필요 서류 매핑"""
        # 생성 전용 write_only 필드 및 연동 워크스페이스(issue_project)는 수정 시 유입되더라도 제외
        validated_data.pop('issue_project', None)
        validated_data.pop('sub_name', None)
        validated_data.pop('slug', None)
        validated_data.pop('desc', None)
        validated_data.pop('slack_notifications_enabled', None)
        validated_data.pop('company_id', None)

        # 프로젝트 필드 업데이트 (IssueProject.name 동기화는 project.signals에서 처리)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        new_name = validated_data.get('name')
        if new_name and hasattr(instance, '_state') and 'issue_project' in instance._state.fields_cache:
            cached_ip = instance._state.fields_cache.get('issue_project')
            if cached_ip is not None and cached_ip.name != new_name:
                cached_ip.name = new_name

        # 필요 서류 동기화
        if not RequiredDocument.objects.filter(project=instance).exists():
            self._create_default_required_documents(instance)
        else:
            self._sync_required_documents(instance)

        return instance


class ProjectIncBudgetSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectIncBudget
        fields = ('pk', 'project', 'account', 'account_d2', 'account_d3', 'order_group',
                  'unit_type', 'item_name', 'average_price', 'quantity', 'budget', 'revised_budget')

    def validate(self, attrs):
        project = attrs.get('project') or (self.instance.project if self.instance else None)
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '예산 항목의 프로젝트는 변경할 수 없습니다.'})

        account = attrs.get('account') if 'account' in attrs else (self.instance.account if self.instance else None)
        account_d2 = attrs.get('account_d2') if 'account_d2' in attrs else (self.instance.account_d2 if self.instance else None)
        account_d3 = attrs.get('account_d3') if 'account_d3' in attrs else (self.instance.account_d3 if self.instance else None)
        order_group = attrs.get('order_group') if 'order_group' in attrs else (self.instance.order_group if self.instance else None)
        unit_type = attrs.get('unit_type') if 'unit_type' in attrs else (self.instance.unit_type if self.instance else None)

        if project and order_group and order_group.project_id != project.pk:
            raise serializers.ValidationError({'order_group': '차수의 프로젝트가 예산의 프로젝트와 일치하지 않습니다.'})
        if project and unit_type and unit_type.project_id != project.pk:
            raise serializers.ValidationError({'unit_type': '타입의 프로젝트가 예산의 프로젝트와 일치하지 않습니다.'})
        if account:
            if account.is_category_only or not account.is_active:
                raise serializers.ValidationError({'account': '사용 가능한 실거래 계정을 선택해야 합니다.'})
            if account.category in ('expense', 'transfer', 'cancel') or account.direction == 'withdraw':
                raise serializers.ValidationError({'account': '수입 예산에는 수익/입금 계정을 선택해야 합니다.'})
        if account_d2 and account_d3 and account_d3.d2_id != account_d2.pk:
            raise serializers.ValidationError({'account_d3': '소분류가 선택한 대분류에 속하지 않습니다.'})

        item_name = attrs.get('item_name', self.instance.item_name if self.instance else '')
        if not order_group and not unit_type and not (item_name or '').strip():
            raise serializers.ValidationError({'item_name': '차수와 타입을 선택하지 않은 경우 항목명칭을 입력해야 합니다.'})

        for field_name in ('average_price', 'budget', 'revised_budget'):
            val = attrs.get(field_name)
            if val is not None and val < 0:
                raise serializers.ValidationError({field_name: '0 이상의 값만 입력할 수 있습니다.'})
        qty = attrs.get('quantity', self.instance.quantity if self.instance else None)
        if qty is not None and qty <= 0:
            raise serializers.ValidationError({'quantity': '수량은 1 이상이어야 합니다.'})

        if project and order_group and unit_type:
            dup_qs = ProjectIncBudget.objects.using('default').filter(
                project=project,
                order_group=order_group,
                unit_type=unit_type,
            )
            if self.instance:
                dup_qs = dup_qs.exclude(pk=self.instance.pk)
            if dup_qs.exists():
                raise serializers.ValidationError('해당 프로젝트의 동일 차수 및 타입 수입예산이 이미 존재합니다.')
        return attrs


class ProjectOutBudgetSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectOutBudget
        fields = ('pk', 'project', 'order', 'account', 'account_d2', 'account_d3',
                  'account_opt', 'basis_calc', 'budget', 'revised_budget')

    def validate(self, attrs):
        project = attrs.get('project') or (self.instance.project if self.instance else None)
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '예산 항목의 프로젝트는 변경할 수 없습니다.'})

        account = attrs.get('account') if 'account' in attrs else (self.instance.account if self.instance else None)
        account_d2 = attrs.get('account_d2') if 'account_d2' in attrs else (self.instance.account_d2 if self.instance else None)
        account_d3 = attrs.get('account_d3') if 'account_d3' in attrs else (self.instance.account_d3 if self.instance else None)

        if account:
            if account.is_category_only or not account.is_active:
                raise serializers.ValidationError({'account': '사용 가능한 실거래 지출 계정을 선택해야 합니다.'})
            if account.category != 'expense':
                raise serializers.ValidationError({'account': '지출 예산에는 비용(expense) 계정만 선택할 수 있습니다.'})
            if account.depth != 2:
                raise serializers.ValidationError({'account': '지출 예산에는 2단계(depth=2) 비용 계정만 선택할 수 있습니다.'})
        if account_d2 and account_d3 and account_d3.d2_id != account_d2.pk:
            raise serializers.ValidationError({'account_d3': '소분류가 선택한 대분류에 속하지 않습니다.'})

        for field_name in ('order', 'budget', 'revised_budget'):
            val = attrs.get(field_name)
            if val is not None and val < 0:
                raise serializers.ValidationError({field_name: '0 이상의 값만 입력할 수 있습니다.'})

        if project and account:
            dup_qs = ProjectOutBudget.objects.using('default').filter(project=project, account=account)
            if self.instance:
                dup_qs = dup_qs.exclude(pk=self.instance.pk)
            if dup_qs.exists():
                raise serializers.ValidationError({'account': '해당 프로젝트에 동일 계정 지출예산이 이미 존재합니다.'})
        return attrs


class ProAccountParentSerializer(serializers.ModelSerializer):
    """상위 계정 정보 (depth=1)"""
    children_pks = serializers.SerializerMethodField()

    class Meta:
        model = ProjectAccount
        fields = ('pk', 'name', 'children_pks')

    @staticmethod
    def get_children_pks(obj):
        """같은 parent 아래의 활성 실거래 하위 계정 pk 목록 (prefetch 캐시 활용)"""
        return [c.pk for c in obj.children.all() if c.is_active and not c.is_category_only]


class ProAccountInBudgetSerializer(serializers.ModelSerializer):
    """예산 항목 계정 정보 (depth=2)"""
    parent = ProAccountParentSerializer(read_only=True)

    class Meta:
        model = ProjectAccount
        fields = ('pk', 'name', 'parent')


class ProAccoD2InBudgetSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectAccountD2
        fields = ('pk', 'name', 'pro_d3s')


class ProAccoD3InBudgetSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectAccountD3
        fields = ('pk', 'name')


class StatusOutBudgetSerializer(serializers.ModelSerializer):
    account = ProAccountInBudgetSerializer(read_only=True)
    account_d2 = ProAccoD2InBudgetSerializer(read_only=True)
    account_d3 = ProAccoD3InBudgetSerializer(read_only=True)

    class Meta:
        model = ProjectOutBudget
        fields = ('pk', 'project', 'order', 'account', 'account_d2', 'account_d3',
                  'account_opt', 'basis_calc', 'budget', 'revised_budget')

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '예산 항목의 프로젝트는 변경할 수 없습니다.'})
        for field_name in ('order', 'budget', 'revised_budget'):
            val = attrs.get(field_name)
            if val is not None and val < 0:
                raise serializers.ValidationError({field_name: '0 이상의 값만 입력할 수 있습니다.'})
        return attrs


class LedgerExecAmountToBudgetSerializer(serializers.Serializer):
    """ledger 기반 집행금액 Serializer (ProjectAccountingEntry 기반)"""
    account = serializers.SerializerMethodField()
    all_sum = serializers.IntegerField()
    month_sum = serializers.IntegerField()

    @staticmethod
    def get_account(obj):
        return obj.get('budget_account', obj.get('account'))


class TotalSiteAreaSerializer(serializers.ModelSerializer):
    project = serializers.IntegerField()
    official = serializers.DecimalField(max_digits=16, decimal_places=7, allow_null=True)
    returned = serializers.DecimalField(max_digits=16, decimal_places=7, allow_null=True)
    incorporated = serializers.DecimalField(max_digits=16, decimal_places=7, allow_null=True)

    class Meta:
        model = Site
        fields = ('project', 'official', 'returned', 'incorporated')


class SiteOwnerInSiteSerializer(serializers.ModelSerializer):
    own_sort_desc = serializers.CharField(source='get_own_sort_display', read_only=True)

    class Meta:
        model = SiteOwner
        fields = ('pk', 'owner', 'own_sort_desc')


class FileInSiteDataSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = SiteInfoFile
        fields = ('pk', 'file', 'file_name', 'file_size', 'created', 'creator')


class FileInSiteContDataSerializer(serializers.ModelSerializer):
    creator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = SiteContractFile
        fields = ('pk', 'file', 'file_name', 'file_size', 'created', 'creator')


class SiteSerializer(serializers.ModelSerializer):
    owners = SiteOwnerInSiteSerializer(many=True, read_only=True)
    site_info_files = FileInSiteDataSerializer(many=True, read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    updator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = Site
        fields = ('pk', 'project', 'order', 'district', 'lot_number', 'site_purpose',
                  'official_area', 'returned_area', 'incorporated_area', 'notice_price', 'rights_a',
                  'rights_b', 'dup_issue_date', 'owners', 'note', 'site_info_files',
                  'creator', 'updator', 'created', 'updated')

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '부지의 프로젝트는 변경할 수 없습니다.'})

        for field_name in ('order', 'official_area', 'returned_area', 'notice_price'):
            val = attrs.get(field_name)
            if val is not None and val < 0:
                raise serializers.ValidationError({field_name: '0 이상의 값만 입력할 수 있습니다.'})

        project = attrs.get('project', getattr(self.instance, 'project', None))
        official_area = attrs.get('official_area', getattr(self.instance, 'official_area', None))
        returned_area = attrs.get('returned_area', getattr(self.instance, 'returned_area', None))
        incorporated_area = attrs.get('incorporated_area', getattr(self.instance, 'incorporated_area', None))
        if incorporated_area is not None:
            if incorporated_area < 0:
                raise serializers.ValidationError({'incorporated_area': '편입면적은 0보다 작을 수 없습니다.'})
            is_returned = bool(project and project.is_returned_area and returned_area is not None)
            if is_returned:
                base_area = max(official_area, returned_area) if official_area is not None else returned_area
                label = '기준면적(대지면적/환지면적)'
            else:
                base_area = official_area
                label = '공부상 면적(대지면적)'
            if base_area is not None and incorporated_area > base_area:
                raise serializers.ValidationError({'incorporated_area': f'편입면적은 {label}보다 클 수 없습니다.'})
        return attrs

    @staticmethod
    def _parse_file_pk(raw_value, field_label):
        pk = _parse_bounded_int(raw_value)
        if pk is None:
            raise serializers.ValidationError({field_label: f'유효하지 않은 파일 ID입니다: {raw_value}'})
        return pk

    @transaction.atomic
    def create(self, validated_data):
        request = self.context.get('request')
        new_file = None
        if request and hasattr(request, 'FILES'):
            candidate = request.FILES.get('newFile') or request.FILES.get('file') or request.FILES.get('new_file')
            if candidate is not None:
                _validate_api_upload_file(candidate, 'newFile')
                new_file = candidate

        site = Site.objects.create(**validated_data)
        created_names = []
        try:
            if new_file is not None:
                creator = request.user if getattr(request.user, 'is_authenticated', False) else None
                info_file = SiteInfoFile(site=site, file=new_file, creator=creator)
                info_file.save()
                if info_file.file and info_file.file.name:
                    created_names.append(info_file.file.name)
        except Exception:
            _cleanup_storage_names(created_names)
            raise
        return site

    @transaction.atomic
    def update(self, instance, validated_data):
        request = self.context.get('request')
        new_file = None
        file_to_edit = None
        cng_file = None
        file_to_delete = None

        if request:
            data = request.data
            files = getattr(request, 'FILES', {})

            candidate = files.get('newFile') or files.get('file') or files.get('new_file')
            if candidate is not None:
                _validate_api_upload_file(candidate, 'newFile')
                new_file = candidate

            edit_file = data.get('editFile', None)
            cng_candidate = files.get('cngFile', None)
            if edit_file not in (None, '') and cng_candidate is not None:
                _validate_api_upload_file(cng_candidate, 'cngFile')
                cng_file = cng_candidate
                edit_file_pk = self._parse_file_pk(edit_file, 'editFile')
                try:
                    file_to_edit = SiteInfoFile.objects.get(pk=edit_file_pk, site=instance)
                except SiteInfoFile.DoesNotExist:
                    raise serializers.ValidationError({'editFile': f'File with ID {edit_file_pk} does not exist.'})

            del_file = data.get('delFile', None)
            if del_file not in (None, ''):
                del_file_pk = self._parse_file_pk(del_file, 'delFile')
                try:
                    file_to_delete = SiteInfoFile.objects.get(pk=del_file_pk, site=instance)
                except SiteInfoFile.DoesNotExist:
                    raise serializers.ValidationError({'delFile': f'File with ID {del_file_pk} does not exist.'})

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        user = request.user if (request and getattr(request.user, 'is_authenticated', False)) else None
        if user is not None:
            instance.updator = user
        instance.save()

        created_names = []
        try:
            if new_file is not None:
                created_file = SiteInfoFile.objects.create(site=instance, file=new_file, creator=user)
                if created_file.file and created_file.file.name:
                    created_names.append(created_file.file.name)

            if file_to_edit is not None and cng_file is not None:
                try:
                    file_to_edit.file = cng_file
                    file_to_edit.save()
                    if file_to_edit.file and file_to_edit.file.name:
                        created_names.append(file_to_edit.file.name)
                except serializers.ValidationError:
                    raise
                except Exception:
                    logger.exception("사이트 파일 교체 중 오류 발생 (site=%s, edit_file=%s)", instance.pk, file_to_edit.pk)
                    raise serializers.ValidationError('An error occurred while replacing the file.')

            if file_to_delete is not None:
                file_to_delete.delete()
        except Exception:
            _cleanup_storage_names(created_names)
            raise

        return instance


class AllSiteSerializer(serializers.ModelSerializer):
    __str__ = serializers.ReadOnlyField()

    class Meta:
        model = Site
        fields = ('pk', '__str__')


class TotalOwnerAreaSerializer(serializers.ModelSerializer):
    project = serializers.IntegerField()
    owned_area = serializers.DecimalField(max_digits=16, decimal_places=7, allow_null=True)

    class Meta:
        model = SiteOwner
        fields = ('project', 'owned_area')


class RelationsInSiteOwnerSerializer(serializers.ModelSerializer):
    site = serializers.ReadOnlyField(source='site.pk')
    __str__ = serializers.ReadOnlyField(source='site.__str__')

    class Meta:
        model = SiteOwnshipRelationship
        fields = ('pk', 'site', '__str__', 'ownership_ratio', 'owned_area', 'acquisition_date')


class SiteOwnerConsultationLogsSerializer(serializers.ModelSerializer):
    """토지 소유자 상담 내역 Serializer"""
    consultant = SimpleUserSerializer(read_only=True)
    consultant_id = serializers.PrimaryKeyRelatedField(
        source='consultant',
        queryset=User.objects.filter(is_active=True),
        write_only=True,
        required=False,
        allow_null=True,
    )
    creator = SimpleUserSerializer(read_only=True)
    updator = SimpleUserSerializer(read_only=True)
    channel_display = serializers.CharField(source='get_channel_display', read_only=True)

    class Meta:
        model = SiteOwnerConsultationLogs
        fields = ('pk', 'site_owner', 'consultation_date', 'channel', 'channel_display',
                  'title', 'content', 'consultant', 'consultant_id', 'follow_up_required', 'follow_up_note',
                  'completion_date', 'creator', 'updator', 'created', 'updated')
        read_only_fields = ('created', 'updated')

    def validate(self, attrs):
        if self.instance and 'site_owner' in attrs and attrs['site_owner'].pk != self.instance.site_owner_id:
            raise serializers.ValidationError({'site_owner': '상담 기록의 소유자는 변경할 수 없습니다.'})
        site_owner = attrs.get('site_owner') or (self.instance.site_owner if self.instance else None)
        consultant = attrs.get('consultant')
        if consultant is not None and site_owner is not None:
            request = self.context.get('request')
            req_user = getattr(request, 'user', None)
            is_admin = bool(req_user and req_user.is_authenticated and (req_user.is_superuser or getattr(req_user, 'work_manager', False)))
            if not is_admin:
                issue_project = getattr(getattr(site_owner, 'project', None), 'issue_project', None)
                if not issue_project or not issue_project.members.filter(user=consultant).exists():
                    raise serializers.ValidationError({'consultant_id': '해당 프로젝트 소속 구성원만 상담담당자로 지정할 수 있습니다.'})
        consultation_date = attrs.get(
            'consultation_date',
            self.instance.consultation_date if self.instance else None,
        )
        completion_date = attrs.get(
            'completion_date',
            self.instance.completion_date if self.instance else None,
        )
        if consultation_date and completion_date and completion_date < consultation_date:
            raise serializers.ValidationError({'completion_date': '처리완료일은 상담일자보다 빠를 수 없습니다.'})
        return attrs


class SiteOwnerSerializer(serializers.ModelSerializer):
    date_of_birth = serializers.DateField(
        input_formats=["%Y-%m-%d"],  # 허용할 날짜 형식
        required=False,  # 필수 입력이 아님
        allow_null=True,  # Null 값 허용
        error_messages={
            "invalid": "날짜 형식이 잘못되었습니다. YYYY-MM-DD 형식으로 입력하세요."
        }
    )
    own_sort_desc = serializers.CharField(source='get_own_sort_display', read_only=True)
    sites = RelationsInSiteOwnerSerializer(source='relations', many=True, read_only=True)
    consultation_logs = SiteOwnerConsultationLogsSerializer(many=True, read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    updator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = SiteOwner
        fields = ('pk', 'project', 'owner', 'use_consent', 'date_of_birth', 'phone1',
                  'phone2', 'zipcode', 'address1', 'address2', 'address3',
                  'own_sort', 'own_sort_desc', 'sites', 'consultation_logs', 'note',
                  'creator', 'updator', 'created', 'updated')

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '소유자의 프로젝트는 변경할 수 없습니다.'})
        return attrs

    @staticmethod
    def _extract_site_pks(initial_data):
        if hasattr(initial_data, 'getlist'):
            raw_sites = initial_data.getlist('sites')
        else:
            raw_sites = initial_data.get('sites', [])
        if not isinstance(raw_sites, (list, tuple, set)):
            raw_sites = [raw_sites] if raw_sites not in (None, '') else []
        pks = []
        for s in raw_sites:
            if s in (None, ''):
                continue
            parsed = _parse_bounded_int(s)
            if parsed is None:
                raise serializers.ValidationError({"sites": f"유효하지 않은 부지 ID 형식입니다: {s}"})
            pks.append(parsed)
        return list(dict.fromkeys(pks))

    @transaction.atomic
    def create(self, validated_data):
        sites = self._extract_site_pks(self.initial_data) if 'sites' in self.initial_data else []
        site_owner = SiteOwner.objects.create(**validated_data)

        if sites:
            sites_by_pk = Site.objects.in_bulk(sites)
            for site_pk in sites:
                site_instance = sites_by_pk.get(site_pk)
                if not site_instance:
                    raise serializers.ValidationError({"sites": f"Site with ID {site_pk} does not exist."})
                if site_instance.project_id != site_owner.project_id:
                    raise serializers.ValidationError({"sites": f"부지 #{site_pk}의 프로젝트가 소유자의 프로젝트와 일치하지 않습니다."})
                SiteOwnshipRelationship.objects.create(site=site_instance, site_owner=site_owner)

        return site_owner

    @transaction.atomic
    def update(self, instance, validated_data):
        if 'sites' in self.initial_data:
            sites = self._extract_site_pks(self.initial_data)
            existing_relations = list(SiteOwnshipRelationship.objects.filter(site_owner=instance))

            existing_site_pks = {r.site_id for r in existing_relations}
            incoming_site_pks = set(sites)

            # 삭제할 관계
            for relation in existing_relations:
                if relation.site_id not in incoming_site_pks:
                    relation.delete()

            # 새로 추가할 관계
            new_site_pks = [pk for pk in sites if pk not in existing_site_pks]
            if new_site_pks:
                target_project_id = instance.project_id
                sites_by_pk = Site.objects.in_bulk(new_site_pks)
                for site_pk in new_site_pks:
                    site = sites_by_pk.get(site_pk)
                    if not site:
                        raise serializers.ValidationError({"sites": f"Site with ID {site_pk} does not exist."})
                    if site.project_id != target_project_id:
                        raise serializers.ValidationError({"sites": f"부지 #{site_pk}의 프로젝트가 소유자의 프로젝트와 일치하지 않습니다."})
                    SiteOwnshipRelationship.objects.create(site=site, site_owner=instance)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        # Set updator from request context
        request = self.context.get('request')
        if request and getattr(request.user, 'is_authenticated', False):
            instance.updator = request.user
        instance.save()
        return instance


class SiteOwnerListSerializer(SiteOwnerSerializer):
    """목록 조회 경량화 Serializer (?include_logs=false 요청 시 consultation_logs 제외)"""

    class Meta(SiteOwnerSerializer.Meta):
        fields = tuple(f for f in SiteOwnerSerializer.Meta.fields if f != 'consultation_logs')


class AllOwnerSerializer(serializers.ModelSerializer):
    class Meta:
        model = SiteOwner
        fields = ('pk', 'owner')


class SiteOwnshipRelationshipSerializer(serializers.ModelSerializer):
    class Meta:
        model = SiteOwnshipRelationship
        fields = ('pk', 'site', 'site_owner', 'ownership_ratio', 'owned_area', 'acquisition_date')

    def validate(self, attrs):
        if self.instance:
            if 'site' in attrs and attrs['site'].pk != self.instance.site_id:
                raise serializers.ValidationError({'site': '소유관계의 부지는 변경할 수 없습니다.'})
            if 'site_owner' in attrs and attrs['site_owner'].pk != self.instance.site_owner_id:
                raise serializers.ValidationError({'site_owner': '소유관계의 소유자는 변경할 수 없습니다.'})
        site = attrs.get('site') or (self.instance.site if self.instance else None)
        site_owner = attrs.get('site_owner') or (self.instance.site_owner if self.instance else None)
        if site and site_owner and site.project_id != site_owner.project_id:
            raise serializers.ValidationError('부지의 프로젝트와 소유자의 프로젝트가 일치해야 합니다.')
        ratio = attrs.get('ownership_ratio')
        if ratio is not None:
            if ratio < 0 or ratio > 100:
                raise serializers.ValidationError({'ownership_ratio': '소유지분율은 0 이상 100 이하이어야 합니다.'})
            if site is not None:
                qs = SiteOwnshipRelationship.objects.using('default').filter(site_id=site.pk)
                if self.instance:
                    qs = qs.exclude(pk=self.instance.pk)
                other_ratio = qs.aggregate(total=Sum('ownership_ratio'))['total'] or Decimal('0')
                if other_ratio + ratio > Decimal('100'):
                    raise serializers.ValidationError({'ownership_ratio': '해당 부지의 총 소유지분 합계는 100%를 초과할 수 없습니다.'})
        owned_area = attrs.get('owned_area')
        if owned_area is not None:
            if owned_area < 0:
                raise serializers.ValidationError({'owned_area': '소유면적은 0 이상이어야 합니다.'})
            if site is not None and site.max_base_area is not None and owned_area > site.max_base_area:
                label = '기준면적(대지면적/환지면적)' if (site.project_id and site.project.is_returned_area and site.returned_area is not None) else '대지면적'
                raise serializers.ValidationError({'owned_area': f'소유면적은 해당 부지의 {label}보다 클 수 없습니다.'})
        return attrs


class TotalContractedAreaSerializer(serializers.ModelSerializer):
    project = serializers.IntegerField()
    contracted_area = serializers.DecimalField(max_digits=16, decimal_places=7, allow_null=True)
    total_price = serializers.IntegerField(allow_null=True, required=False)

    class Meta:
        model = SiteContract
        fields = ('project', 'contracted_area', 'total_price')


class SiteContractSerializer(serializers.ModelSerializer):
    owner_desc = SiteOwnerInSiteSerializer(source='owner', read_only=True)
    site_cont_files = FileInSiteContDataSerializer(many=True, read_only=True)
    creator = SimpleUserSerializer(read_only=True)
    updator = SimpleUserSerializer(read_only=True)

    class Meta:
        model = SiteContract
        fields = ('pk', 'project', 'owner', 'owner_desc', 'contract_date', 'total_price',
                  'contract_area', 'down_pay1', 'down_pay1_date', 'down_pay1_is_paid', 'down_pay2',
                  'down_pay2_date', 'down_pay2_is_paid', 'inter_pay1', 'inter_pay1_date',
                  'inter_pay1_is_paid', 'inter_pay2', 'inter_pay2_date', 'inter_pay2_is_paid',
                  'remain_pay', 'remain_pay_date', 'remain_pay_is_paid', 'ownership_completion',
                  'acc_bank', 'acc_number', 'acc_owner', 'site_cont_files', 'note',
                  'creator', 'updator', 'created', 'updated')

    def validate(self, attrs):
        if self.instance and 'project' in attrs and attrs['project'].pk != self.instance.project_id:
            raise serializers.ValidationError({'project': '계약의 프로젝트는 변경할 수 없습니다.'})
        project = attrs.get('project') or (self.instance.project if self.instance else None)
        owner = attrs.get('owner') or (self.instance.owner if self.instance else None)
        if project and owner and project.pk != owner.project_id:
            raise serializers.ValidationError({'owner': '계약의 프로젝트와 소유자의 프로젝트가 일치해야 합니다.'})

        total_price = attrs.get('total_price', self.instance.total_price if self.instance else None)
        if total_price is not None and total_price <= 0:
            raise serializers.ValidationError({'total_price': '총 매매대금은 0보다 커야 합니다.'})

        for field_name in ('contract_area', 'down_pay1', 'down_pay2', 'inter_pay1', 'inter_pay2', 'remain_pay'):
            val = attrs.get(field_name)
            if val is not None and val < 0:
                raise serializers.ValidationError({field_name: '0 이상의 값만 입력할 수 있습니다.'})

        if total_price is not None:
            installment_sum = sum(
                (attrs[f] if f in attrs else (getattr(self.instance, f, None) if self.instance else None)) or 0
                for f in ('down_pay1', 'down_pay2', 'inter_pay1', 'inter_pay2', 'remain_pay')
            )
            if installment_sum > total_price:
                raise serializers.ValidationError({'total_price': '계약금·중도금·잔금 합계는 총매매대금을 초과할 수 없습니다.'})
        return attrs

    @staticmethod
    def _parse_file_pk(raw_value, field_label):
        pk = _parse_bounded_int(raw_value)
        if pk is None:
            raise serializers.ValidationError({field_label: f'유효하지 않은 파일 ID입니다: {raw_value}'})
        return pk

    @staticmethod
    def _collect_uploaded_files(request):
        files = getattr(request, 'FILES', None)
        if not files:
            return []
        raw_files = list(files.getlist('new_files') or files.getlist('newFiles'))
        single_file = files.get('newFile') or files.get('file') or files.get('new_file')
        if single_file is not None and single_file not in raw_files:
            raw_files.append(single_file)
        if len(raw_files) > _MAX_SITE_UPLOAD_COUNT:
            raise serializers.ValidationError({'new_files': f'한 번에 최대 {_MAX_SITE_UPLOAD_COUNT}개까지만 업로드할 수 있습니다.'})
        for f in raw_files:
            _validate_api_upload_file(f, 'new_files')
        return raw_files

    @transaction.atomic
    def create(self, validated_data):
        request = self.context.get('request')
        uploaded_files = self._collect_uploaded_files(request) if request else []
        user = request.user if (request and getattr(request.user, 'is_authenticated', False)) else None

        # SiteOwner.use_consent=True 동기화는 project.signals에서 처리
        site_contract = SiteContract.objects.create(**validated_data)

        created_names = []
        try:
            for f in uploaded_files:
                cf = SiteContractFile.objects.create(site_contract=site_contract, file=f, creator=user)
                if cf.file and cf.file.name:
                    created_names.append(cf.file.name)
        except Exception:
            _cleanup_storage_names(created_names)
            raise

        return site_contract

    @transaction.atomic
    def update(self, instance, validated_data):
        request = self.context.get('request')
        user = request.user if (request and getattr(request.user, 'is_authenticated', False)) else None
        uploaded_files = []
        file_to_edit = None
        cng_file = None
        del_ids = set()

        if request:
            data = request.data
            files = getattr(request, 'FILES', {})
            uploaded_files = self._collect_uploaded_files(request)

            # 단일 파일 교체 (editFile + cngFile) 선검증
            edit_file = data.get('editFile', None)
            cng_candidate = files.get('cngFile', None)
            if edit_file not in (None, '') and cng_candidate is not None:
                _validate_api_upload_file(cng_candidate, 'cngFile')
                cng_file = cng_candidate
                edit_file_pk = self._parse_file_pk(edit_file, 'editFile')
                try:
                    file_to_edit = SiteContractFile.objects.get(pk=edit_file_pk, site_contract=instance)
                except SiteContractFile.DoesNotExist:
                    raise serializers.ValidationError({'editFile': f'File with ID {edit_file_pk} does not exist.'})

            # 다중 파일 삭제 처리 (del_files, delFiles, files_del 합집합)
            def get_del_ids(d, key):
                if hasattr(d, 'getlist'):
                    vals = d.getlist(key)
                else:
                    vals = d.get(key, [])
                if not isinstance(vals, list):
                    vals = [vals] if vals not in (None, '') else []
                res = []
                for v in vals:
                    if v in (None, ''):
                        continue
                    if isinstance(v, str) and ',' in v:
                        for part in v.split(','):
                            token = part.strip()
                            if token:
                                res.append(self._parse_file_pk(token, key))
                    else:
                        res.append(self._parse_file_pk(v, key))
                return res

            for key in ('del_files', 'delFiles', 'files_del'):
                del_ids.update(get_del_ids(data, key))

            del_file = data.get('delFile', None) or data.get('del_file', None)
            if del_file not in (None, ''):
                del_ids.add(self._parse_file_pk(del_file, 'delFile'))

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        if user is not None:
            instance.updator = user
        instance.save()

        created_names = []
        try:
            for f in uploaded_files:
                cf = SiteContractFile.objects.create(site_contract=instance, file=f, creator=user)
                if cf.file and cf.file.name:
                    created_names.append(cf.file.name)

            if file_to_edit is not None and cng_file is not None:
                try:
                    file_to_edit.file = cng_file
                    file_to_edit.save()
                    if file_to_edit.file and file_to_edit.file.name:
                        created_names.append(file_to_edit.file.name)
                except serializers.ValidationError:
                    raise
                except Exception:
                    logger.exception("계약 파일 교체 중 오류 발생 (contract=%s, edit_file=%s)", instance.pk, file_to_edit.pk)
                    raise serializers.ValidationError('An error occurred while replacing the file.')

            if del_ids:
                SiteContractFile.objects.filter(pk__in=del_ids, site_contract=instance).delete()
        except Exception:
            _cleanup_storage_names(created_names)
            raise

        return instance
