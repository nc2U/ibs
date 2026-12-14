from chat.models import ChatMessage


def has_room_access(room, user):
    """
    대화방 접근 권한 및 사생활 격리(Privacy Isolation) 통합 검증:
    - 공용 채널(channel): 워크스페이스가 사용중('1')이고 공용 채널이 활성화된 상태에서
      슈퍼유저이거나 소속 워크스페이스 멤버인 경우 허용
    - 나와의 채팅(self): 생성자 본인(또는 참여 멤버)만 허용
    - 1:1 DM(direct) 및 비공개 그룹방(group): 슈퍼유저라도 실제 참여 멤버(members)만 허용
    """
    if not room or not user or not user.is_authenticated:
        return False

    if room.room_type == 'channel':
        if not room.project or room.project.status != '1' or not room.project.chat_channel_enabled:
            return False
        if user.is_superuser:
            return True
        my_project_ids = list(user.member_project_ids()) if hasattr(user, 'member_project_ids') else []
        return room.project_id in my_project_ids

    if room.room_type == 'self':
        return room.created_by_id == user.pk or room.members.filter(pk=user.pk).exists()

    return room.members.filter(pk=user.pk).exists()


def _get_user_display_and_avatar(user):
    if not user:
        return '시스템', None
    try:
        profile = user.profile
        name = profile.name or user.username
        avatar = profile.image.url if profile.image else None
        return name, avatar
    except Exception:
        return user.username, None


def build_reply_to_detail(reply_to, room_id):
    """답장 대상 메시지 요약 딕셔너리 생성 (동일 대화방 소속만 허용)"""
    if not reply_to or reply_to.room_id != room_id:
        return None
    if reply_to.sender:
        sender_name, _ = _get_user_display_and_avatar(reply_to.sender)
    else:
        sender_name = '알 수 없음'

    if reply_to.is_deleted:
        content = '삭제된 메시지입니다.'
    elif reply_to.content:
        content = reply_to.content[:60]
    elif reply_to.file_name:
        content = f'[파일] {reply_to.file_name}'
    else:
        content = '[첨부]'

    return {
        'id': reply_to.id,
        'sender_name': sender_name,
        'content': content,
        'message_type': reply_to.message_type,
    }


def calculate_initial_unread_count(room, sender_pk):
    """새 메시지 생성 직후 안 읽은 인원수 산출 (발신자 본인 제외)"""
    if room.room_type == 'self':
        return 0
    if room.room_type == 'channel' and room.project:
        all_mems = room.project.all_members()
        return len({m['user']['pk'] for m in all_mems if m['user']['pk'] != sender_pk})
    if not sender_pk:
        return room.memberships.count()
    return max(0, room.memberships.exclude(user_id=sender_pk).count())


def build_chat_message_payload(msg: ChatMessage, unread_cnt: int, reply_to_detail=None):
    """WebSocket 브로드캐스팅용 ChatMessage 직렬화 딕셔너리 생성"""
    sender = msg.sender
    sender_name, sender_avatar = _get_user_display_and_avatar(sender)
    if reply_to_detail is None and msg.reply_to_id:
        reply_to_detail = build_reply_to_detail(msg.reply_to, msg.room_id)

    return {
        'id': msg.id,
        'room_id': msg.room_id,
        'sender': {
            'pk': sender.pk if sender else None,
            'username': sender.username if sender else '시스템',
            'name': sender_name,
            'avatar': sender_avatar,
        },
        'message_type': msg.message_type,
        'content': msg.content,
        'file': msg.file.url if msg.file else None,
        'file_name': msg.file_name,
        'file_size': msg.file_size,
        'ref_id': msg.ref_id,
        'ref_title': msg.ref_title,
        'ref_sub': msg.ref_sub,
        'reply_to': msg.reply_to_id,
        'reply_to_detail': reply_to_detail,
        'is_deleted': False,
        'unread_count': unread_cnt,
        'created': msg.created.isoformat(),
    }
