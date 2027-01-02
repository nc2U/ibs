import logging
import os
import threading
import time
from django.conf import settings
from django.db import connection, connections
from django.db.utils import OperationalError

logger = logging.getLogger(__name__)


class MasterSlaveRouter:
    CHECK_INTERVAL = 60  # 초 단위 재확인 주기

    def __init__(self):
        self._replica_enabled = False
        self._last_checked = 0
        self._lock = threading.Lock()
        self._is_k8s = bool('KUBERNETES_SERVICE_HOST' in os.environ or getattr(settings, 'KUBERNETES_SERVICE_HOST', None))

    def _check_replica_available(self):
        """replica 데이터베이스 연결 가능 여부 주기적 확인 (스레드 안전, TTL 60초)"""
        # Kubernetes 환경이 아니면 replica 사용 안함
        if not self._is_k8s:
            return False

        now = time.time()
        # 캐시 TTL이 유효하면 락 없이 기존 상태 즉시 반환
        if (now - self._last_checked) < self.CHECK_INTERVAL:
            return self._replica_enabled

        with self._lock:
            now = time.time()
            if (now - self._last_checked) < self.CHECK_INTERVAL:
                return self._replica_enabled

            was_enabled = self._replica_enabled
            was_checked = self._last_checked > 0
            self._last_checked = now
            try:
                if 'replica' not in connections:
                    self._replica_enabled = False
                    return False
                replica_conn = connections['replica']
                replica_conn.ensure_connection()
                self._replica_enabled = True
                if not was_enabled and was_checked:
                    logger.info("Replica database connection restored; resuming read routing to replica.")
            except (OperationalError, KeyError, Exception) as exc:
                # replica 연결 실패 시 default 사용으로 안전하게 폴백 및 상태 전환 시 경고 기록
                self._replica_enabled = False
                if was_enabled or not was_checked:
                    logger.warning(
                        "Replica database unavailable; falling back to default database: %s",
                        exc,
                    )

            return self._replica_enabled

    def db_for_read(self, model, **hints):
        # 1. 쓰기 트랜잭션(atomic) 블록 내부인 경우 정합성(Read-your-own-writes)을 위해 항상 primary(default) 사용
        if connection.in_atomic_block:
            return 'default'

        # 2. 힌트로 전달된 인스턴스가 default 데이터베이스에 속해 있으면 default 사용
        instance = hints.get('instance')
        if instance and getattr(instance, '_state', None) and instance._state.db == 'default':
            return 'default'

        # 3. replica 사용 가능 시 읽기 트래픽 분산
        return 'replica' if self._check_replica_available() else 'default'

    @staticmethod
    def db_for_write(model, **hints):
        # 쓰기 작업은 default 데이터베이스에서만 처리
        return 'default'

    @staticmethod
    def allow_relation(obj1, obj2, **hints):
        db_list = ['default', 'replica']
        if obj1._state.db in db_list and obj2._state.db in db_list:
            return True
        return None

    @staticmethod
    def allow_migrate(db, app_label, model_name=None, **hints):
        # default 데이터베이스에서만 마이그레이션 수행
        return db == 'default'
