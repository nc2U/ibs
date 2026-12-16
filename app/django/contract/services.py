"""
Contract 관련 비즈니스 로직 서비스
"""
import os
import uuid
import logging
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError as DjangoValidationError
from django.db import transaction, IntegrityError
from django.utils import timezone
from rest_framework import serializers

from _utils.contract_price import (
    build_project_pricing_context,
    bump_payment_summary_cache_version,
    get_contract_price,
    get_sales_price_by_gt,
)
from _utils.rrn_crypto import decrypt_rrn, encrypt_rrn, hash_rrn, normalize_and_parse_rrn
from apiV1.serializers.ledger import ProjectCompositeTransactionSerializer
from contract.models import (Contract, ContractPrice, OrderGroup, ContractFile,
                             Contractor, ContractorAddress, ContractorContact,
                             ContractorRelease, Succession,
                             ContractorSensitiveInfo, ContractorSensitiveAccessLog,
                             suppress_sensitive_purge_audit_signal)
from items.models import KeyUnit, HouseUnit, UnitType
from ledger.models import ProjectAccount, ProjectBankAccount
from payment.models import InstallmentPaymentOrder, SalesPriceByGT, ContractPayment
from project.models import Project

logger = logging.getLogger(__name__)


def clean_date_value(value):
    """빈 문자열을 None으로 변환하는 유틸리티 함수"""
    if value == '' or value is None:
        return None
    return value


def clean_id_value(value):
    """빈 문자열을 None으로 변환하고 정수로 변환하는 유틸리티 함수"""
    if value == '' or value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _upsert_contract_price(contract, price, house_unit=None, pricing_ctx=None):
    """계약별 ContractPrice 생성/갱신 공통 헬퍼 (고아 행 방지 및 차수 동기화)"""
    try:
        existing = ContractPrice.objects.get(contract=contract)
        existing.price = price[0]
        existing.price_build = price[1]
        existing.price_land = price[2]
        existing.price_tax = price[3]

        if house_unit and existing.house_unit != house_unit:
            conflicting_price = ContractPrice.objects.filter(house_unit=house_unit).exclude(pk=existing.pk).first()
            if conflicting_price:
                if conflicting_price.contract_id is None:
                    conflicting_price.delete()
                else:
                    conflicting_price.house_unit = None
                    if pricing_ctx is not None:
                        conflicting_price._project_pricing_ctx = pricing_ctx
                    conflicting_price.save()
            existing.house_unit = house_unit
        elif house_unit is None and existing.house_unit_id is not None:
            existing.house_unit = None

        if pricing_ctx is not None:
            existing._project_pricing_ctx = pricing_ctx
        existing.save()
        return existing, False

    except ContractPrice.DoesNotExist:
        if house_unit:
            try:
                existing_by_unit = ContractPrice.objects.get(house_unit=house_unit, contract__isnull=True)
                existing_by_unit.contract = contract
                if contract.order_group_id:
                    existing_by_unit.order_group = contract.order_group
                existing_by_unit.price = price[0]
                existing_by_unit.price_build = price[1]
                existing_by_unit.price_land = price[2]
                existing_by_unit.price_tax = price[3]
                if pricing_ctx is not None:
                    existing_by_unit._project_pricing_ctx = pricing_ctx
                existing_by_unit.save()
                return existing_by_unit, False
            except ContractPrice.DoesNotExist:
                pass

        new_contract_price = ContractPrice(
            contract=contract,
            house_unit=house_unit,
            price=price[0],
            price_build=price[1],
            price_land=price[2],
            price_tax=price[3],
        )
        if pricing_ctx is not None:
            new_contract_price._project_pricing_ctx = pricing_ctx
        new_contract_price.save()
        return new_contract_price, True


class ContractPriceBulkUpdateService:
    """
    SalesPriceByGT 변경 시 프로젝트 내 모든 계약 가격 일괄 업데이트 서비스

    주요 용도:
    - 분양가격표(SalesPriceByGT) 변경 후 기존 계약들에 새 가격 정책 반영
    - 프로젝트 전체 계약의 ContractPrice 일괄 업데이트
    """

    def __init__(self, project, order_group_for_uncontracted=None):
        self.project = project
        # order_group_for_uncontracted가 명시적으로 제공되지 않으면 프로젝트의 기본 차수 사용
        if order_group_for_uncontracted is None:
            self.order_group_for_uncontracted = OrderGroup.get_default_for_project(project)
        else:
            self.order_group_for_uncontracted = order_group_for_uncontracted

    @transaction.atomic
    def update_all_contract_prices(self):
        """
        프로젝트 내 모든 유효 계약의 가격 정보 업데이트 및 미계약 세대 ContractPrice 생성

        Returns:
            dict: 업데이트 결과 정보
                - updated_count: 업데이트된 계약 수
                - created_count: 새로 생성된 ContractPrice 수
                - updated_contracts: 업데이트된 계약 ID 목록
                - uncontracted_created_count: 미계약 세대 ContractPrice 생성 수
                - errors: 오류 발생한 계약 정보
        """
        # 일괄 가격 업데이트 중 개별 계약 수정과의 Race Condition/Deadlock 방지를 위한 정렬된 row-level lock
        contracts = list(
            Contract.objects.select_for_update(of=('self',)).filter(
                project=self.project,
                is_active=True,
                unit_type__isnull=False,
            ).select_related(
                'unit_type',
                'order_group',
                'contractor',
                'contractprice',
                'key_unit__houseunit__floor_type',
            ).order_by('pk')
        )
        pricing_ctx = build_project_pricing_context(self.project)

        updated_contracts = []
        created_count = 0
        updated_count = 0
        errors = []

        # Phase 1: 계약이 있는 ContractPrice 업데이트
        for contract in contracts:
            contract._project_pricing_ctx = pricing_ctx
            try:
                with transaction.atomic():
                    # 동호수 지정 여부 확인
                    try:
                        house_unit = contract.key_unit.houseunit if contract.key_unit else None
                    except ObjectDoesNotExist:
                        house_unit = None

                    # 1. 기준 공급가, 2. 수입 예산 평균가, 3. 타입 평균가 순 참조 공급가 가져오기
                    price = get_contract_price(contract, house_unit, True)

                    # ContractPrice 업데이트/생성 (house_unit도 함께 설정)
                    cont_price, created = self._update_or_create_contract_price(
                        contract, price, house_unit, pricing_ctx=pricing_ctx
                    )

                    if created:
                        created_count += 1
                    else:
                        updated_count += 1

                    updated_contracts.append(contract.pk)

            except Exception as e:
                errors.append({
                    'contract_id': contract.pk,
                    'serial_number': contract.serial_number,
                    'error': str(e)
                })

        # Phase 2: 미계약 세대에 대한 ContractPrice 생성
        uncontracted_created_count = 0
        if self.order_group_for_uncontracted:
            uncontracted_created_count = self._create_uncontracted_prices(pricing_ctx=pricing_ctx)

        project_id = self.project.pk
        transaction.on_commit(lambda pid=project_id: bump_payment_summary_cache_version(pid))

        return {
            'total_processed': len(contracts),
            'updated_count': updated_count,
            'created_count': created_count,
            'updated_contracts': updated_contracts,
            'uncontracted_created_count': uncontracted_created_count,
            'errors': errors
        }

    @staticmethod
    def _update_or_create_contract_price(contract, price, house_unit=None, pricing_ctx=None):
        """개별 계약의 ContractPrice 업데이트 또는 생성"""
        return _upsert_contract_price(contract, price, house_unit=house_unit, pricing_ctx=pricing_ctx)

    def get_contracts_to_update(self):
        """
        업데이트 대상 계약 목록 조회 (미리보기용)

        Returns:
            QuerySet: 업데이트 대상 계약들
        """
        return Contract.objects.filter(
            project=self.project,
            is_active=True,
            unit_type__isnull=False,
        ).select_related(
            'unit_type', 'order_group', 'contractor', 'contractprice', 'key_unit__houseunit'
        )

    def validate_project(self):
        """
        프로젝트 유효성 검증

        Returns:
            dict: 검증 결과
        """
        contracts_count = self.get_contracts_to_update().count()

        return {
            'project_id': self.project.pk,
            'project_name': self.project.name,
            'active_contracts_count': contracts_count,
            'is_valid': contracts_count > 0
        }

    def _create_uncontracted_prices(self, pricing_ctx=None):
        """
        미계약 세대에 대한 ContractPrice 생성/수정 (생성/수정 분리 방식, 세이브포인트 격리)

        Returns:
            int: 생성/수정된 ContractPrice 수
        """
        processed_count = 0
        sp_map = pricing_ctx['sp_map'] if pricing_ctx is not None else None
        og_id = self.order_group_for_uncontracted.pk

        # 미계약 세대 조회 (key_unit이 없거나 활성 계약이 없는 세대들)
        uncontracted_houses = HouseUnit.objects.filter(
            unit_type__project=self.project,
        ).exclude(
            key_unit__contract__isnull=False,
            key_unit__contract__is_active=True
        ).select_related('unit_type', 'floor_type', 'key_unit').order_by('pk')

        for house_unit in uncontracted_houses:
            try:
                with transaction.atomic():
                    if sp_map is not None:
                        sales_price = sp_map.get((og_id, house_unit.unit_type_id, house_unit.floor_type_id))
                    else:
                        sales_price = SalesPriceByGT.objects.filter(
                            project=self.project,
                            order_group=self.order_group_for_uncontracted,
                            unit_type=house_unit.unit_type,
                            unit_floor_type=house_unit.floor_type
                        ).first()
                    if not sales_price:
                        continue

                    existing = ContractPrice.objects.filter(house_unit=house_unit, contract__isnull=True).first()
                    if existing:
                        existing.order_group = self.order_group_for_uncontracted
                        existing.price = sales_price.price
                        existing.price_build = sales_price.price_build
                        existing.price_land = sales_price.price_land
                        existing.price_tax = sales_price.price_tax
                        if pricing_ctx is not None:
                            existing._project_pricing_ctx = pricing_ctx
                        existing.save()
                        processed_count += 1
                    else:
                        # 비활성 계약 등이 여전히 house_unit을 점유한 경우 안전하게 skip (세이브포인트로 트랜잭션 오염 없음)
                        if ContractPrice.objects.filter(house_unit=house_unit).exists():
                            continue
                        new_cp = ContractPrice(
                            contract=None,
                            house_unit=house_unit,
                            order_group=self.order_group_for_uncontracted,
                            price=sales_price.price,
                            price_build=sales_price.price_build,
                            price_land=sales_price.price_land,
                            price_tax=sales_price.price_tax,
                        )
                        if pricing_ctx is not None:
                            new_cp._project_pricing_ctx = pricing_ctx
                        new_cp.save()
                        processed_count += 1

            except Exception as e:
                logger.error(
                    '[ContractPriceBulkUpdateService] 미계약 세대 ContractPrice 처리 중 오류 발생 '
                    '(house_unit_id=%s): %s',
                    house_unit.pk, e, exc_info=True
                )
                continue

        return processed_count


class ContractPriceUpdateService:
    """
    개별 계약 가격 업데이트 서비스
    """

    @staticmethod
    def update_single_contract_price(contract):
        """단일 계약의 가격 정보 업데이트 (생성/수정 분리 방식)"""
        try:
            house_unit = contract.key_unit.houseunit if contract.key_unit else None
        except ObjectDoesNotExist:
            house_unit = None

        price = get_contract_price(contract, house_unit, True)  # is_set=True for consistency
        return _upsert_contract_price(contract, price, house_unit=house_unit)


# 새로운 Contract 관리 서비스들
class UnitAssignmentService:
    """유닛 할당/재할당 관리 서비스"""

    @staticmethod
    def _validate_and_get_key_unit(contract, unit_pk, lock=False):
        qs = KeyUnit.objects.select_related('unit_type')
        if lock:
            qs = qs.select_for_update(of=('self',))
        key_unit = qs.filter(pk=unit_pk).first()
        if not key_unit:
            raise serializers.ValidationError({'key_unit': '유효한 계약 유닛을 찾을 수 없습니다.'})

        key_unit_project_id = getattr(key_unit, 'project_id', None) or getattr(key_unit.unit_type, 'project_id', None)
        if contract.project_id and key_unit_project_id and key_unit_project_id != contract.project_id:
            raise serializers.ValidationError({'key_unit': '계약의 프로젝트와 유닛의 프로젝트가 일치하지 않습니다.'})

        if contract.unit_type_id and key_unit.unit_type_id != contract.unit_type_id:
            raise serializers.ValidationError('계약의 타입과 유닛의 타입이 일치하지 않습니다.')

        occupied_qs = Contract.objects.filter(key_unit=key_unit)
        if contract.pk:
            occupied_qs = occupied_qs.exclude(pk=contract.pk)
        if occupied_qs.exists():
            raise serializers.ValidationError({'key_unit': '이미 다른 계약에 할당된 계약 유닛입니다.'})

        return key_unit

    @staticmethod
    def _validate_and_get_house_unit(contract, key_unit, house_unit_pk, lock=False):
        qs = HouseUnit.objects.select_related('unit_type')
        if lock:
            qs = qs.select_for_update(of=('self',))
        house_unit = qs.filter(pk=house_unit_pk).first()
        if not house_unit:
            raise serializers.ValidationError({'houseunit': '유효한 동호수(세대) 정보를 찾을 수 없습니다.'})

        hu_project_id = getattr(house_unit.unit_type, 'project_id', None) if house_unit.unit_type else None
        if contract.project_id and hu_project_id and hu_project_id != contract.project_id:
            raise serializers.ValidationError({'houseunit': '계약의 프로젝트와 세대(동호수)의 프로젝트가 일치하지 않습니다.'})

        if key_unit and house_unit.unit_type_id and key_unit.unit_type_id != house_unit.unit_type_id:
            raise serializers.ValidationError({'houseunit': '유닛의 타입과 세대(동호수)의 타입이 일치하지 않습니다.'})

        if house_unit.key_unit_id and (not key_unit or house_unit.key_unit_id != key_unit.pk):
            other_contract_occupied = Contract.objects.filter(key_unit_id=house_unit.key_unit_id)
            if contract.pk:
                other_contract_occupied = other_contract_occupied.exclude(pk=contract.pk)
            if other_contract_occupied.exists():
                raise serializers.ValidationError({'houseunit': '이미 다른 계약에 배정된 동호수(세대)입니다.'})

        return house_unit

    @staticmethod
    def _detach_previous_house_unit_on_key_unit(key_unit, keep_house_unit_pk=None):
        """새 KeyUnit에 이미 묶여 있던 미계약 HouseUnit 연결을 선해제(OneToOne 충돌 방지)"""
        qs = HouseUnit.objects.select_for_update(of=('self',)).filter(key_unit=key_unit)
        if keep_house_unit_pk:
            qs = qs.exclude(pk=keep_house_unit_pk)
        qs.update(key_unit=None)

    @staticmethod
    @transaction.atomic
    def assign_unit(contract, unit_pk, house_unit_pk=None):
        """계약에 유닛 할당 (원자적 트랜잭션 및 Row-Level Lock 보호)"""
        if not unit_pk:
            return None

        key_unit = UnitAssignmentService._validate_and_get_key_unit(contract, unit_pk, lock=True)
        house_unit = (
            UnitAssignmentService._validate_and_get_house_unit(contract, key_unit, house_unit_pk, lock=True)
            if house_unit_pk else None
        )

        UnitAssignmentService._detach_previous_house_unit_on_key_unit(
            key_unit, keep_house_unit_pk=house_unit.pk if house_unit else None
        )

        contract.key_unit = key_unit
        contract.save()

        if house_unit:
            house_unit.key_unit = key_unit
            house_unit.save()
            return house_unit
        return None

    @staticmethod
    @transaction.atomic
    def reassign_unit(contract, new_unit_pk, new_house_unit_pk=None):
        """계약의 유닛 재할당 (기존 연결 해제 후 새 연결)"""
        old_house_unit = None
        new_house_unit = None

        new_key_unit = UnitAssignmentService._validate_and_get_key_unit(contract, new_unit_pk, lock=True)
        if new_house_unit_pk:
            new_house_unit = UnitAssignmentService._validate_and_get_house_unit(
                contract, new_key_unit, new_house_unit_pk, lock=True
            )

        # 기존 연결 해제
        if contract.key_unit_id:
            old_house_unit = HouseUnit.objects.select_for_update(of=('self',)).filter(
                key_unit_id=contract.key_unit_id
            ).first()
            if old_house_unit and (not new_house_unit_pk or old_house_unit.pk != new_house_unit_pk):
                old_house_unit.key_unit = None
                old_house_unit._allow_contract_unit_change = True
                try:
                    old_house_unit.save()
                finally:
                    old_house_unit._allow_contract_unit_change = False

        UnitAssignmentService._detach_previous_house_unit_on_key_unit(
            new_key_unit, keep_house_unit_pk=new_house_unit.pk if new_house_unit else None
        )

        contract.key_unit = new_key_unit
        contract.save()

        if new_house_unit:
            new_house_unit.key_unit = new_key_unit
            new_house_unit.save()

        return {
            'old_house_unit': old_house_unit,
            'new_house_unit': new_house_unit
        }


class ContractorSensitiveService:
    """계약자 고유식별정보(주민등록번호) 암호화 저장·열람·파기 및 감사 로그 서비스"""

    @staticmethod
    def can_collect_rrn(contractor: Contractor) -> bool:
        """청약('1') 단계는 수집 제한 (본계약 '2' 이상만 허용)"""
        return contractor.status != '1'

    @staticmethod
    def _contractor_context_snapshot(contractor: Contractor) -> tuple[int | None, str]:
        rel_contract = getattr(contractor, 'contract', None) or getattr(contractor, 'prev_contract', None)
        if not rel_contract:
            return None, ''
        return rel_contract.project_id, rel_contract.serial_number or ''

    @staticmethod
    @transaction.atomic
    def upsert_rrn(
        contractor: Contractor,
        raw_rrn: str,
        legal_basis: str = '1',
        actor=None,
        purpose: str = '계약자 식별정보 등록/갱신',
        ip_address: str | None = None,
        retention_until=None,
    ) -> ContractorSensitiveInfo:
        if not ContractorSensitiveService.can_collect_rrn(contractor):
            raise serializers.ValidationError({
                'rrn': '청약 단계에서는 주민등록번호를 수집할 수 없습니다. 계약 전환 후 입력해 주십시오.'
            })

        try:
            digits, parsed_birth_date, parsed_gender, masked = normalize_and_parse_rrn(raw_rrn)
        except DjangoValidationError as exc:
            logger.warning("RRN validation failed in upsert_rrn", exc_info=True)
            raise serializers.ValidationError({'rrn': '주민등록번호 형식이 올바르지 않습니다.'}) from exc

        valid_bases = {choice[0] for choice in ContractorSensitiveInfo.LEGAL_BASIS_CHOICES}
        basis = legal_basis if legal_basis in valid_bases else '1'

        # 기존 birth_date / gender 와 교차 검증 및 미입력 시 자동 보완
        existing_birth = contractor.birth_date
        if isinstance(existing_birth, str) and existing_birth:
            try:
                existing_birth = date.fromisoformat(existing_birth)
            except ValueError:
                existing_birth = None

        update_fields = []
        if existing_birth and existing_birth != parsed_birth_date:
            raise serializers.ValidationError({
                'rrn': f'입력한 주민등록번호 생년월일({parsed_birth_date})이 계약자 생년월일({existing_birth})과 일치하지 않습니다.'
            })
        if not existing_birth:
            contractor.birth_date = parsed_birth_date
            update_fields.append('birth_date')

        if contractor.gender and contractor.gender != parsed_gender:
            raise serializers.ValidationError({
                'rrn': '입력한 주민등록번호의 성별이 계약자 성별과 일치하지 않습니다.'
            })
        if not contractor.gender:
            contractor.gender = parsed_gender
            update_fields.append('gender')

        if update_fields:
            contractor.save(update_fields=update_fields)

        has_existing = ContractorSensitiveInfo.objects.filter(contractor=contractor).exists()
        defaults = {
            'encrypted_rrn': encrypt_rrn(digits),
            'rrn_hash': hash_rrn(digits),
            'rrn_masked': masked,
            'legal_basis': basis,
            'updator': actor,
        }
        if retention_until is not None:
            defaults['retention_until'] = clean_date_value(retention_until)
        if not has_existing:
            defaults['creator'] = actor

        info, _ = ContractorSensitiveInfo.objects.update_or_create(
            contractor=contractor,
            defaults=defaults,
        )

        project_id, serial_number = ContractorSensitiveService._contractor_context_snapshot(contractor)
        ContractorSensitiveAccessLog.objects.create(
            contractor=contractor,
            project_id_snapshot=project_id,
            contractor_name_snapshot=(contractor.name or '')[:50],
            contract_serial_snapshot=(serial_number or '')[:30],
            actor=actor,
            action='CREATE_UPDATE',
            purpose=(purpose or '계약자 식별정보 등록/갱신')[:150],
            ip_address=ip_address,
        )
        return info

    @staticmethod
    def reveal_rrn(
        contractor: Contractor,
        actor,
        purpose: str,
        ip_address: str | None = None,
        formatted: bool = True,
    ) -> str:
        clean_purpose = str(purpose or '').strip()
        if not clean_purpose:
            raise serializers.ValidationError({'purpose': '주민등록번호 열람 사유를 입력해 주십시오.'})

        info = getattr(contractor, 'sensitive_info', None)
        if not info:
            raise serializers.ValidationError({'detail': '등록된 주민등록번호 정보가 없습니다.'})

        try:
            plain_rrn = decrypt_rrn(info.encrypted_rrn, formatted=formatted)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'detail': '주민등록번호를 복호화할 수 없습니다.'}) from exc

        project_id, serial_number = ContractorSensitiveService._contractor_context_snapshot(contractor)
        ContractorSensitiveAccessLog.objects.create(
            contractor=contractor,
            project_id_snapshot=project_id,
            contractor_name_snapshot=(contractor.name or '')[:50],
            contract_serial_snapshot=(serial_number or '')[:30],
            actor=actor,
            action='VIEW_PLAIN',
            purpose=clean_purpose[:150],
            ip_address=ip_address,
        )
        return plain_rrn

    @staticmethod
    @transaction.atomic
    def purge_rrn(
        contractor: Contractor,
        actor=None,
        purpose: str = '계약자 민감정보 파기',
        ip_address: str | None = None,
    ) -> bool:
        with suppress_sensitive_purge_audit_signal():
            deleted, _ = ContractorSensitiveInfo.objects.filter(contractor=contractor).delete()
        if not deleted:
            return False

        project_id, serial_number = ContractorSensitiveService._contractor_context_snapshot(contractor)
        ContractorSensitiveAccessLog.objects.create(
            contractor=contractor,
            project_id_snapshot=project_id,
            contractor_name_snapshot=(contractor.name or '')[:50],
            contract_serial_snapshot=(serial_number or '')[:30],
            actor=actor,
            action='PURGE',
            purpose=(purpose or '계약자 민감정보 파기')[:150],
            ip_address=ip_address,
        )
        return True

    @staticmethod
    def _coerce_base_date(base_date=None) -> date:
        if isinstance(base_date, datetime):
            return base_date.date()
        if isinstance(base_date, date):
            return base_date
        if isinstance(base_date, str) and base_date.strip():
            try:
                return date.fromisoformat(base_date.strip())
            except ValueError:
                pass
        return timezone.localdate()

    @staticmethod
    def schedule_retention(contractor: Contractor, base_date=None) -> date | None:
        """계약 종결/해지 확정/승계 양도 완료 시 법정 보존기한(기본 5년) 만료일 설정"""
        if not contractor:
            return None
        retention_days = max(1, int(getattr(settings, 'RRN_RETENTION_DAYS', 365 * 5)))
        retention_until = ContractorSensitiveService._coerce_base_date(base_date) + timedelta(days=retention_days)
        updated = ContractorSensitiveInfo.objects.filter(contractor=contractor).update(
            retention_until=retention_until
        )
        return retention_until if updated else None

    @staticmethod
    def clear_retention(contractor: Contractor) -> None:
        """정상 계약 상태('2') 복원 시 보존 만료 예정일 해제"""
        if not contractor:
            return
        ContractorSensitiveInfo.objects.filter(
            contractor=contractor,
            retention_until__isnull=False,
        ).update(retention_until=None)

    @staticmethod
    @transaction.atomic
    def purge_expired_rrns(
        as_of_date: date | None = None,
        actor=None,
        purpose: str = '보존기한 만료 자동 파기',
    ) -> int:
        """보존기한(retention_until)이 도래한 주민등록번호 일괄 파기 및 감사 로그 기록"""
        target_date = ContractorSensitiveService._coerce_base_date(as_of_date)
        expired_qs = ContractorSensitiveInfo.objects.select_for_update(
            of=('self',), skip_locked=True
        ).select_related(
            'contractor__contract',
            'contractor__prev_contract',
        ).filter(
            retention_until__isnull=False,
            retention_until__lte=target_date,
        ).order_by('pk')
        expired_items = list(expired_qs)
        if not expired_items:
            return 0

        logs = []
        info_ids = []
        for info in expired_items:
            info_ids.append(info.pk)
            contractor = info.contractor
            project_id, serial_number = ContractorSensitiveService._contractor_context_snapshot(contractor)
            logs.append(ContractorSensitiveAccessLog(
                contractor=contractor,
                project_id_snapshot=project_id,
                contractor_name_snapshot=(contractor.name if contractor else '')[:50],
                contract_serial_snapshot=(serial_number or '')[:30],
                actor=actor,
                action='PURGE',
                purpose=f'{purpose} (만료일: {info.retention_until})'[:150],
                ip_address=None,
            ))

        with suppress_sensitive_purge_audit_signal():
            deleted, _ = ContractorSensitiveInfo.objects.filter(
                pk__in=info_ids,
                retention_until__isnull=False,
                retention_until__lte=target_date,
            ).delete()
        if deleted:
            ContractorSensitiveAccessLog.objects.bulk_create(logs)
        return deleted


class ContractorRegistrationService:
    """계약자 등록/수정 관리 서비스"""

    @staticmethod
    def register_contractor(contract, data, user=None, ip_address=None):
        """
        새 계약자 등록 (계약 생성 시)

        Args:
            contract: Contract 인스턴스
            data: 계약자 정보 딕셔너리

        Returns:
            Contractor 인스턴스
        """

        # 차수 종류에 따른 등록상태(qualification) 기본값 처리:
        # 일반분양(sort='2')이면 무조건 일반('1'), 조합(sort='1')이면 전달값 또는 기본 미인가('2')
        if contract.order_group and contract.order_group.sort == '2':
            qualification = '1'
        else:
            qualification = data.get('qualification') or '2'

        status_val = data.get('status') or '1'
        raw_change_type = data.get('change_type') or None
        change_type_val = raw_change_type if status_val in ('3', '4') else None

        contractor = Contractor.objects.create(
            contract=contract,
            name=data.get('name'),
            birth_date=clean_date_value(data.get('birth_date')),
            gender=data.get('gender') or '',
            qualification=qualification,
            status=status_val,  # 프론트에서 'status' 키로 전송
            change_type=change_type_val,
            reservation_date=clean_date_value(data.get('reservation_date')),
            contract_date=clean_date_value(data.get('contract_date')),
            note=data.get('note') or '',
            creator=user,
        )

        # 계약자 연락처 등록
        ContractorContact.objects.create(
            contractor=contractor,
            cell_phone=data.get('cell_phone') or '',
            home_phone=data.get('home_phone') or '',
            other_phone=data.get('other_phone') or '',
            email=data.get('email') or '',
            creator=user,
        )

        # 계약자 주소 등록 (계약인 경우에만)
        if contractor.status == '2' and ContractorRegistrationService._has_address_data(data):
            ContractorAddress.objects.create(
                contractor=contractor,
                id_zipcode=data.get('id_zipcode') or '',
                id_address1=data.get('id_address1') or '',
                id_address2=data.get('id_address2') or '',
                id_address3=data.get('id_address3') or '',
                dm_zipcode=data.get('dm_zipcode') or '',
                dm_address1=data.get('dm_address1') or '',
                dm_address2=data.get('dm_address2') or '',
                dm_address3=data.get('dm_address3') or '',
                creator=user,
            )

        raw_rrn = str(data.get('rrn') or '').strip()
        if contractor.status == '2' and raw_rrn:
            ContractorSensitiveService.upsert_rrn(
                contractor=contractor,
                raw_rrn=raw_rrn,
                legal_basis=str(data.get('rrn_legal_basis') or '1'),
                actor=user,
                purpose='계약 등록 시 식별정보 등록',
                ip_address=ip_address,
            )

        return contractor

    @staticmethod
    @transaction.atomic  # [H-2] Contractor/Contact/Address 복합 수정을 원자적 트랜잭션으로 보호
    def update_contractor(contractor, data, user=None, ip_address=None):
        """
        기존 계약자 정보 수정

        Args:
            contractor: Contractor 인스턴스
            data: 수정할 계약자 정보 딕셔너리
        """

        # 계약자 기본 정보 수정
        if data.get('name') is not None:
            contractor.name = data.get('name')
        if data.get('gender') is not None:
            contractor.gender = data.get('gender')
        if contractor.contract and contractor.contract.order_group and contractor.contract.order_group.sort == '2':
            contractor.qualification = '1'
        else:
            contractor.qualification = data.get('qualification') or contractor.qualification or '2'
        contractor.status = data.get('status') or contractor.status or '1'  # 프론트에서 'status' 키로 전송
        if contractor.status not in ('3', '4'):
            contractor.change_type = None
        elif 'change_type' in data:
            contractor.change_type = data.get('change_type') or None
        if 'note' in data:
            contractor.note = data.get('note') or ''

        # 날짜 필드 처리 - 키가 명시된 경우 빈 문자열/None으로 초기화 가능, 미포함 시 기존값 유지
        if 'birth_date' in data:
            contractor.birth_date = clean_date_value(data.get('birth_date'))

        if 'reservation_date' in data:
            contractor.reservation_date = clean_date_value(data.get('reservation_date'))

        if 'contract_date' in data:
            contractor.contract_date = clean_date_value(data.get('contract_date'))

        contractor.save()

        if contractor.status == '4':
            ContractorSensitiveService.schedule_retention(contractor)
        elif contractor.status == '2':
            ContractorSensitiveService.clear_retention(contractor)

        # 연락처 정보 수정 (없으면 생성, 부분 수정 시 전달된 필드만 갱신)
        contact, contact_created = ContractorContact.objects.get_or_create(
            contractor=contractor,
            defaults={'creator': user},
        )
        contact_fields = ('cell_phone', 'home_phone', 'other_phone', 'email')
        contact_changed = False
        for field in contact_fields:
            if field in data:
                setattr(contact, field, data.get(field) or '')
                contact_changed = True
            elif contact_created:
                setattr(contact, field, '')
        if contact_changed or contact_created:
            contact.save()

        # 주소 정보 처리 (다중 주소 이력 보유 시 MultipleObjectsReturned 방지 및 현주소 갱신)
        if contractor.status == '2' and ContractorRegistrationService._has_address_data(data):
            curr_addr = (
                ContractorAddress.objects.filter(contractor=contractor, is_current=True).first()
                or ContractorAddress.objects.filter(contractor=contractor).order_by('-id').first()
            )
            addr_fields = (
                'id_zipcode', 'id_address1', 'id_address2', 'id_address3',
                'dm_zipcode', 'dm_address1', 'dm_address2', 'dm_address3',
            )
            if curr_addr:
                if not curr_addr.is_current:
                    ContractorAddress.objects.filter(contractor=contractor, is_current=True).update(is_current=False)
                    curr_addr.is_current = True
                for field in addr_fields:
                    if field in data:
                        setattr(curr_addr, field, data.get(field) or '')
                curr_addr.save()
            else:
                ContractorAddress.objects.create(
                    contractor=contractor,
                    creator=user,
                    **{field: data.get(field) or '' for field in addr_fields},
                )

        raw_rrn = str(data.get('rrn') or '').strip()
        if contractor.status == '2' and raw_rrn:
            ContractorSensitiveService.upsert_rrn(
                contractor=contractor,
                raw_rrn=raw_rrn,
                legal_basis=str(data.get('rrn_legal_basis') or '1'),
                actor=user,
                purpose='계약 정보 수정 시 식별정보 등록/갱신',
                ip_address=ip_address,
            )

    @staticmethod
    def _has_address_data(data):
        """주소 정보가 있는지 확인"""
        address_fields = [
            'id_zipcode', 'id_address1', 'id_address2', 'id_address3',
            'dm_zipcode', 'dm_address1', 'dm_address2', 'dm_address3'
        ]
        return any(data.get(field) for field in address_fields)


class FileManagementService:
    """계약 파일 관리 서비스"""
    MAX_FILE_SIZE = 50 * 1024 * 1024  # 50MB

    @classmethod
    def _validate_file_size(cls, file):
        if file and getattr(file, 'size', 0) > cls.MAX_FILE_SIZE:
            raise serializers.ValidationError({'file': '첨부파일 크기는 최대 50MB를 초과할 수 없습니다.'})

    @staticmethod
    def handle_new_file(contractor, file, user):
        """새 파일 업로드 처리"""
        if file:
            FileManagementService._validate_file_size(file)
            ContractFile.objects.create(
                contractor=contractor,
                file=file,
                creator=user
            )

    @staticmethod
    def handle_file_operations(data, contractor, user):
        """파일 수정/삭제/생성 일괄 처리"""

        # 새 파일 업로드
        new_file = data.get('newFile')
        if new_file:
            FileManagementService.handle_new_file(contractor, new_file, user)

        # 파일 수정
        raw_edit_pk = data.get('editFile')
        edit_file_pk = clean_id_value(raw_edit_pk)
        change_file = data.get('cngFile')
        if raw_edit_pk not in (None, '') and edit_file_pk is None:
            raise serializers.ValidationError({'editFile': '유효하지 않은 계약서 파일 ID입니다.'})
        if edit_file_pk and change_file:
            FileManagementService._validate_file_size(change_file)
            try:
                file_to_edit = ContractFile.objects.get(pk=edit_file_pk, contractor=contractor)
                old_storage = file_to_edit.file.storage if file_to_edit.file else None
                old_name = file_to_edit.file.name if file_to_edit.file else None
                file_to_edit.file = change_file
                file_to_edit.save()
                if old_storage and old_name and old_name != file_to_edit.file.name:
                    transaction.on_commit(lambda s=old_storage, n=old_name: s.delete(n))
            except ContractFile.DoesNotExist:
                raise serializers.ValidationError({'editFile': f'수정할 계약서 파일(ID: {edit_file_pk})을 찾을 수 없습니다.'})
            except Exception as e:
                logger.error('Error while replacing file (pk=%s): %s', edit_file_pk, e)
                raise serializers.ValidationError({'editFile': '계약서 파일 교체 중 오류가 발생했습니다.'})

        # 파일 삭제
        raw_del_pk = data.get('delFile')
        del_file_pk = clean_id_value(raw_del_pk)
        if raw_del_pk not in (None, '') and del_file_pk is None:
            raise serializers.ValidationError({'delFile': '유효하지 않은 계약서 파일 ID입니다.'})
        if del_file_pk:
            try:
                file_to_delete = ContractFile.objects.get(pk=del_file_pk, contractor=contractor)
                file_to_delete.delete()
            except ContractFile.DoesNotExist:
                raise serializers.ValidationError({'delFile': f'삭제할 계약서 파일(ID: {del_file_pk})을 찾을 수 없습니다.'})


class PaymentProcessingService:
    """
    계약 관련 납부 처리 서비스

    ProjectCompositeTransactionSerializer 패턴 기반으로 리팩토링:
    - ProjectBankTransaction 생성/수정 (은행 거래)
    - ProjectAccountingEntry 생성/수정 (회계 분개)
    - ContractPayment는 ProjectAccountingEntry.save() 및 Serializer에서 동기화
    """

    @staticmethod
    def _get_payment_account(order_group_sort):
        category = ('equity', 'revenue')
        target_category = category[0] if order_group_sort == 1 else category[1]
        payment_accounts = ProjectAccount.objects.filter(
            is_payment=True, is_active=True, is_category_only=False
        )
        account = payment_accounts.filter(category=target_category).first()
        if not account and payment_accounts.exists():
            account = payment_accounts.first() if order_group_sort == 1 else payment_accounts.last()
        if not account:
            raise serializers.ValidationError({'account': '수납 처리용 프로젝트 회계 계정(is_payment=True)이 설정되어 있지 않습니다.'})
        return account

    @staticmethod
    def _normalize_deal_date(deal_date_input):
        if not deal_date_input:
            return None
        if isinstance(deal_date_input, str):
            try:
                deal_date_obj = date.fromisoformat(deal_date_input)
            except ValueError as exc:
                raise serializers.ValidationError({'deal_date': '유효한 거래일자(YYYY-MM-DD) 형식이 아닙니다.'}) from exc
        else:
            deal_date_obj = deal_date_input
        today_local = timezone.localdate()
        if deal_date_obj > today_local:
            return today_local.isoformat()
        return deal_date_obj.isoformat() if isinstance(deal_date_obj, date) else deal_date_input

    @staticmethod
    @transaction.atomic
    def process_initial_payment(contract, contractor, data, user, request=None):
        """초기 계약금 납부 처리"""
        if not data.get('deal_date'):
            return

        project = contract.project
        if not project:
            raise serializers.ValidationError({'project': '유효한 프로젝트 정보가 필요합니다.'})

        raw_sort = data.get('order_group_sort') or getattr(getattr(contract, 'order_group', None), 'sort', None) or '1'
        try:
            order_group_sort = int(raw_sort)
        except (TypeError, ValueError):
            order_group_sort = 1

        account = PaymentProcessingService._get_payment_account(order_group_sort)

        # 납부 정보 (해당 프로젝트 소속 계좌·회차인지 함께 검증)
        bank_acc_id = clean_id_value(data.get('bank_account'))
        bank_account = (
            ProjectBankAccount.objects.filter(pk=bank_acc_id, project=project).first()
            if bank_acc_id else None
        )
        if not bank_account:
            raise serializers.ValidationError({'bank_account': '해당 프로젝트의 유효한 입금 계좌를 선택해 주십시오.'})

        raw_inst = data.get('installment_order')
        inst_id = clean_id_value(raw_inst)
        if raw_inst not in (None, ''):
            if not inst_id or not InstallmentPaymentOrder.objects.filter(pk=inst_id, project=project).exists():
                raise serializers.ValidationError({'installment_order': '해당 프로젝트의 유효한 납부 회차를 선택해 주십시오.'})
        else:
            inst_id = None

        adjusted_deal_date = PaymentProcessingService._normalize_deal_date(data.get('deal_date'))

        composite_data = {
            'project': project.pk,
            'bank_account': bank_account.pk,
            'deal_date': adjusted_deal_date,
            'amount': data.get('amount'),
            'sort': 1,  # 입금 (sort_id=1)
            'content': f'{contractor.name}[{contract.serial_number}] 대금납부',
            'note': '',
            'accounting_entries': [
                {
                    'account': account.pk,
                    'amount': data.get('amount'),
                    'trader': data.get('trader') or '',
                    'evidence_type': None,  # 입금은 지출증빙 불필요
                    'contract': contract.pk,
                    'installment_order': inst_id,
                }
            ]
        }

        serializer_ctx = {'request': request or SimpleNamespace(user=user)}
        serializer = ProjectCompositeTransactionSerializer(data=composite_data, context=serializer_ctx)
        serializer.is_valid(raise_exception=True)
        serializer.create(serializer.validated_data, creator=user)

    @staticmethod
    @transaction.atomic
    def process_payment_update(contract, data, user, request=None):
        """기존 납부 정보 수정 또는 새 납부 생성"""
        if not data.get('deal_date'):
            return

        payment_id = clean_id_value(data.get('payment'))
        contractor = Contractor.objects.using('default').get(contract=contract)

        if payment_id:
            contract_payment = (
                ContractPayment.objects.select_related('accounting_entry')
                .filter(pk=payment_id)
                .first()
            )
            if not contract_payment:
                raise serializers.ValidationError({'payment': '수정할 납부 내역을 찾을 수 없습니다.'})
            if contract_payment.contract_id != contract.pk:
                raise serializers.ValidationError({'payment': '다른 계약의 납부 내역은 수정할 수 없습니다.'})

            accounting_entry = contract_payment.accounting_entry
            bank_tx = accounting_entry.related_transaction if accounting_entry else None
            if not accounting_entry or not bank_tx:
                raise serializers.ValidationError({'payment': '연결된 은행 거래 또는 회계 분개를 찾을 수 없습니다.'})

            if bank_tx.accounting_entries.count() > 1:
                raise serializers.ValidationError({'payment': '분할 입금 거래는 거래 관리 화면에서 수정해 주십시오.'})

            raw_sort = data.get('order_group_sort') or getattr(getattr(contract, 'order_group', None), 'sort', None) or '1'
            try:
                order_group_sort = int(raw_sort)
            except (TypeError, ValueError):
                order_group_sort = 1

            account = PaymentProcessingService._get_payment_account(order_group_sort)

            inst_id = clean_id_value(data.get('installment_order'))
            installment_order = (
                InstallmentPaymentOrder.objects.filter(pk=inst_id, project=contract.project).first()
                if inst_id else None
            )
            if not installment_order:
                raise serializers.ValidationError({'installment_order': '해당 프로젝트의 유효한 납부 회차를 선택해 주십시오.'})

            bank_acc_id = clean_id_value(data.get('bank_account'))
            bank_account = (
                ProjectBankAccount.objects.filter(pk=bank_acc_id, project=contract.project).first()
                if bank_acc_id else None
            )
            if not bank_account:
                raise serializers.ValidationError({'bank_account': '해당 프로젝트의 유효한 입금 계좌를 선택해 주십시오.'})

            adjusted_deal_date = PaymentProcessingService._normalize_deal_date(data.get('deal_date'))

            composite_data = {
                'project': contract.project_id,
                'bank_account': bank_account.pk,
                'deal_date': adjusted_deal_date,
                'amount': data.get('amount'),
                'sort': bank_tx.sort_id,
                'content': f'{contractor.name}[{contract.serial_number}] 대금납부',
                'accounting_entries': [
                    {
                        'pk': accounting_entry.pk,
                        'account': account.pk,
                        'amount': data.get('amount'),
                        'trader': data.get('trader') or '',
                        'contract': contract.pk,
                        'installment_order': installment_order.pk,
                    }
                ],
            }
            serializer_ctx = {'request': request or SimpleNamespace(user=user)}
            serializer = ProjectCompositeTransactionSerializer(
                instance=bank_tx, data=composite_data, partial=True, context=serializer_ctx
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()
        else:
            # 새 납부 생성
            PaymentProcessingService.process_initial_payment(contract, contractor, data, user, request=request)


# 메인 Contract 관리 서비스
class ContractCreationService:
    """계약 생성 전체 프로세스 관리 서비스"""

    def __init__(self):
        self.unit_service = UnitAssignmentService()
        self.price_service = ContractPriceUpdateService()
        self.contractor_service = ContractorRegistrationService()
        self.file_service = FileManagementService()
        self.payment_service = PaymentProcessingService()

    @transaction.atomic
    def create_contract(self, data, user, ip_address=None, request=None):
        """
        계약 전체 생성 프로세스 실행

        Args:
            data: 계약 생성 데이터 딕셔너리
            user: 요청 사용자
            ip_address: 감사 로그용 클라이언트 IP
            request: DRF Request (선택)

        Returns:
            Contract 인스턴스
        """
        # 1. 기본 계약 생성
        contract = self._create_base_contract(data, user=user)

        # 2. 유닛 할당 (활성 계약인 경우만 허용)
        key_unit_pk = clean_id_value(data.get('key_unit'))
        house_unit_pk = clean_id_value(data.get('houseunit'))
        if not contract.is_active and (key_unit_pk or house_unit_pk):
            raise serializers.ValidationError({'key_unit': '비활성 계약에는 유닛이나 동호수를 할당할 수 없습니다.'})
        self.unit_service.assign_unit(
            contract,
            key_unit_pk,
            house_unit_pk
        )

        # 3. 계약자 등록 (납부일정/계약일 반영을 위해 가격 캐시 이전에 수행)
        contractor = self.contractor_service.register_contractor(
            contract, data, user=user, ip_address=ip_address
        )

        # 4. 계약 가격 설정 (unit_type이 없는 청약은 가격 로직 스킵)
        if contract.unit_type_id:
            self.price_service.update_single_contract_price(contract)

        # 5. 파일 처리
        self.file_service.handle_new_file(contractor, data.get('newFile'), user)

        # 6. 초기 납부 처리
        self.payment_service.process_initial_payment(contract, contractor, data, user, request=request)

        project_id = contract.project_id
        transaction.on_commit(lambda pid=project_id: bump_payment_summary_cache_version(pid))

        return contract

    @staticmethod
    def _coerce_bool(val, default=False):
        if val is None:
            return default
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.strip().lower() == 'true'
        return bool(val)

    @staticmethod
    def _create_base_contract(data, user=None):
        """기본 계약 객체 생성"""
        is_active_value = ContractCreationService._coerce_bool(data.get('is_active'), default=True)
        is_sup_cont_value = ContractCreationService._coerce_bool(data.get('is_sup_cont'), default=False)
        is_completed_value = ContractCreationService._coerce_bool(data.get('is_completed'), default=False)

        # Convert string to date for sup_cont_date
        sup_cont_date_value = clean_date_value(data.get('sup_cont_date'))
        if isinstance(sup_cont_date_value, str) and sup_cont_date_value:
            try:
                sup_cont_date_value = datetime.strptime(sup_cont_date_value, '%Y-%m-%d').date()
            except ValueError:
                sup_cont_date_value = None

        project_id = clean_id_value(data.get('project'))
        order_group_id = clean_id_value(data.get('order_group'))
        unit_type_id = clean_id_value(data.get('unit_type'))

        if not project_id:
            raise serializers.ValidationError({'project': '유효한 프로젝트 정보가 필요합니다.'})
        if order_group_id and not OrderGroup.objects.filter(pk=order_group_id, project_id=project_id).exists():
            raise serializers.ValidationError({'order_group': '차수의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})
        if unit_type_id and not UnitType.objects.filter(pk=unit_type_id, project_id=project_id).exists():
            raise serializers.ValidationError({'unit_type': '유닛 타입의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})

        # Handle case where serial_number might be empty or missing
        raw_sn = data.get('serial_number')
        serial_number = str(raw_sn).strip() if raw_sn is not None else ''
        if not serial_number or serial_number.startswith('TEMP-'):
            short_id = uuid.uuid4().hex[:6]
            serial_number = f'TEMP-{project_id}-{order_group_id}-{short_id}'

        if serial_number and not serial_number.startswith('TEMP-'):
            if Contract.objects.filter(serial_number=serial_number).exists():
                raise serializers.ValidationError({
                    'serial_number': f'이미 등록된 계약 일련번호({serial_number})입니다. 유닛 또는 차수 정보를 확인해 주세요.'
                })

        try:
            return Contract.objects.create(
                project_id=project_id,
                serial_number=serial_number,
                order_group_id=order_group_id,
                unit_type_id=unit_type_id,
                is_active=is_active_value,
                is_sup_cont=is_sup_cont_value,
                sup_cont_date=sup_cont_date_value,
                is_completed=is_completed_value,
                creator=user,
            )
        except IntegrityError as e:
            if 'serial_number' in str(e):
                raise serializers.ValidationError({
                    'serial_number': f'이미 등록된 계약 일련번호({serial_number})입니다. 유닛 또는 차수 정보를 확인해 주세요.'
                })
            raise


class ContractUpdateService:
    """계약 수정 전체 프로세스 관리 서비스"""

    def __init__(self):
        self.unit_service = UnitAssignmentService()
        self.price_service = ContractPriceUpdateService()
        self.contractor_service = ContractorRegistrationService()
        self.file_service = FileManagementService()
        self.payment_service = PaymentProcessingService()

    @transaction.atomic
    def update_contract(self, instance, data, user, ip_address=None, request=None):
        """계약 전체 수정 프로세스 실행"""
        if not instance.is_active:
            raise serializers.ValidationError({'detail': '해지되거나 비활성화된 계약은 수정할 수 없습니다.'})

        # 1. 기본 계약 정보 업데이트 (부분 수정 PATCH 시 미전달 필드 보존)
        if 'order_group' in data:
            new_og_id = clean_id_value(data.get('order_group'))
            if new_og_id:
                if not OrderGroup.objects.filter(pk=new_og_id, project_id=instance.project_id).exists():
                    raise serializers.ValidationError({'order_group': '차수의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})
                instance.order_group_id = new_og_id

        if 'unit_type' in data:
            new_ut_id = clean_id_value(data.get('unit_type'))
            if new_ut_id and not UnitType.objects.filter(pk=new_ut_id, project_id=instance.project_id).exists():
                raise serializers.ValidationError({'unit_type': '유닛 타입의 프로젝트가 계약의 프로젝트와 일치하지 않습니다.'})
            instance.unit_type_id = new_ut_id

        # serial_number 동기화 (유닛 변경 등에 따른 일련번호 갱신)
        if 'serial_number' in data and data.get('serial_number') is not None:
            new_serial_number = str(data.get('serial_number')).strip()
            if new_serial_number and new_serial_number != instance.serial_number and not new_serial_number.startswith('TEMP-'):
                if Contract.objects.filter(serial_number=new_serial_number).exclude(pk=instance.pk).exists():
                    raise serializers.ValidationError({
                        'serial_number': f'이미 등록된 계약 일련번호({new_serial_number})입니다. 유닛 또는 차수 정보를 확인해 주세요.'
                    })
                instance.serial_number = new_serial_number

        # unit_type / key_unit 일관성 검증
        current_unit_pk = instance.key_unit_id
        has_key_unit_param = 'key_unit' in data
        new_unit_pk = clean_id_value(data.get('key_unit')) if has_key_unit_param else current_unit_pk

        if new_unit_pk == current_unit_pk and current_unit_pk:
            if not instance.unit_type_id:
                raise serializers.ValidationError({'unit_type': '계약 유닛이 배정된 계약에서는 유닛 타입을 비울 수 없습니다.'})
            if instance.key_unit.unit_type_id != instance.unit_type_id:
                raise serializers.ValidationError('계약의 타입과 유닛의 타입이 일치하지 않습니다.')

        # is_sup_cont와 sup_cont_date 필드 처리
        if 'is_sup_cont' in data:
            instance.is_sup_cont = ContractCreationService._coerce_bool(data.get('is_sup_cont'), default=False)

        if 'is_completed' in data:
            instance.is_completed = ContractCreationService._coerce_bool(data.get('is_completed'), default=False)

        if 'sup_cont_date' in data:
            sup_cont_date_value = clean_date_value(data.get('sup_cont_date'))
            if isinstance(sup_cont_date_value, str) and sup_cont_date_value:
                try:
                    sup_cont_date_value = datetime.strptime(sup_cont_date_value, '%Y-%m-%d').date()
                except ValueError:
                    sup_cont_date_value = None
            instance.sup_cont_date = sup_cont_date_value

        instance.updator = user
        try:
            instance.save()
        except IntegrityError as e:
            if 'serial_number' in str(e):
                raise serializers.ValidationError({
                    'serial_number': f'이미 등록된 계약 일련번호({instance.serial_number})입니다. 유닛 또는 차수 정보를 확인해 주세요.'
                })
            raise

        # 2. 유닛 재할당 (필요한 경우)
        has_house_unit_param = 'houseunit' in data
        house_unit_pk = clean_id_value(data.get('houseunit')) if has_house_unit_param else None

        if has_key_unit_param and current_unit_pk != new_unit_pk:
            if new_unit_pk:
                self.unit_service.reassign_unit(instance, new_unit_pk, house_unit_pk)
            elif current_unit_pk:
                if instance.key_unit_id:
                    HouseUnit.objects.filter(key_unit_id=instance.key_unit_id).update(key_unit=None)
                instance.key_unit = None
                instance.save()
        elif has_house_unit_param and new_unit_pk:
            if house_unit_pk:
                try:
                    current_house_unit = instance.key_unit.houseunit
                    if not current_house_unit or current_house_unit.pk != house_unit_pk:
                        self.unit_service.reassign_unit(instance, new_unit_pk, house_unit_pk)
                except ObjectDoesNotExist:
                    self.unit_service.reassign_unit(instance, new_unit_pk, house_unit_pk)
            else:
                # 동호수만 명시적으로 해제하는 경우 (key_unit 유지)
                HouseUnit.objects.filter(key_unit_id=new_unit_pk).update(key_unit=None)

        # 3. 계약자 정보 수정 (납부일정/계약일 반영을 위해 가격 캐시 이전에 수행)
        contractor = getattr(instance, 'contractor', None)
        if not contractor:
            raise serializers.ValidationError({'contractor': '활성 계약자 정보를 찾을 수 없습니다.'})
        self.contractor_service.update_contractor(contractor, data, user=user, ip_address=ip_address)
        instance.clear_cached_payment_plan()

        # 4. 계약 가격 재계산 (unit_type이 없는 청약은 가격 로직 스킵)
        if instance.unit_type_id:
            self.price_service.update_single_contract_price(instance)

        # 5. 파일 관리
        self.file_service.handle_file_operations(data, contractor, user)

        # 6. 납부 정보 처리
        self.payment_service.process_payment_update(instance, data, user, request=request)

        project_id = instance.project_id
        transaction.on_commit(lambda pid=project_id: bump_payment_summary_cache_version(pid))

        return instance


class ContractorReleaseService:
    """
    계약자 해지 처리 서비스

    계약자 해지 시 필요한 모든 비즈니스 로직을 처리합니다:
    - 계약 상태 변경 및 비활성화
    - 동호수/키유닛 연결 해제
    - 계약가격 미계약 상태로 전환
    - 납부분담금 환불 처리
    - 계약자 정보 해지 상태로 변경
    """

    @staticmethod
    @transaction.atomic
    def process_release_completion(contractor_release, completion_date):
        """
        계약자 해지 최종 완결 처리

        Args:
            contractor_release: ContractorRelease 인스턴스
            completion_date: 해지 완료 일자

        Returns:
            dict: 처리 결과 정보
        """
        locked_release = ContractorRelease.objects.select_for_update(of=('self',)).get(pk=contractor_release.pk)
        contractor = Contractor.objects.select_for_update(of=('self',)).get(pk=locked_release.contractor_id)
        if not contractor.contract_id:
            raise serializers.ValidationError({'contractor': '해지 처리할 활성 계약 정보가 존재하지 않습니다.'})

        contract = Contract.objects.select_for_update(of=('self',)).get(pk=contractor.contract_id)
        if not contract.is_active:
            raise serializers.ValidationError({'contractor': '이미 비활성화된 계약은 해지 완결 처리할 수 없습니다.'})

        if Succession.objects.filter(contract=contract, status__in=['1', '2']).exists():
            raise serializers.ValidationError({'contractor': '진행 중인 권리의무승계 건이 존재하여 해지를 완결할 수 없습니다.'})

        result = {
            'contract_updated': False,
            'unit_detached': False,
            'price_reset': False,
            'payments_refunded': 0,
            'contractor_updated': False,
        }

        # 1. 계약 상태 변경 (max_length=30 초과 방지 및 고유성 보장, KST 날짜 적용)
        coerced_date = ContractorSensitiveService._coerce_base_date(completion_date)
        date_str = coerced_date.strftime('%y%m%d')
        suffix = f"-T{date_str}"
        base_sn = contract.serial_number[:(30 - len(suffix))]
        new_sn = f"{base_sn}{suffix}"
        if Contract.objects.filter(serial_number=new_sn).exclude(pk=contract.pk).exists():
            short_uid = uuid.uuid4().hex[:4]
            suffix = f"-T{date_str}-{short_uid}"
            base_sn = contract.serial_number[:(30 - len(suffix))]
            new_sn = f"{base_sn}{suffix}"
        contract.serial_number = new_sn
        contract.is_active = False
        result['contract_updated'] = True

        # 2. 동호수 연결 해제
        unit = ContractorReleaseService._detach_house_unit(contract)
        if unit:
            result['unit_detached'] = True

        # 3. 키유닛 연결 해제
        contract.key_unit = None
        contract.save()

        # 4. 계약가격 미계약 상태로 전환
        if ContractorReleaseService._reset_contract_price(contract, unit):
            result['price_reset'] = True

        # 5. 납부분담금 환불 처리
        refund_count = ContractorReleaseService._process_payment_refunds(
            contract,
            contractor,
            completion_date
        )
        result['payments_refunded'] = refund_count

        # 6. 계약자 최종 해지 상태로 변경
        ContractorReleaseService._update_contractor_status(
            contractor, contract, contractor_release, completion_date=completion_date
        )
        result['contractor_updated'] = True

        project_id = contract.project_id
        transaction.on_commit(lambda pid=project_id: bump_payment_summary_cache_version(pid))

        return result

    @staticmethod
    def _detach_house_unit(contract):
        """동호수 연결 해제"""
        try:
            unit = contract.key_unit.houseunit
            unit.key_unit = None
            unit._allow_contract_unit_change = True
            try:
                unit.save()
            finally:
                unit._allow_contract_unit_change = False
            return unit
        except (ObjectDoesNotExist, AttributeError):
            return None

    @staticmethod
    def _reset_contract_price(contract, unit):
        """계약가격 미계약 상태로 전환 (동호수 없는 계약 가격은 고아 행 방지 위해 삭제)"""
        try:
            contract_price = contract.contractprice
            if not unit and not contract_price.house_unit_id:
                contract_price.delete()
                return True

            contract_price.contract = None

            # 미계약용 기본 차수가 설정된 경우 차수 동기화 및 SalesPriceByGT 기준 가격으로 업데이트
            default_order_group = OrderGroup.get_default_for_project(contract.project)
            if default_order_group:
                contract_price.order_group = default_order_group

            if unit and default_order_group:
                sales_price = ContractorReleaseService._get_sales_price_for_uncontracted(
                    contract.project,
                    default_order_group,
                    unit
                )

                if sales_price:
                    contract_price.price = sales_price.price
                    contract_price.price_build = sales_price.price_build
                    contract_price.price_land = sales_price.price_land
                    contract_price.price_tax = sales_price.price_tax

            contract_price.save()
            return True

        except ContractPrice.DoesNotExist:
            return False

    @staticmethod
    def _get_sales_price_for_uncontracted(project, order_group, unit):
        """미계약 세대의 기준 가격 조회"""

        # 임시 계약 객체 생성 (미계약용 기본 차수와 프로젝트 정보로)
        class TempContract:
            def __init__(self, proj, ord_grp, u_type):
                self.project = proj
                self.order_group = ord_grp
                self.unit_type = u_type

        temp_contract = TempContract(project, order_group, unit.unit_type)
        return get_sales_price_by_gt(temp_contract, unit)

    @staticmethod
    def _process_payment_refunds(contract, contractor, completion_date):
        """납부분담금 환불 처리"""
        payments = list(ContractPayment.objects.filter(contract=contract).select_related(
            'accounting_entry__account__parent',
        ))

        refund_count = 0
        noted_tx_ids = set()
        for payment in payments:
            entry = payment.accounting_entry

            # 회계 분개에서 계약정보는 삭제하고 계약자 정보는 남겨둠
            entry.contract = None
            entry.contractor = contractor

            # 회계 분개의 계정을 환불 계정으로 변경
            if ContractorReleaseService._change_to_refund_account(entry):
                refund_count += 1
            else:
                # 계정 변경이 이루어지지 않은 경우에도 entry 객체의 변경사항을 저장
                entry.save()

            # 은행 거래 note에 환불 정보 추가 (분할 거래 중복 메모 방지)
            if completion_date and entry.transaction_id not in noted_tx_ids:
                ContractorReleaseService._add_refund_note_to_bank_transaction(
                    entry,
                    contract,
                    contractor,
                    completion_date
                )
                noted_tx_ids.add(entry.transaction_id)

        return refund_count

    @staticmethod
    def _change_to_refund_account(accounting_entry):
        """
        회계 분개의 계정을 환불 계정으로 변경

        우선순위:
        1. 같은 parent 하위의 입금(deposit) + 계약자 관련 + 해지자 계정 (비수납 활성 계정)
        2. 같은 parent 하위의 입금(deposit) + 계약자 관련 계정 (비수납 활성 계정)
        3. 동일 category의 계약자 관련 + 해지자 계정 (비수납 활성 계정)
        """
        base_filter = {
            'direction': 'deposit',
            'is_related_contractor': True,
            'is_payment': False,
            'is_active': True,
            'is_category_only': False,
        }
        refund_account = None
        parent_id = accounting_entry.account.parent_id if accounting_entry.account_id else None

        # 1순위: 같은 parent 하위의 입금 + 해지자 계정 찾기
        if parent_id:
            refund_account = ProjectAccount.objects.filter(
                parent_id=parent_id,
                name__contains='해지자',
                **base_filter,
            ).exclude(pk=accounting_entry.account_id).first()

            # 2순위: 같은 parent 하위의 입금 + 계약자 관련 계정
            if not refund_account:
                refund_account = ProjectAccount.objects.filter(
                    parent_id=parent_id,
                    **base_filter,
                ).exclude(pk=accounting_entry.account_id).first()

        # 3순위: 동일 카테고리의 해지자 계정
        if not refund_account and accounting_entry.account_id:
            refund_account = ProjectAccount.objects.filter(
                category=accounting_entry.account.category,
                name__contains='해지자',
                **base_filter,
            ).exclude(pk=accounting_entry.account_id).first()

        if not refund_account:
            return False

        # 환불 계정 적용
        accounting_entry.account = refund_account
        accounting_entry.save()
        return True

    @staticmethod
    def _add_refund_note_to_bank_transaction(entry, contract, contractor, completion_date):
        """은행 거래 note에 환불 정보 추가"""
        bank_tx = entry.related_transaction
        if bank_tx:
            msg = f'환불 계약 건 - {contract.serial_number[:13]} ({completion_date} {contractor.name} 환불완료)'
            append_note = ', ' + msg if bank_tx.note else msg
            bank_tx.note = bank_tx.note + append_note
            bank_tx.save()

    @staticmethod
    def _update_contractor_status(contractor, contract, contractor_release, completion_date=None):
        """계약자 최종 해지 상태로 변경"""
        contractor.prev_contract = contract
        contractor.contract = None

        if contractor.qualification == '3':
            contractor.qualification = '2'  # 인가 등록 취소

        contractor.is_active = False  # 비활성 상태로 변경
        contractor.status = '4'  # 계약종결로 변경
        # ContractorRelease.release_type ('3': 해지통보)와 Contractor.change_type ('3': 승계신청) 코드 충돌 방지 매핑
        release_to_change_type = {'1': '1', '2': '2', '3': '4'}
        contractor.change_type = release_to_change_type.get(contractor_release.release_type, '1')
        contractor.save()

        # 해지 확정 시 법정 보존기간(기본 5년) 후 자동 파기되도록 보존 만료일 설정
        ContractorSensitiveService.schedule_retention(
            contractor,
            base_date=completion_date or contractor_release.completion_date or contractor_release.refund_completion_date,
        )
