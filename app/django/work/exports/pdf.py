from django.core.exceptions import PermissionDenied
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404

from _pdf.mixins import PdfExportMixin, PdfUtilsMixin
from apiV1.views.work.issue import build_issue_queryset
from work.models.meeting import Meeting


class PdfExportMeeting(PdfExportMixin, PdfUtilsMixin):
    """회의록 PDF 내보내기 뷰 (비공개 업무 RLS 및 워크스페이스 멤버십 엄격 검증)"""

    def get(self, request, pk):
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            raise PermissionDenied("로그인이 필요합니다.")

        visible_issues_qs = build_issue_queryset(user).select_related('status', 'assigned_to')

        # 회의록 데이터 조회 (잠금보관 워크스페이스 제외 + 비공개 연계 업무 필터링)
        meeting = get_object_or_404(
            Meeting.objects.exclude(project__status='9').select_related(
                'project', 'project__company', 'project__module', 'category', 'creator'
            ).prefetch_related(
                'attendees',
                Prefetch('issues', queryset=visible_issues_qs),
            ),
            pk=pk
        )

        # 권한 및 행 단위 보안(RLS) 검증
        if not (user.is_superuser or getattr(user, 'work_manager', False)):
            project = meeting.project
            if hasattr(project, 'module') and not getattr(project.module, 'meeting', True):
                raise PermissionDenied("해당 워크스페이스에서 회의 모듈이 비활성화되어 있습니다.")

            if not project.is_public:
                user_perms = project.get_user_permissions(user)
                if 'meeting.read' not in user_perms:
                    raise PermissionDenied("이 회의록을 열람할 권한이 없습니다.")

        # 기본 컨텍스트 및 데이터 구성
        context = self.get_base_context(
            meeting=meeting,
            company=meeting.project.company if meeting.project else None
        )

        filename = f"{meeting.title}"
        return self.create_pdf_response('pdf/meeting.html', context, filename)
