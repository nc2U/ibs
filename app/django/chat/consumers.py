import json
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.contrib.auth.models import AnonymousUser
from django.db import transaction

from chat.models import ChatRoom, ChatRoomMember, ChatMessage
from chat.services import (
    has_room_access,
    build_reply_to_detail,
    calculate_initial_unread_count,
    build_chat_message_payload,
)


class ChatConsumer(AsyncWebsocketConsumer):
    """
    실시간 대화방 WebSocket Consumer
    - 연결: /ws/chat/<room_id>/
    - 이벤트:
      1. chat.message (새 메시지 전송 및 실시간 수신)
      2. typing (상대방 입력 중 알림)
      3. read (메시지 읽음 위치 갱신 동기화)
    """
    ALLOWED_USER_MESSAGE_TYPES = {'text', 'image', 'file', 'issue', 'meeting', 'approval'}

    async def connect(self):
        self.room_id = self.scope['url_route']['kwargs']['room_id']
        self.room_group_name = f'chat_room_{self.room_id}'
        self.user = self.scope.get('user', AnonymousUser())

        # 인증되지 않은 사용자는 연결 거부
        if not self.user.is_authenticated:
            await self.close(code=4001)
            return

        # 방 접근 권한 검증
        can_access = await self.check_room_access(self.room_id, self.user)
        if not can_access:
            await self.close(code=4003)
            return

        # 채널 레이어 그룹 참가
        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )
        subprotocol = self.scope.get('selected_subprotocol')
        if subprotocol:
            await self.accept(subprotocol=subprotocol)
        else:
            await self.accept()

    async def disconnect(self, close_code):
        if hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(
                self.room_group_name,
                self.channel_name
            )

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return

        try:
            data = json.loads(text_data)
        except Exception:
            return

        event_type = data.get('type', 'chat_message')

        if event_type == 'chat_message':
            content = str(data.get('content') or '').strip()
            raw_message_type = str(data.get('message_type') or 'text').strip()
            if raw_message_type not in self.ALLOWED_USER_MESSAGE_TYPES:
                await self.send(text_data=json.dumps({
                    'type': 'error',
                    'message': '허용되지 않는 메시지 유형입니다.',
                }))
                return
            message_type = raw_message_type
            raw_ref_id = data.get('ref_id')
            try:
                ref_id = int(raw_ref_id) if raw_ref_id not in (None, '') else None
                if ref_id is not None and ref_id <= 0:
                    ref_id = None
            except (ValueError, TypeError):
                ref_id = None

            ref_title = str(data.get('ref_title') or '')[:255]
            ref_sub = str(data.get('ref_sub') or '')[:100]

            raw_reply_to = data.get('reply_to_id') or data.get('reply_to')
            try:
                reply_to_id = int(raw_reply_to) if raw_reply_to not in (None, '') else None
                if reply_to_id is not None and reply_to_id <= 0:
                    reply_to_id = None
            except (ValueError, TypeError):
                reply_to_id = None

            if not content and not ref_id and not ref_title:
                return

            # DB에 메시지 저장
            try:
                msg = await self.save_message(
                    room_id=self.room_id,
                    user=self.user,
                    content=content,
                    message_type=message_type,
                    ref_id=ref_id,
                    ref_title=ref_title,
                    ref_sub=ref_sub,
                    reply_to_id=reply_to_id,
                )
            except PermissionError as e:
                await self.send(text_data=json.dumps({
                    'type': 'error',
                    'message': str(e),
                }))
                return
            except Exception:
                await self.send(text_data=json.dumps({
                    'type': 'error',
                    'message': '메시지 저장 중 오류가 발생했습니다.',
                }))
                return

            # 같은 대화방 모든 접속자에게 브로드캐스팅
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_message',
                    'message': msg,
                }
            )

        elif event_type == 'typing':
            # 상대방 입력 중 브로드캐스팅
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_typing',
                    'user_id': self.user.pk,
                    'username': self.user.username,
                    'is_typing': bool(data.get('is_typing', True)),
                }
            )

        elif event_type == 'read':
            last_message_id = data.get('last_message_id', 0)
            if last_message_id:
                updated_id = await self.update_last_read(self.room_id, self.user, last_message_id)
                if updated_id:
                    await self.channel_layer.group_send(
                        self.room_group_name,
                        {
                            'type': 'broadcast_read',
                            'user_id': self.user.pk,
                            'last_message_id': updated_id,
                        }
                    )

    # ── Channel Layer Handler ──────────────────────────────────────────

    async def broadcast_message(self, event):
        await self.send(text_data=json.dumps({
            'type': 'chat_message',
            'data': event['message'],
        }))

    async def broadcast_typing(self, event):
        # 자신이 보낸 타이핑 이벤트는 제외
        if event['user_id'] != self.user.pk:
            await self.send(text_data=json.dumps({
                'type': 'typing',
                'user_id': event['user_id'],
                'username': event['username'],
                'is_typing': event['is_typing'],
            }))

    async def broadcast_read(self, event):
        await self.send(text_data=json.dumps({
            'type': 'read',
            'user_id': event['user_id'],
            'last_message_id': event['last_message_id'],
        }))

    async def broadcast_delete_message(self, event):
        await self.send(text_data=json.dumps({
            'type': 'delete_message',
            'message_id': event['message_id'],
            'room_id': event['room_id'],
            'is_soft': event.get('is_soft', False),
            'content': '삭제된 메시지입니다.' if event.get('is_soft') else '',
        }))

    # ── Database Sync Helpers ─────────────────────────────────────────

    def _has_room_access_sync(self, room, user):
        return has_room_access(room, user)

    @database_sync_to_async
    def check_room_access(self, room_id, user):
        try:
            room_id_int = int(room_id)
        except (ValueError, TypeError):
            return False
        room = ChatRoom.objects.select_related('project').filter(pk=room_id_int).first()
        return self._has_room_access_sync(room, user)

    @database_sync_to_async
    @transaction.atomic
    def save_message(self, room_id, user, content, message_type, ref_id, ref_title, ref_sub, reply_to_id):
        room = ChatRoom.objects.select_related('project').get(pk=room_id)
        # 연결 이후 퇴장/권한 해제된 사용자의 메시지 전송 및 자동 재등록 방지
        if not self._has_room_access_sync(room, user):
            raise PermissionError('해당 대화방에 메시지를 전송할 권한이 없습니다.')

        reply_to_detail = None
        valid_reply_to_id = None
        if reply_to_id:
            try:
                target = ChatMessage.objects.select_related('sender__profile').get(pk=int(reply_to_id), room_id=room_id)
                reply_to_detail = build_reply_to_detail(target, int(room_id))
                valid_reply_to_id = target.id
            except (ChatMessage.DoesNotExist, ValueError, TypeError):
                pass

        msg = ChatMessage.objects.create(
            room=room,
            sender=user,
            content=content,
            message_type=message_type,
            ref_id=ref_id,
            ref_title=ref_title,
            ref_sub=ref_sub,
            reply_to_id=valid_reply_to_id,
        )
        room.save(update_fields=['updated'])

        # 발신자의 last_read_message_id를 본인 메시지 ID로 자동 갱신 및 숨김 해제
        membership, _ = ChatRoomMember.objects.get_or_create(room=room, user=user)
        membership.last_read_message_id = msg.id
        membership.is_hidden = False
        membership.save(update_fields=['last_read_message_id', 'is_hidden'])

        # 모든 참여 멤버의 숨김(is_hidden) 상태 자동 해제 (새 메시지 도착 시 목록 복원)
        room.memberships.filter(is_hidden=True).update(is_hidden=False)

        unread_cnt = calculate_initial_unread_count(room, user.pk)
        return build_chat_message_payload(msg, unread_cnt, reply_to_detail=reply_to_detail)

    @database_sync_to_async
    def update_last_read(self, room_id, user, last_message_id):
        try:
            target_id = int(last_message_id)
        except (ValueError, TypeError):
            return 0
        if target_id <= 0:
            return 0

        room = ChatRoom.objects.select_related('project').filter(pk=room_id).first()
        if not self._has_room_access_sync(room, user):
            return 0

        # 해당 대화방의 실제 최신 메시지 ID를 상한선으로 클램핑 (비정상 미래 ID로 인한 영구 읽음 고착 방지)
        max_msg_id = room.messages.order_by('-id').values_list('id', flat=True).first() or 0
        target_id = min(target_id, max_msg_id)
        if target_id <= 0:
            return 0

        membership, _ = ChatRoomMember.objects.get_or_create(room=room, user=user)
        if target_id > membership.last_read_message_id:
            membership.last_read_message_id = target_id
            membership.save(update_fields=['last_read_message_id'])
            return target_id
        return 0

