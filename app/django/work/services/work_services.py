import html
import logging

from django.db import transaction
from django.utils.html import strip_tags
from rest_framework.exceptions import PermissionDenied

from work.models.issue import Issue
from work.models.logging import ActivityLogEntry, IssueLogEntry
from work.tasks import send_issue_mail_task, send_meeting_mail_task

logger = logging.getLogger(__name__)


class MeetingService:
    @staticmethod
    def notify_meeting_changes(instance, created, user, old_is_confirmed=None):
        """회의 생성 및 확정 상태 변경 알림"""
        if created:
            MeetingService.send_meeting_mail(instance, user, "create")
        elif old_is_confirmed is False and instance.is_confirmed is True:
            MeetingService.send_meeting_mail(instance, user, "confirm")

    @staticmethod
    def send_meeting_mail(instance, user, mail_type):
        """회의 관련 메일 발송 유틸리티 (Celery 비동기 호출, PK 즉시 캡처)"""
        instance_pk = getattr(instance, 'pk', None)
        user_pk = getattr(user, 'pk', None)
        if not instance_pk or not user_pk:
            return
        transaction.on_commit(lambda: send_meeting_mail_task.delay(instance_pk, user_pk, mail_type))


class IssueService:
    @staticmethod
    def track_changes(instance):
        """이슈 저장 전 변경사항 추적"""
        fields_to_track = [
            'project', 'tracker', 'status', 'priority', 'subject',
            'description', 'category', 'fixed_version', 'assigned_to',
            'parent', 'is_private', 'expected_duration',
            'start_date', 'due_date', 'done_ratio', 'closed'
        ]
        for field in fields_to_track:
            old_attr = f'old_{field}'
            if hasattr(instance, old_attr):
                delattr(instance, old_attr)

        if instance.pk:
            try:
                old_instance = Issue.objects.get(pk=instance.pk)
                for field in fields_to_track:
                    old_val = getattr(old_instance, field)
                    new_val = getattr(instance, field)
                    if old_val != new_val:
                        setattr(instance, f'old_{field}', old_val)
            except Issue.DoesNotExist:
                pass
            except Exception:
                logger.warning('IssueService.track_changes failed (issue_pk=%s)', instance.pk, exc_info=True)

    @staticmethod
    @transaction.atomic
    def log_and_notify(instance, created, user):
        """이슈 변경 로그 기록 및 메일 알림 (원자적 실행으로 SequentialIntegerField 락 보장)"""
        action = "Created" if created else "Updated"
        status_log = ""
        details = f"**업무** - *{instance}(#{instance.id})*업무가 *{action}* 되었습니다." if created else ""
        diff = ""
        parent_add_details = ""
        parent_remove_details = ""

        tracked_fields = {
            'project': '프로젝트', 'tracker': '유형', 'status': '상태',
            'priority': '우선순위', 'subject': '제목', 'description': '설명',
            'category': '범주', 'fixed_version': '목표 단계', 'assigned_to': '담당자',
            'parent': '상위 업무', 'is_private': '비공개 설정',
            'expected_duration': '예상 처리기간', 'start_date': '시작 일자',
            'due_date': '완료일', 'done_ratio': '진척도', 'closed': '해당 업무'
        }

        for field, label in tracked_fields.items():
            old_attr = f'old_{field}'
            if hasattr(instance, old_attr):
                old_val = getattr(instance, old_attr)
                new_val = getattr(instance, field)

                if field == 'status':
                    status_log = instance.status.name

                if field == 'description':
                    details += f"|- **{label}**이 변경되었습니다."
                    diff += f"**변경전 :**\n{old_val}\n---\n**변경후 :**\n{new_val}"
                elif field == 'expected_duration':
                    old_display = (
                        next(
                            (c[1] for c in instance._meta.get_field('expected_duration').choices if c[0] == old_val),
                            old_val,
                        )
                        if old_val else None
                    )
                    new_display = instance.get_expected_duration_display() if new_val else '없음'
                    desc = f" *{old_display}*에서 " if old_display else ""
                    act = "변경" if old_display else ("해제" if not new_val else "지정")
                    details += f"|- **{label}**가 {desc}*{new_display}*(으)로 {act}되었습니다."
                elif field == 'parent':
                    desc = f" *{old_val}*에서 " if old_val else ""
                    if instance.parent:
                        act = "변경" if old_val else "지정"
                        details += f"|- **{label}**가 {desc}#{instance.parent.pk} *{instance.parent}*(으)로 {act}되었습니다."
                        parent_add_details = f"|- **하위 업무**에 #{instance.pk} *{instance}*이(가) 추가되었습니다."
                    else:
                        details += f"|- **{label}**가 {desc} 해제되었습니다."
                    if old_val:
                        parent_remove_details = f"|- **하위 업무**에서 #{instance.pk} *{instance}*이(가) 제외되었습니다."
                elif field == 'closed':
                    if instance.closed:
                        details += f"|- **{label}**가 *{instance.closed.strftime('%Y-%m-%d %H:%M')}*에 종료되었습니다."
                    else:
                        details += f"|- **{label}**가 재오픈되었습니다."
                else:
                    old_str = str(old_val).replace('|-', '| -') if old_val is not None else ''
                    new_str = str(new_val).replace('|-', '| -') if new_val is not None else ''
                    if new_val is None or new_val == '':
                        desc = f" *{old_str}*에서 " if old_val is not None and old_val != '' else ""
                        details += f"|- **{label}**가 {desc}해제되었습니다."
                    else:
                        desc = f" *{old_str}*에서 " if old_val is not None and old_val != '' else ""
                        act = "변경" if (old_val is not None and old_val != '') else "지정"
                        details += f"|- **{label}**가 {desc}*{new_str}*(으)로 {act}되었습니다."

        if created:
            tracker_name = str(instance.tracker) if instance.tracker else ''
            status_name = instance.status.name if instance.status else ''
            title = f"[{tracker_name}] #{instance.pk} ({status_name}) {instance.subject}"[:250]
            clean_summary = ' '.join(html.unescape(strip_tags(instance.description or '')).split())
            ActivityLogEntry.objects.create(
                sort='1', project=instance.project, target_id=instance.pk,
                title=title, summary=clean_summary[:150], creator=user
            )
            IssueService.send_issue_mail(instance, user, "create")
        else:
            watchers = set(instance.watchers.all())
            old_assigned_to = getattr(instance, "old_assigned_to", None)

            if old_assigned_to and old_assigned_to not in {instance.creator, user} and old_assigned_to in watchers:
                instance.watchers.remove(old_assigned_to)

            users_to_add = []
            if instance.creator and instance.creator not in watchers:
                creator_profile = getattr(instance.creator, 'profile', None)
                if getattr(creator_profile, 'auto_watch_created', True) if creator_profile else True:
                    users_to_add.append(instance.creator)

            if instance.assigned_to and instance.assigned_to not in watchers:
                assignee_profile = getattr(instance.assigned_to, 'profile', None)
                if getattr(assignee_profile, 'auto_watch_assigned', True) if assignee_profile else True:
                    users_to_add.append(instance.assigned_to)

            if user and user != instance.assigned_to and user not in watchers and user not in users_to_add:
                if user == instance.creator:
                    creator_profile = getattr(user, 'profile', None)
                    if getattr(creator_profile, 'auto_watch_created', True) if creator_profile else True:
                        users_to_add.append(user)
                else:
                    users_to_add.append(user)

            if users_to_add:
                instance.watchers.add(*users_to_add)

            if details:
                IssueLogEntry.objects.create(issue=instance, action=action, details=details, diff=diff, creator=user)
                # 보안: 자식 업무의 description diff는 부모 업무 로그에 절대 복사하지 않음 (diff='')
                if hasattr(instance, 'old_parent'):
                    old_parent = getattr(instance, 'old_parent', None)
                    if parent_add_details and instance.parent:
                        IssueLogEntry.objects.create(
                            issue=instance.parent, action=action,
                            details=parent_add_details, diff='', creator=user,
                        )
                    if parent_remove_details and old_parent and old_parent != instance.parent:
                        IssueLogEntry.objects.create(
                            issue=old_parent, action=action,
                            details=parent_remove_details, diff='', creator=user,
                        )

                if hasattr(instance, 'old_status'):
                    tracker_name = str(instance.tracker) if instance.tracker else ''
                    title = f"[{tracker_name}] #{instance.pk} ({status_log}) {instance.subject}"[:250]
                    clean_summary = ' '.join(html.unescape(strip_tags(instance.description or '')).split())
                    ActivityLogEntry.objects.create(
                        sort='1', project=instance.project, target_id=instance.pk,
                        title=title, summary=clean_summary[:150], status_log=status_log, creator=user
                    )
                    IssueService.send_issue_mail(instance, user, "progress", instance.old_status.name)

                if hasattr(instance, 'old_assigned_to'):
                    old_name = instance.old_assigned_to.username if instance.old_assigned_to else None
                    IssueService.send_issue_mail(instance, user, "reassign", None, old_name)

        for field in tracked_fields:
            old_attr = f'old_{field}'
            if hasattr(instance, old_attr):
                delattr(instance, old_attr)

    @staticmethod
    def send_issue_mail(instance, user, mail_type, old_status_name=None, old_assigned_to=None):
        """이슈 관련 메일 발송 유틸리티 (Celery 비동기 호출, PK 즉시 캡처)"""
        instance_pk = getattr(instance, 'pk', None)
        user_pk = getattr(user, 'pk', None)
        if not instance_pk or not user_pk:
            return
        transaction.on_commit(
            lambda: send_issue_mail_task.delay(instance_pk, user_pk, mail_type, old_status_name, old_assigned_to)
        )


class PermissionService:
    @staticmethod
    def check_module_permission(user, project):
        """모듈 수정 권한을 중앙에서 검증 (닫힘/잠금 워크스페이스는 슈퍼유저 포함 수정 차단)"""
        if not user or not user.is_authenticated:
            raise PermissionDenied("로그인이 필요합니다.")
        if getattr(project, 'status', None) in ('2', '9'):
            raise PermissionDenied("닫힘 또는 잠금보관 상태의 워크스페이스 모듈은 수정할 수 없습니다.")
        if user.is_superuser or getattr(user, 'work_manager', False):
            return
        perms = project.get_user_permissions(user)
        if 'project.module' not in perms:
            raise PermissionDenied("모듈을 수정할 권한이 없습니다.")
