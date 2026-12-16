from django.contrib import admin
from import_export.admin import ImportExportMixin

from apiV1.permissions._utils import (
    get_company_ids_with_permission,
    get_issue_project_ids_with_permission,
    build_accessible_document_queryset,
)
from company.models import Company
from work.models.project import IssueProject
from .models import (
    Category, LawsuitCase, Document, Link, File, Image,
    LetterSequence, OfficialLetter, OfficialLetterAttachment,
    InboundSequence, InboundLetter, InboundLetterAttachment
)


def _is_admin_user(user):
    return bool(user and user.is_superuser)


@admin.register(Category)
class CategoryAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'doc_type', 'color', 'name', 'parent', 'order', 'active', 'default')
    list_display_links = ('name',)
    list_select_related = ('parent',)
    list_editable = ('doc_type', 'color', 'parent', 'order', 'active', 'default')
    search_fields = ('name',)
    list_filter = ('doc_type',)


class LinkInline(admin.TabularInline):
    model = Link
    extra = 1


class FileInline(admin.TabularInline):
    model = File
    extra = 1


class ImageInline(admin.TabularInline):
    model = Image
    extra = 1


@admin.register(Document)
class DocumentAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'doc_type', 'issue_project', 'category', 'title', 'execution_date')
    list_display_links = ('title',)
    list_select_related = ('issue_project', 'category')
    list_editable = ('doc_type', 'issue_project', 'category', 'execution_date')
    search_fields = ('title', 'description')
    list_filter = ('doc_type', 'issue_project__company', 'issue_project__project', 'issue_project', 'category')
    inlines = (LinkInline, FileInline, ImageInline)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('issue_project', 'category')
        if _is_admin_user(request.user):
            return qs
        return build_accessible_document_queryset(request.user, qs)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'issue_project' and not _is_admin_user(request.user):
            project_ids = get_issue_project_ids_with_permission(request.user, 'docs.update')
            kwargs['queryset'] = IssueProject.objects.filter(pk__in=project_ids)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(LawsuitCase)
class LawsuitCaseAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'issue_project', 'sort', 'level', '__str__', 'plaintiff', 'defendant', 'case_start_date')
    list_display_links = ('__str__',)
    list_select_related = ('issue_project', 'related_case', 'creator')
    list_editable = ('issue_project', 'sort', 'level', 'case_start_date',)
    list_filter = ('issue_project', 'sort', 'level')
    search_fields = ('case_number', 'case_name', 'plaintiff', 'defendant')

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related(
            'issue_project', 'related_case', 'creator'
        ).exclude(issue_project__status='9')
        if _is_admin_user(request.user):
            return qs
        project_ids = get_issue_project_ids_with_permission(request.user, 'docs.read')
        return qs.filter(issue_project_id__in=project_ids)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if not _is_admin_user(request.user):
            if db_field.name == 'issue_project':
                kwargs['queryset'] = IssueProject.objects.filter(
                    pk__in=get_issue_project_ids_with_permission(request.user, 'docs.update')
                )
            elif db_field.name == 'related_case':
                kwargs['queryset'] = LawsuitCase.objects.filter(
                    issue_project_id__in=get_issue_project_ids_with_permission(request.user, 'docs.read')
                )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(LetterSequence)
class LetterSequenceAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'company', 'year', 'last_sequence')
    list_display_links = ('company',)
    list_select_related = ('company',)
    list_filter = ('company', 'year')
    search_fields = ('company__name',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('company')
        if _is_admin_user(request.user):
            return qs
        company_ids = get_company_ids_with_permission(request.user, 'docs.read')
        return qs.filter(company_id__in=company_ids)

    def has_delete_permission(self, request, obj=None):
        return _is_admin_user(request.user)

    def get_readonly_fields(self, request, obj=None):
        if not _is_admin_user(request.user):
            return ('company', 'year', 'last_sequence')
        return super().get_readonly_fields(request, obj=obj)


class OfficialLetterAttachmentInline(admin.TabularInline):
    model = OfficialLetterAttachment
    extra = 1


@admin.register(OfficialLetter)
class OfficialLetterAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'document_number', 'company', 'title', 'recipient_name', 'issue_date', 'creator')
    list_display_links = ('document_number', 'title')
    list_select_related = ('company', 'creator')
    list_filter = ('company', 'issue_date', 'creator')
    search_fields = ('document_number', 'title', 'recipient_name', 'drafter_name', 'content')
    readonly_fields = ('document_number', 'created', 'updated')
    date_hierarchy = 'issue_date'
    inlines = (OfficialLetterAttachmentInline,)
    fieldsets = (
        ('기본 정보', {
            'fields': ('company', 'document_number', 'title', 'issue_date')
        }),
        ('수신처 정보', {
            'fields': ('recipient_name', 'recipient_address', 'recipient_contact', 'recipient_reference')
        }),
        ('기안/담당자 정보', {
            'fields': ('drafter_name', 'drafter_position')
        }),
        ('내용', {
            'fields': ('content',)
        }),
        ('PDF', {
            'fields': ('pdf_file',)
        }),
        ('메타데이터', {
            'fields': ('creator', 'updator', 'created', 'updated'),
            'classes': ('collapse',)
        }),
    )

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('company', 'creator')
        if _is_admin_user(request.user):
            return qs
        company_ids = get_company_ids_with_permission(request.user, 'docs.read')
        return qs.filter(company_id__in=company_ids)

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj=obj):
            return False
        if obj is not None:
            if obj.dispatched_at is not None or obj.approval_status == 'pending':
                return False
            if obj.approval_status == 'approved' and not _is_admin_user(request.user):
                return False
        return True

    def delete_queryset(self, request, queryset):
        queryset = queryset.exclude(dispatched_at__isnull=False).exclude(approval_status='pending')
        if not _is_admin_user(request.user):
            queryset = queryset.exclude(approval_status='approved')
        super().delete_queryset(request, queryset)

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj=obj))
        if obj is not None and 'company' not in ro:
            ro.append('company')
        if not _is_admin_user(request.user):
            for field in ('approval_status', 'approval_document', 'dispatched_at'):
                if field not in ro:
                    ro.append(field)
        return tuple(ro)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'company' and not _is_admin_user(request.user):
            kwargs['queryset'] = Company.objects.filter(
                pk__in=get_company_ids_with_permission(request.user, 'docs.update')
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(InboundSequence)
class InboundSequenceAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'company', 'year', 'last_sequence')
    list_display_links = ('company',)
    list_select_related = ('company',)
    list_filter = ('company', 'year')
    search_fields = ('company__name',)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('company')
        if _is_admin_user(request.user):
            return qs
        company_ids = get_company_ids_with_permission(request.user, 'docs.read')
        return qs.filter(company_id__in=company_ids)

    def has_delete_permission(self, request, obj=None):
        return _is_admin_user(request.user)

    def get_readonly_fields(self, request, obj=None):
        if not _is_admin_user(request.user):
            return ('company', 'year', 'last_sequence')
        return super().get_readonly_fields(request, obj=obj)


class InboundLetterAttachmentInline(admin.TabularInline):
    model = InboundLetterAttachment
    extra = 1


@admin.register(InboundLetter)
class InboundLetterAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'receipt_number', 'document_number', 'company', 'sender_name', 'title', 'received_date', 'reply_due_date', 'status')
    list_display_links = ('receipt_number', 'title')
    list_select_related = ('company', 'recipient_dept', 'recipient_manager')
    list_filter = ('company', 'status', 'received_date', 'recipient_dept')
    search_fields = ('receipt_number', 'document_number', 'sender_name', 'title', 'content')
    readonly_fields = ('receipt_number', 'created', 'updated')
    date_hierarchy = 'received_date'
    inlines = (InboundLetterAttachmentInline,)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related('company', 'recipient_dept', 'recipient_manager')
        if _is_admin_user(request.user):
            return qs
        company_ids = get_company_ids_with_permission(request.user, 'docs.read')
        return qs.filter(company_id__in=company_ids)

    def has_delete_permission(self, request, obj=None):
        if not super().has_delete_permission(request, obj=obj):
            return False
        if obj is not None:
            if obj.status == 'closed':
                return False
            if obj.approval_document and obj.approval_document.status == 'pending':
                return False
            if obj.approval_document and obj.approval_document.status == 'approved' and not _is_admin_user(request.user):
                return False
        return True

    def delete_queryset(self, request, queryset):
        queryset = queryset.exclude(status='closed').exclude(approval_document__status='pending')
        if not _is_admin_user(request.user):
            queryset = queryset.exclude(approval_document__status='approved')
        super().delete_queryset(request, queryset)

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj=obj))
        if obj is not None:
            for field in ('company', 'approval_document'):
                if field not in ro:
                    ro.append(field)
        return tuple(ro)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'company' and not _is_admin_user(request.user):
            kwargs['queryset'] = Company.objects.filter(
                pk__in=get_company_ids_with_permission(request.user, 'docs.update')
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)
