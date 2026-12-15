from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from _utils.contract_price import build_project_pricing_context, bump_payment_summary_cache_version
from contract.models import ContractPrice


class Command(BaseCommand):
    help = '모든 ContractPrice 인스턴스의 납부 금액 캐시를 재계산합니다.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--project',
            type=int,
            help='특정 프로젝트 ID만 처리 (선택사항)'
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=100,
            help='배치 처리 크기 (기본값: 100)'
        )

    def handle(self, *args, **options):
        project_id = options.get('project')
        batch_size = max(1, int(options['batch_size']))

        # 계약 건 + 미계약 세대 건 모두 포함
        scope_filter = Q(contract__is_active=True) | Q(contract__isnull=True, house_unit__isnull=False)
        queryset = ContractPrice.objects.select_related(
            'contract',
            'contract__project',
            'contract__order_group',
            'contract__unit_type',
            'contract__contractor',
            'contract__key_unit__houseunit__floor_type',
            'order_group',
            'house_unit__unit_type__project',
            'house_unit__floor_type',
        ).filter(scope_filter).order_by('id')

        if project_id:
            project_filter = Q(contract__project_id=project_id) | Q(
                contract__isnull=True, house_unit__unit_type__project_id=project_id
            )
            queryset = queryset.filter(project_filter)
            self.stdout.write(f'프로젝트 {project_id}의 ContractPrice 캐시를 재계산합니다.')
        else:
            self.stdout.write('모든 ContractPrice 캐시를 재계산합니다.')

        total_count = queryset.count()
        processed_count = 0
        success_count = 0
        error_count = 0
        pricing_contexts = {}
        affected_project_ids = set()

        self.stdout.write(f'총 {total_count}개의 레코드를 처리합니다.')

        # 배치 처리 (항목별 세이브포인트로 단건 실패 시 배치 전체 롤백 방지)
        for i in range(0, total_count, batch_size):
            batch = list(queryset[i:i + batch_size])

            for contract_price in batch:
                try:
                    with transaction.atomic():
                        if contract_price.contract_id and contract_price.contract:
                            proj = contract_price.contract.project
                            if proj.pk not in pricing_contexts:
                                pricing_contexts[proj.pk] = build_project_pricing_context(proj)
                            contract_price._project_pricing_ctx = pricing_contexts[proj.pk]
                            contract_price.calculate_and_cache_payments()
                            contract_price.save(
                                update_fields=['payment_amounts', 'is_cache_valid', 'calculated']
                            )
                            affected_project_ids.add(proj.pk)
                        elif contract_price.house_unit_id and contract_price.house_unit.unit_type_id:
                            proj = contract_price.house_unit.unit_type.project
                            if proj.pk not in pricing_contexts:
                                pricing_contexts[proj.pk] = build_project_pricing_context(proj)
                            contract_price._project_pricing_ctx = pricing_contexts[proj.pk]
                            contract_price.calculate_uncontracted_payments()
                            contract_price.save(
                                update_fields=['payment_amounts', 'is_cache_valid', 'calculated']
                            )
                            affected_project_ids.add(proj.pk)
                        else:
                            self.stdout.write(
                                self.style.WARNING(
                                    f'ContractPrice {contract_price.id}: 연결된 계약 및 세대 정보가 없습니다.'
                                )
                            )
                            processed_count += 1
                            continue

                    if contract_price.is_cache_valid:
                        success_count += 1
                    else:
                        error_count += 1
                        self.stdout.write(
                            self.style.WARNING(f'ContractPrice {contract_price.id}: 캐시 계산 실패(is_cache_valid=False)')
                        )
                except Exception as e:
                    error_count += 1
                    self.stdout.write(
                        self.style.ERROR(f'ContractPrice {contract_price.id} 처리 실패: {e}')
                    )

                processed_count += 1

            if total_count > 0:
                percentage = (processed_count / total_count) * 100
                self.stdout.write(f'진행률: {percentage:.1f}% ({processed_count}/{total_count})')

        for pid in affected_project_ids:
            bump_payment_summary_cache_version(pid)

        # 최종 결과 출력
        self.stdout.write(
            self.style.SUCCESS(
                f'\n캐시 재계산 완료!\n'
                f'총 처리: {processed_count}\n'
                f'성공: {success_count}\n'
                f'실패: {error_count}'
            )
        )

        # 캐시 유효성 통계 (지정된 프로젝트 스코프 기준)
        stats_qs = ContractPrice.objects.all()
        if project_id:
            stats_qs = stats_qs.filter(
                Q(contract__project_id=project_id)
                | Q(contract__isnull=True, house_unit__unit_type__project_id=project_id)
            )
        valid_cache_count = stats_qs.filter(is_cache_valid=True).count()
        invalid_cache_count = stats_qs.filter(is_cache_valid=False).count()

        self.stdout.write(
            f'\n캐시 상태:\n'
            f'유효: {valid_cache_count}\n'
            f'무효: {invalid_cache_count}'
        )
