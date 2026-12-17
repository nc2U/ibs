import logging

from django.db import models, transaction
from rest_framework import serializers

logger = logging.getLogger(__name__)

from apiV1.serializers.accounts import SimpleUserSerializer
from company.models import Company
from contract.models import DocumentType, RequiredDocument
from ibs.models import ProjectAccountD2, ProjectAccountD3
from ledger.models import ProjectAccount
from notice.models import SalesBillIssue
from project.models import (Project, ProjectIncBudget, ProjectOutBudget, Site, SiteInfoFile,
                            SiteOwner, SiteOwnshipRelationship, SiteContract,
                            SiteContractFile, SiteOwnerConsultationLogs, PROJECT_KIND_CHOICES)
from work.models import IssueProject, Module, Role, Tracker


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
    sub_name = serializers.CharField(write_only=True, required=False, allow_blank=True)
    slug = serializers.CharField(write_only=True, required=False, allow_blank=True)
    desc = serializers.CharField(write_only=True, required=False, allow_blank=True)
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

    def get_salesbillissue(self, obj):
        issue_proj = getattr(obj, 'issue_project', None)
        if issue_proj and issue_proj.status == '9':
            return None
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return None
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            if not issue_proj or 'notice.read' not in issue_proj.get_user_permissions(user):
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
        프로젝트의 필요 서류를 DocumentType과 동기화

        1. 기존 서류의 필드 업데이트 (sort, quantity, require_type, description)
        2. 새로운 기본 서류 추가
        3. 비활성화된 서류는 그대로 유지 (이미 제출된 서류가 있을 수 있음)

        Args:
            project: Project 인스턴스
        """
        # 현재 프로젝트의 RequiredDocument 조회 (document_type과 함께)
        existing_docs = RequiredDocument.objects.filter(project=project).select_related('document_type')

        # 기존 문서들의 필드를 DocumentType과 동기화
        request = self.context.get('request')
        updator = request.user if request else None

        docs_to_update = []
        for req_doc in existing_docs:
            doc_type = req_doc.document_type
            # DocumentType의 필드가 변경되었는지 확인
            if (req_doc.sort != doc_type.sort or
                    req_doc.quantity != doc_type.default_quantity or
                    req_doc.require_type != doc_type.require_type or
                    req_doc.description != doc_type.description):
                req_doc.sort = doc_type.sort
                req_doc.quantity = doc_type.default_quantity
                req_doc.require_type = doc_type.require_type
                req_doc.description = doc_type.description
                req_doc.updator = updator
                docs_to_update.append(req_doc)

        # 변경된 문서들 일괄 업데이트 (auto_now 필드인 'updated'는 제외)
        if docs_to_update:
            RequiredDocument.objects.bulk_update(
                docs_to_update,
                ['sort', 'quantity', 'require_type', 'description', 'updator']
            )

        # 현재 프로젝트에 등록된 서류 타입 ID들
        existing_doc_types = set(doc.document_type_id for doc in existing_docs)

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

        if issue_project:
            # 기존 워크스페이스와 매칭
            if hasattr(issue_project, 'project') and issue_project.project:
                raise serializers.ValidationError({"issue_project": "이미 다른 프로젝트와 연결된 워크스페이스입니다."})
            if issue_project.type != '2':
                issue_project.type = '2'
                issue_project.save(update_fields=['type'])
            # 기본 모듈(Module) 객체 연계 확인 및 생성
            Module.objects.get_or_create(project=issue_project)
        else:
            # 1. 회사 결정 (전달되었거나 기본 회사 조회)
            if company_id:
                try:
                    company = Company.objects.get(pk=company_id)
                except Company.DoesNotExist:
                    company = Company.objects.filter(is_default=True).first() or Company.objects.order_by('id').first()
            else:
                company = Company.objects.filter(is_default=True).first() or Company.objects.order_by('id').first()

            if not company:
                raise serializers.ValidationError({"company_id": "설정된 메인 회사가 없으며 회사 ID가 누락되었습니다."})

            # 2. IssueProject 생성 및 기본값 세팅
            creator = self.context.get('request').user if self.context.get('request') else None

            effective_slug = slug or validated_data.get('name')
            if effective_slug and IssueProject.objects.filter(slug=effective_slug).exists():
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

        # 프로젝트 필드 업데이트
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        # 연동된 IssueProject 명칭 동기화
        new_name = validated_data.get('name')
        if new_name and instance.issue_project and instance.issue_project.name != new_name:
            instance.issue_project.name = new_name
            instance.issue_project.save(update_fields=['name'])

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
        order_group = attrs.get('order_group') if 'order_group' in attrs else (self.instance.order_group if self.instance else None)
        unit_type = attrs.get('unit_type') if 'unit_type' in attrs else (self.instance.unit_type if self.instance else None)

        if project and order_group and order_group.project_id != project.pk:
            raise serializers.ValidationError({'order_group': '차수의 프로젝트가 예산의 프로젝트와 일치하지 않습니다.'})
        if project and unit_type and unit_type.project_id != project.pk:
            raise serializers.ValidationError({'unit_type': '타입의 프로젝트가 예산의 프로젝트와 일치하지 않습니다.'})
        return attrs


class ProjectOutBudgetSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectOutBudget
        fields = ('pk', 'project', 'order', 'account', 'account_d2', 'account_d3',
                  'account_opt', 'basis_calc', 'budget', 'revised_budget')


class ProAccountParentSerializer(serializers.ModelSerializer):
    """상위 계정 정보 (depth=1)"""
    children_pks = serializers.SerializerMethodField()

    class Meta:
        model = ProjectAccount
        fields = ('pk', 'name', 'children_pks')

    @staticmethod
    def get_children_pks(obj):
        """같은 parent 아래의 하위 계정 pk 목록 (pro_d3s 대체)"""
        return list(obj.children.filter(
            is_active=True,
            is_category_only=False
        ).values_list('pk', flat=True))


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
    account = ProAccountInBudgetSerializer()
    account_d2 = ProAccoD2InBudgetSerializer()
    account_d3 = ProAccoD3InBudgetSerializer()

    class Meta:
        model = ProjectOutBudget
        fields = ('pk', 'project', 'order', 'account', 'account_d2', 'account_d3',
                  'account_opt', 'basis_calc', 'budget', 'revised_budget')


class LedgerExecAmountToBudgetSerializer(serializers.Serializer):
    """ledger 기반 집행금액 Serializer (ProjectAccountingEntry 기반)"""
    account = serializers.IntegerField()
    all_sum = serializers.IntegerField()
    month_sum = serializers.IntegerField()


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
        official_area = attrs.get('official_area', getattr(self.instance, 'official_area', None))
        incorporated_area = attrs.get('incorporated_area', getattr(self.instance, 'incorporated_area', None))
        if incorporated_area is not None:
            if incorporated_area < 0:
                raise serializers.ValidationError({'incorporated_area': '편입면적은 0보다 작을 수 없습니다.'})
            if official_area is not None and incorporated_area > official_area:
                raise serializers.ValidationError({'incorporated_area': '편입면적은 공부상 면적(대지면적)보다 클 수 없습니다.'})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        site = Site.objects.create(**validated_data)

        request = self.context.get('request')
        if request:
            new_file = request.data.get('newFile', None)
            if new_file:
                info_file = SiteInfoFile(site=site, file=new_file, creator=request.user)
                info_file.save()
        return site

    @transaction.atomic
    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        # Set updator from request context
        request = self.context.get('request')
        if request:
            instance.updator = request.user
        instance.save()

        if request:
            data = request.data
            user = request.user

            new_file = data.get('newFile')
            if new_file:
                SiteInfoFile.objects.create(site=instance, file=new_file, creator=user)

            edit_file = data.get('editFile', None)  # pk of a file to edit
            cng_file = data.get('cngFile', None)  # new file to replace

            if edit_file and cng_file:
                try:
                    file_to_edit = SiteInfoFile.objects.get(pk=edit_file, site=instance)
                    file_to_edit.file = cng_file  # Save new file (file_cleanup_signals will handle old file removal)
                    file_to_edit.save()
                except SiteInfoFile.DoesNotExist:
                    raise serializers.ValidationError(f"File with ID {edit_file} does not exist.")
                except Exception:
                    logger.exception("사이트 파일 교체 중 오류 발생 (site=%s, edit_file=%s)", instance.pk, edit_file)
                    raise serializers.ValidationError('An error occurred while replacing the file.')

            del_file = data.get('delFile', None)
            if del_file:
                try:
                    file_to_delete = SiteInfoFile.objects.get(pk=del_file, site=instance)
                    file_to_delete.delete()
                except SiteInfoFile.DoesNotExist:
                    raise serializers.ValidationError(f"File with ID {del_file} does not exist.")

        return instance


class AllSiteSerializer(serializers.ModelSerializer):
    __str__ = serializers.ReadOnlyField()

    class Meta:
        model = Site
        fields = ('pk', '__str__')


class TotalOwnerAreaSerializer(serializers.ModelSerializer):
    project = serializers.IntegerField()
    owned_area = serializers.DecimalField(max_digits=16, decimal_places=7)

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
    channel_display = serializers.CharField(source='get_channel_display', read_only=True)

    class Meta:
        model = SiteOwnerConsultationLogs
        fields = ('pk', 'site_owner', 'consultation_date', 'channel', 'channel_display',
                  'title', 'content', 'consultant', 'follow_up_required', 'follow_up_note',
                  'completion_date', 'created', 'updated')
        read_only_fields = ('created', 'updated')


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

    @staticmethod
    def _extract_site_pks(initial_data):
        if hasattr(initial_data, 'getlist'):
            raw_sites = initial_data.getlist('sites')
        else:
            raw_sites = initial_data.get('sites', [])
        if not isinstance(raw_sites, (list, tuple, set)):
            raw_sites = [raw_sites] if raw_sites else []
        pks = []
        for s in raw_sites:
            try:
                pks.append(int(s))
            except (ValueError, TypeError):
                raise serializers.ValidationError({"sites": f"유효하지 않은 부지 ID 형식입니다: {s}"})
        return pks

    @transaction.atomic
    def create(self, validated_data):
        sites = self._extract_site_pks(self.initial_data) if 'sites' in self.initial_data else []
        site_owner = SiteOwner.objects.create(**validated_data)

        for site_pk in sites:
            try:
                site_instance = Site.objects.get(pk=site_pk)
            except Site.DoesNotExist:
                raise serializers.ValidationError({"sites": f"Site with ID {site_pk} does not exist."})
            if site_instance.project_id != site_owner.project_id:
                raise serializers.ValidationError({"sites": f"부지 #{site_pk}의 프로젝트가 소유자의 프로젝트와 일치하지 않습니다."})
            SiteOwnshipRelationship.objects.create(site=site_instance, site_owner=site_owner)

        return site_owner

    @transaction.atomic
    def update(self, instance, validated_data):
        if 'sites' in self.initial_data:
            sites = self._extract_site_pks(self.initial_data)
            existing_relations = SiteOwnshipRelationship.objects.filter(site_owner=instance)

            existing_site_pks = set(r.site_id for r in existing_relations)
            incoming_site_pks = set(sites)

            # 삭제할 관계
            for relation in existing_relations:
                if relation.site_id not in incoming_site_pks:
                    relation.delete()

            # 새로 추가할 관계
            target_project_id = (
                validated_data.get('project', instance.project).pk
                if hasattr(validated_data.get('project', instance.project), 'pk')
                else (validated_data.get('project') or instance.project_id)
            )
            for site_pk in incoming_site_pks - existing_site_pks:
                try:
                    site = Site.objects.get(pk=site_pk)
                except Site.DoesNotExist:
                    raise serializers.ValidationError({"sites": f"Site with ID {site_pk} does not exist."})
                if site.project_id != target_project_id:
                    raise serializers.ValidationError({"sites": f"부지 #{site_pk}의 프로젝트가 소유자의 프로젝트와 일치하지 않습니다."})
                SiteOwnshipRelationship.objects.create(site=site, site_owner=instance)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        # Set updator from request context
        request = self.context.get('request')
        if request:
            instance.updator = request.user
        instance.save()
        return instance


class AllOwnerSerializer(serializers.ModelSerializer):
    class Meta:
        model = SiteOwner
        fields = ('pk', 'owner')


class SiteOwnshipRelationshipSerializer(serializers.ModelSerializer):
    class Meta:
        model = SiteOwnshipRelationship
        fields = ('pk', 'site', 'site_owner', 'ownership_ratio', 'owned_area', 'acquisition_date')

    def validate(self, attrs):
        site = attrs.get('site') or (self.instance.site if self.instance else None)
        site_owner = attrs.get('site_owner') or (self.instance.site_owner if self.instance else None)
        if site and site_owner and site.project_id != site_owner.project_id:
            raise serializers.ValidationError('부지의 프로젝트와 소유자의 프로젝트가 일치해야 합니다.')
        return attrs


class TotalContractedAreaSerializer(serializers.ModelSerializer):
    project = serializers.IntegerField()
    contracted_area = serializers.DecimalField(max_digits=12, decimal_places=7, allow_null=True)
    total_price = serializers.IntegerField(allow_null=True, required=False)

    class Meta:
        model = SiteOwner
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
        project = attrs.get('project') or (self.instance.project if self.instance else None)
        owner = attrs.get('owner') or (self.instance.owner if self.instance else None)
        if project and owner and project.pk != owner.project_id:
            raise serializers.ValidationError({'owner': '계약의 프로젝트와 소유자의 프로젝트가 일치해야 합니다.'})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        site_contract = SiteContract.objects.create(**validated_data)

        # 불필요한 재조회 없이 FK를 통해 직접 update 실행
        SiteOwner.objects.filter(pk=site_contract.owner_id).update(use_consent=True)

        request = self.context.get('request')
        user = request.user if request else None

        # 1. 다중 파일 업로드 처리
        uploaded_files = []
        if request and hasattr(request, 'FILES'):
            uploaded_files = request.FILES.getlist('new_files') or request.FILES.getlist('newFiles')
            for f in uploaded_files:
                SiteContractFile.objects.create(site_contract=site_contract, file=f, creator=user)

        # 2. 단일 파일 업로드 하위 호환성
        new_file = self.initial_data.get('newFile', None)
        if not new_file and request and hasattr(request, 'FILES'):
            new_file = request.FILES.get('file') or request.FILES.get('new_file')
        if new_file and new_file not in uploaded_files:
            SiteContractFile.objects.create(site_contract=site_contract, file=new_file, creator=user)

        return site_contract

    @transaction.atomic
    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        # Set updator from request context
        request = self.context.get('request')
        if request:
            instance.updator = request.user
        instance.save()

        if request:
            data = request.data
            user = request.user

            # 1. 다중 파일 업로드 처리
            uploaded_files = []
            if hasattr(request, 'FILES'):
                uploaded_files = request.FILES.getlist('new_files') or request.FILES.getlist('newFiles')
                for f in uploaded_files:
                    SiteContractFile.objects.create(site_contract=instance, file=f, creator=user)

            # 2. 단일 파일 업로드 하위 호환성
            new_file = data.get('newFile')
            if not new_file and hasattr(request, 'FILES'):
                new_file = request.FILES.get('file') or request.FILES.get('new_file')
            if new_file and new_file not in uploaded_files:
                SiteContractFile.objects.create(site_contract=instance, file=new_file, creator=user)

            # 3. 단일 파일 교체 (editFile + cngFile)
            edit_file = data.get('editFile', None)  # pk of file to edit
            cng_file = data.get('cngFile', None)  # new file to replace

            if edit_file and cng_file:
                try:
                    file_to_edit = SiteContractFile.objects.get(pk=edit_file, site_contract=instance)
                    file_to_edit.file = cng_file  # Save new file (file_cleanup_signals will handle old file removal)
                    file_to_edit.save()
                except SiteContractFile.DoesNotExist:
                    raise serializers.ValidationError(f"File with ID {edit_file} does not exist.")
                except Exception:
                    logger.exception("계약 파일 교체 중 오류 발생 (contract=%s, edit_file=%s)", instance.pk, edit_file)
                    raise serializers.ValidationError('An error occurred while replacing the file.')

            # 4. 다중 파일 삭제 처리 (del_files, delFiles, files_del)
            def get_del_ids(d, key):
                if hasattr(d, 'getlist'):
                    vals = d.getlist(key)
                else:
                    vals = d.get(key, [])
                if not isinstance(vals, list):
                    vals = [vals] if vals else []
                res = []
                for v in vals:
                    if isinstance(v, str) and ',' in v:
                        res.extend([int(p.strip()) for p in v.split(',') if p.strip().isdigit()])
                    elif str(v).isdigit():
                        res.append(int(v))
                return res

            del_ids = get_del_ids(data, 'del_files') or get_del_ids(data, 'delFiles') or get_del_ids(data, 'files_del')
            if del_ids:
                SiteContractFile.objects.filter(pk__in=del_ids, site_contract=instance).delete()

            # 5. 단일 파일 삭제 하위 호환성 (delFile, del_file)
            del_file = data.get('delFile', None) or data.get('del_file', None)
            if del_file and str(del_file).isdigit() and int(del_file) not in del_ids:
                SiteContractFile.objects.filter(pk=int(del_file), site_contract=instance).delete()

        return instance
