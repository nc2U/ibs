import logging

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils.html import strip_tags

from _utils.push_service import send_push_notification
from work.models.issue import Issue
from work.models.meeting import Meeting

logger = logging.getLogger(__name__)
User = get_user_model()


def _can_user_receive_private_issue(user, issue: Issue) -> bool:
    """비공개 업무 알림 수신 가능 여부 검증"""
    if not user or not user.is_active:
        return False
    if user.is_superuser or getattr(user, 'work_manager', False):
        return True
    if user.pk in (issue.creator_id, issue.assigned_to_id):
        return True
    project = issue.project
    if not project or project.status == '9':
        return False
    role_attrs = project.get_user_role_attributes(user)
    if role_attrs.get('issue_visible') == 'ALL':
        return True
    user_perms = project.get_user_permissions(user)
    return 'issue.private' in user_perms


@shared_task(bind=True, max_retries=3, default_retry_delay=10)
def send_meeting_mail_task(self, meeting_pk, user_pk, mail_type):
    """Celery task to send meeting-related emails & push notifications asynchronously"""
    try:
        try:
            instance = Meeting.objects.select_related('project', 'creator__profile').get(pk=meeting_pk)
            user = User.objects.get(pk=user_pk)
        except (Meeting.DoesNotExist, User.DoesNotExist):
            return

        if instance.project and instance.project.status == '9':
            return

        creator = instance.creator
        attendees = list(instance.attendees.select_related('profile').filter(is_active=True))
        candidate_users = [u for u in ({creator} | set(attendees)) if u and u.is_active]

        recipients = []
        recipient_user_ids = set()
        for u in candidate_users:
            profile = getattr(u, 'profile', None)
            should_notify = (
                (profile is None or getattr(profile, 'meeting_created_notification', True))
                if mail_type == "create"
                else (profile is None or getattr(profile, 'meeting_confirmed_notification', True))
                if mail_type == "confirm"
                else False
            )
            if should_notify:
                if u.email:
                    recipients.append(u.email)
                recipient_user_ids.add(u.pk)

        addresses = list(dict.fromkeys(recipients))

        if mail_type == "create":
            subject = f'『 {instance.project} 』 - 새 회의록 :: "{instance.title}"'
            template = 'mail/meeting_create.html'
            push_title = f'[회의 등록] {instance.project}'
            push_body = f'새 회의록이 등록되었습니다: "{instance.title}"'
        elif mail_type == "confirm":
            subject = f'『 {instance.project} 』 - 회의 확정 :: "{instance.title}"'
            template = 'mail/meeting_confirm.html'
            push_title = f'[회의 확정] {instance.project}'
            push_body = f'회의록이 확정되었습니다: "{instance.title}"'
        else:
            return

        context = {
            'instance': instance,
            'settings': settings,
            'user': user,
        }
        html_message = render_to_string(template, context)
        plain_message = strip_tags(html_message)

        if addresses:
            send_mail(
                subject=subject,
                message=plain_message,
                html_message=html_message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=addresses,
            )

        recipient_user_ids.discard(user.pk)
        if recipient_user_ids:
            send_push_notification(
                user_ids=list(recipient_user_ids),
                title=push_title,
                body=push_body,
                category='meeting',
                target_type='meeting',
                target_id=str(instance.pk),
                extra_data={'meeting_id': str(instance.pk), 'project_id': str(instance.project_id)},
            )
    except Exception as e:
        logger.error('send_meeting_mail_task failed (meeting=%s, type=%s): %s', meeting_pk, mail_type, e, exc_info=True)
        raise self.retry(exc=e)


@shared_task(bind=True, max_retries=3, default_retry_delay=10)
def send_issue_mail_task(self, issue_pk, user_pk, mail_type, old_status_name=None, old_assigned_to=None):
    """Celery task to send issue-related emails & push notifications asynchronously"""
    try:
        try:
            instance = Issue.objects.select_related('project', 'tracker', 'status', 'assigned_to__profile').get(pk=issue_pk)
            user = User.objects.select_related('profile').get(pk=user_pk)
        except (Issue.DoesNotExist, User.DoesNotExist):
            return

        if instance.project and instance.project.status == '9':
            return

        watchers = list(instance.watchers.select_related('profile').filter(is_active=True))
        if instance.is_private:
            watchers = [w for w in watchers if _can_user_receive_private_issue(w, instance)]

        recipient_user_ids = set()
        raw_addresses = []

        if mail_type == "create":
            creator_profile = getattr(user, 'profile', None)
            if user.is_active and (getattr(creator_profile, 'auto_watch_created', True) if creator_profile else True):
                if user.email:
                    raw_addresses.append(user.email)
                recipient_user_ids.add(user.pk)
            if instance.assigned_to and instance.assigned_to.is_active:
                assignee = instance.assigned_to
                assignee_profile = getattr(assignee, 'profile', None)
                if getattr(assignee_profile, 'auto_watch_assigned', True) if assignee_profile else True:
                    if assignee.email:
                        raw_addresses.append(assignee.email)
                    recipient_user_ids.add(assignee.pk)
            subject = (
                f'『 {instance.project} 』 - 새 업무 :: [#{instance.pk}] "{instance.subject}"이(가) 할당되었습니다.'
                if instance.assigned_to
                else f'『 {instance.project} 』 - 새 업무 :: [#{instance.pk}] "{instance.subject}"이(가) 생성되었습니다.'
            )
            template = 'mail/issue_create.html'
            push_title = f'[업무 할당] {instance.project}' if instance.assigned_to else f'[새 업무] {instance.project}'
            push_body = f'[#{instance.pk}] {instance.subject}'
        elif mail_type == "progress":
            raw_addresses = [w.email for w in watchers if w.email]
            recipient_user_ids = {w.pk for w in watchers}
            subject = f'『 {instance.project} 』 - 업무 :: [#{instance.pk}] "{instance.subject}"의 상태가 {instance.status}(으)로 변경되었습니다.'
            template = 'mail/issue_progress.html'
            push_title = f'[업무 진행] {instance.project}'
            push_body = f'[#{instance.pk}] 상태가 "{instance.status}"(으)로 변경되었습니다.'
        elif mail_type == "reassign":
            raw_addresses = [w.email for w in watchers if w.email]
            recipient_user_ids = {w.pk for w in watchers}
            subject = f'『 {instance.project} 』 - 업무 :: [#{instance.pk}] "{instance.subject}"의 담당자가 변경되었습니다.'
            template = 'mail/issue_reassign.html'
            push_title = f'[담당자 변경] {instance.project}'
            push_body = f'[#{instance.pk}] 담당자가 "{instance.assigned_to or "미배정"}"(으)로 변경되었습니다.'
        else:
            return

        addresses = list(dict.fromkeys(raw_addresses))

        context = {
            'instance': instance,
            'settings': settings,
            'user': user,
            'old_status_name': old_status_name,
            'old_assigned_to': old_assigned_to,
            'watchers': watchers if mail_type != "create" else None,
        }
        html_message = render_to_string(template, context)
        plain_message = strip_tags(html_message)

        if addresses:
            send_mail(
                subject=subject,
                message=plain_message,
                html_message=html_message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=addresses,
            )

        recipient_user_ids.discard(user.pk)
        if recipient_user_ids:
            send_push_notification(
                user_ids=list(recipient_user_ids),
                title=push_title,
                body=push_body,
                category='work',
                target_type='issue',
                target_id=str(instance.pk),
                extra_data={'issue_id': str(instance.pk), 'project_id': str(instance.project_id)},
            )
    except Exception as e:
        logger.error('send_issue_mail_task failed (issue=%s, type=%s): %s', issue_pk, mail_type, e, exc_info=True)
        raise self.retry(exc=e)


@shared_task
def send_news_push_task(news_pk):
    """공지사항 등록 시 워크스페이스 멤버(또는 공개 워크스페이스 전체 사용자)에게 실시간 모바일 푸시 발송"""
    from work.models.inform import News
    from work.models.project import Member
    try:
        try:
            instance = News.objects.select_related('project', 'author').get(pk=news_pk)
        except News.DoesNotExist:
            return
        project = instance.project

        # 잠금보관('9') 워크스페이스는 푸시 발송 차단
        if project.status == '9':
            return

        if getattr(project, 'is_public', False):
            # 공개 워크스페이스 공지 ➔ 전체 활성 사용자 대상 (비공개 본사 type='1'는 멤버 한정)
            recipient_ids = set(User.objects.filter(is_active=True).values_list('id', flat=True))
        else:
            # 멤버 상속 체인 포함 수신자 수집
            project_ids = [project.pk]
            curr = project
            while curr.is_inherit_members and curr.parent:
                if curr.parent.pk in project_ids:
                    break
                project_ids.append(curr.parent.pk)
                curr = curr.parent
            recipient_ids = set(
                Member.objects.filter(
                    project_id__in=project_ids,
                    user__is_active=True,
                ).values_list('user_id', flat=True)
            )

        recipient_ids.discard(instance.author_id)
        if not recipient_ids:
            return

        tag = '긴급 공지' if instance.is_important else '공지'
        push_title = f'[{tag}] {project.name}'
        push_body = instance.title

        send_push_notification(
            user_ids=list(recipient_ids),
            title=push_title,
            body=push_body,
            category='notice',
            target_type='news',
            target_id=str(instance.pk),
            extra_data={
                'news_id': str(instance.pk),
                'project_id': str(project.id),
                'is_important': str(instance.is_important),
            },
        )
    except Exception as e:
        logger.error('send_news_push_task failed (news=%s): %s', news_pk, e, exc_info=True)
